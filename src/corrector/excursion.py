"""Cone excursion in millimetres, so a boost decision can be checked against a driver.

`metrics.excursion_effort` is deliberately comparative — it integrates |G(f)|²/f⁴ and
returns an index, because guessing driver parameters would make it a fake absolute. Given
real parameters, this module produces the absolute figure instead: how many millimetres a
given SPL costs, and therefore how much boost headroom actually exists.

Open baffles are the case that needs it. A dipole's output falls 6 dB/octave below its
peak, and constant-excursion SPL already falls 12 dB/octave, so an open baffle's
Xmax-limited maximum SPL drops at **18 dB/octave** going down. That is the real reason
deep-bass boost is expensive on a dipole, and it is why the rolloff-adaptive target
refusing to boost below the knee is protection rather than timidity.

Model
-----
Piston radiating into half space, on-axis at 1 m:

    p_pk = rho0 · Sd · (2*pi*f)² · x_pk / (2*pi*r)

times the dipole factor for a front-to-back path difference D,

    H_dip(f) = 2 · sin(pi * f * D / c)

which peaks at f = c/(2D) — the dipole peak — and falls 6 dB/octave below it.

Deliberately NOT modelled: baffle diffraction detail, room gain, the driver's own
electro-mechanical rolloff near Fs (so below Fs the SPL figures are optimistic), power
compression, and Le. This is a headroom sanity check, not a simulator. Treat it as
"is the boost obviously unsafe" rather than as a prediction.

⚠️ Patent note: this derives a ceiling from *loudspeaker* parameters, not from any
spatially-averaged room measurement, which is what keeps it clear of US8094826 (see
docs/patent-watch.md constraint 1). It does move toward Devialet US10863262 (excursion
limiter from an electromechanical model of the loudspeaker) — so this stays a REPORTING
tool. Do not wire it into the design as an automatic limiter without checking that first.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

RHO0 = 1.2          # kg/m^3, air at ~20 C
C_AIR = 343.0       # m/s
P_REF = 20e-6       # Pa


@dataclass
class Driver:
    """Thiele-Small subset needed for excursion and drive-voltage headroom."""
    name: str
    sd_cm2: float           #: cone area
    xmax_mm: float          #: linear one-way peak excursion
    xdamage_mm_pp: float    #: peak-to-peak travel before permanent damage
    bl: float               #: force factor, Tm
    cms_mm_per_n: float     #: mechanical compliance
    re_ohm: float           #: DC resistance
    fs_hz: float
    qts: float
    power_aes_w: float

    @property
    def sd_m2(self) -> float:
        return self.sd_cm2 * 1e-4


#: SB Audience Bianco-15OB350, datasheet R.1/18.08.2020.
#:
#: Two revisions exist and their suspension parameters differ: R.1 (2020) gives Fs 41 Hz,
#: Qts 0.70, Vas 134.8 L, Cms 0.13 mm/N; R.6 (2023) gives Fs 34 Hz, Qts 0.57, Vas
#: 212.73 L, Cms 0.21 mm/N. Both are internally self-consistent — each satisfies both
#: Vas = rho0*c^2*Sd^2*Cms and Fs from Mms and Cms to within 2% — so this is a genuine
#: revision, not a misprint, and an earlier claim in this project that the second set was
#: simply "wrong" was itself wrong.
#:
#: R.1 is kept here because it is the sheet that was read by hand for this constant; the
#: database entry records R.6 as current. Nothing downstream depends on the choice: Sd
#: (855.3 cm2) and Xmax (11.02 mm) are identical in both revisions, and those are the only
#: two parameters the excursion ceiling uses. The rest affect only the reported drive
#: voltage.
BIANCO_15OB350 = Driver(
    name="SB Audience Bianco-15OB350",
    sd_cm2=855.3, xmax_mm=11.02, xdamage_mm_pp=25.0,
    bl=16.9, cms_mm_per_n=0.13, re_ohm=7.2,
    fs_hz=41.0, qts=0.70, power_aes_w=350.0,
)


def dipole_factor_db(freqs, baffle_m: float) -> np.ndarray:
    """On-axis dipole response relative to the same piston in half space, in dB.

    `baffle_m` is the effective front-to-back path difference D — for a flat baffle,
    close to its width. The result is +6 dB at the dipole peak c/(2D) and falls
    6 dB/octave below it.
    """
    f = np.asarray(freqs, float)
    x = np.pi * f * max(baffle_m, 1e-6) / C_AIR
    return 20.0 * np.log10(np.maximum(2.0 * np.abs(np.sin(x)), 1e-12))


def spl_from_excursion(freqs, x_pk_mm, drv: Driver, *, baffle_m=None,
                       n_drivers: int = 1, r_m: float = 1.0) -> np.ndarray:
    """SPL (dB, rms) at `r_m` on axis for a given peak excursion.

    `baffle_m=None` gives the sealed/infinite-baffle (half-space) case — useful as the
    reference the dipole loss is measured against.
    """
    f = np.asarray(freqs, float)
    x = np.asarray(x_pk_mm, float) * 1e-3
    p_pk = RHO0 * drv.sd_m2 * (2.0 * np.pi * f) ** 2 * x / (2.0 * np.pi * r_m)
    spl = 20.0 * np.log10(np.maximum(p_pk / np.sqrt(2.0), 1e-30) / P_REF)
    if baffle_m is not None:
        spl = spl + dipole_factor_db(f, baffle_m)
    return spl + 20.0 * np.log10(max(n_drivers, 1))


def excursion_for_spl(freqs, spl_db, drv: Driver, *, baffle_m=None,
                      n_drivers: int = 1, r_m: float = 1.0) -> np.ndarray:
    """Peak excursion in mm needed to produce `spl_db` at `r_m`. Inverse of the above."""
    f = np.asarray(freqs, float)
    ref = spl_from_excursion(f, 1.0, drv, baffle_m=baffle_m, n_drivers=n_drivers, r_m=r_m)
    return 10.0 ** ((np.asarray(spl_db, float) - ref) / 20.0)


def max_spl(freqs, drv: Driver, *, baffle_m=None, n_drivers: int = 1,
            r_m: float = 1.0, limit: str = "xmax") -> np.ndarray:
    """Xmax- (or Xdamage-) limited maximum SPL. Excursion only — not thermal."""
    x = drv.xmax_mm if limit == "xmax" else 0.5 * drv.xdamage_mm_pp
    return spl_from_excursion(freqs, x, drv, baffle_m=baffle_m,
                              n_drivers=n_drivers, r_m=r_m)


def voltage_for_excursion(freqs, x_pk_mm, drv: Driver) -> np.ndarray:
    """Drive volts needed for a given excursion, from the second-order mechanical model.

        x(w) = (Bl·V/Re) / (Mms · |w0² − w² + j·w·w0/Qts|)

    with Mms recovered from Cms and Fs. Below Fs this tends to the compliance-limited
    value x = Bl·Cms·V/Re, which is the regime that matters for bass boost.
    """
    f = np.asarray(freqs, float)
    w, w0 = 2.0 * np.pi * f, 2.0 * np.pi * drv.fs_hz
    cms = drv.cms_mm_per_n * 1e-3
    mms = 1.0 / (cms * w0 ** 2)
    denom = np.abs(w0 ** 2 - w ** 2 + 1j * w * w0 / max(drv.qts, 1e-6))
    x = np.asarray(x_pk_mm, float) * 1e-3
    return x * mms * denom * drv.re_ohm / drv.bl


def headroom_report(freqs, spl_db, boost_db, drv: Driver, *, baffle_m: float,
                    n_drivers: int = 1, r_m: float = 1.0) -> list[dict]:
    """Per-frequency: excursion before and after `boost_db`, against Xmax.

    `spl_db` is the SPL you actually want at `r_m` (the acoustic target, before boost).
    """
    f = np.atleast_1d(np.asarray(freqs, float))
    spl = np.broadcast_to(np.asarray(spl_db, float), f.shape)
    add = np.broadcast_to(np.asarray(boost_db, float), f.shape)
    x0 = excursion_for_spl(f, spl, drv, baffle_m=baffle_m, n_drivers=n_drivers, r_m=r_m)
    x1 = excursion_for_spl(f, spl + add, drv, baffle_m=baffle_m,
                           n_drivers=n_drivers, r_m=r_m)
    out = []
    for i, fi in enumerate(f):
        out.append({
            "f_hz": float(fi),
            "x_before_mm": float(x0[i]),
            "x_after_mm": float(x1[i]),
            "xmax_mm": drv.xmax_mm,
            "frac_of_xmax": float(x1[i] / drv.xmax_mm),
            "over_xmax": bool(x1[i] > drv.xmax_mm),
            "volts_after": float(voltage_for_excursion(fi, x1[i], drv)),
        })
    return out


#: Fraction of Xmax a design is allowed to reach at the reference level. Xdamage on a
#: typical driver sits only ~13% above Xmax (25 mm p-p vs 11.02 for the Bianco-15OB350),
#: so there is little room beyond it and distortion rises well before the mechanical
#: limit. 0.7 keeps a real margin while still being far more permissive than the ERB cap.
DEFAULT_SAFETY = 0.7


def boost_ceiling_db(freqs, drv: Driver, *, baffle_m: float | None,
                     ref_spl_db: float = 95.0, n_drivers: int = 1, r_m: float = 1.0,
                     safety: float = DEFAULT_SAFETY,
                     max_boost_db: float = 12.0) -> np.ndarray:
    """Per-frequency boost ceiling in dB, from the driver's own excursion limit.

    The physically honest replacement for the auditory (ERB) boost cap: rather than
    refusing boost because a dip is narrower than a critical band, refuse it exactly
    where the cone would run out of travel.

    `ref_spl_db` is the level the system is designed to reach at `r_m` — the loudest the
    user expects to play, not an average. The ceiling is then

        allowed(f) = 20·log10( Xmax·safety / x_required(f, ref_spl) )

    clamped to [0, max_boost_db]. On an open baffle this comes out generous through the
    upper bass and severe below the dipole knee, which is the correct shape and the
    opposite of a flat dB cap.

    Returns zeros-or-more; never negative (this is a boost ceiling, not a cut).

    ⚠️ Reporting/design-time use only. See the module docstring: an automatic *real-time*
    excursion limiter driven by an electromechanical model is Devialet US10863262's
    territory. A static design-time ceiling is a different thing — no signal-dependent
    limiting, no runtime excursion tracking — but that distinction has not been reviewed
    by counsel, so keep it design-time.
    """
    f = np.atleast_1d(np.asarray(freqs, float))
    need = excursion_for_spl(f, ref_spl_db, drv, baffle_m=baffle_m,
                             n_drivers=n_drivers, r_m=r_m)
    allowed = 20.0 * np.log10(
        np.maximum(drv.xmax_mm * float(safety), 1e-9) / np.maximum(need, 1e-9))
    return np.clip(allowed, 0.0, float(max_boost_db))


def from_user_fields(d: dict) -> Driver | None:
    """Build a Driver from user-entered strings/numbers, or None if incomplete.

    Only the fields excursion needs are required — Sd and Xmax. The rest have defaults
    that only affect the reported drive voltage, never the ceiling, so a user who knows
    their cone area and Xmax gets the benefit without hunting a full T-S sheet.
    """
    try:
        sd = float(d.get("sd_cm2") or 0.0)
        xmax = float(d.get("xmax_mm") or 0.0)
    except (TypeError, ValueError):
        return None
    if sd <= 0.0 or xmax <= 0.0:
        return None

    def num(key, dflt):
        try:
            v = float(d.get(key) or 0.0)
            return v if v > 0.0 else dflt
        except (TypeError, ValueError):
            return dflt

    return Driver(
        name=str(d.get("name") or "user driver"),
        sd_cm2=sd, xmax_mm=xmax,
        xdamage_mm_pp=num("xdamage_mm_pp", 2.2 * xmax),
        bl=num("bl", 16.0), cms_mm_per_n=num("cms_mm_per_n", 0.13),
        re_ohm=num("re_ohm", 7.0), fs_hz=num("fs_hz", 40.0),
        qts=num("qts", 0.7), power_aes_w=num("power_aes_w", 300.0),
    )
