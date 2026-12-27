"""UMIK-1 (miniDSP) calibration file loading and application.

A UMIK-1 ships with a per-serial calibration file: an optional sensitivity
header line, then rows of ``frequency  gain_dB``. The mic *adds* this response
to the true SPL, so to recover the true room response we subtract the cal curve
from every measured magnitude.

Use the 90-degree file when the mic points at the ceiling (the usual room-
measurement orientation); the 0-degree file for on-axis speaker measurements.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

_SENS_RE = re.compile(r"Sens\s*Factor\s*=\s*(-?\d+\.?\d*)", re.IGNORECASE)
_SERNO_RE = re.compile(r"SERNO[:\s]*([0-9]+)", re.IGNORECASE)
_ROW_RE = re.compile(r"^\s*(-?\d+\.?\d*)[\s,]+(-?\d+\.?\d*)")


@dataclass(frozen=True)
class MicCal:
    freqs: np.ndarray        # Hz, ascending
    gains_db: np.ndarray     # mic response in dB at those freqs
    sens_factor_db: float    # sensitivity offset (0 if absent)
    serial: str | None

    def response_db(self, target_freqs: np.ndarray) -> np.ndarray:
        """Mic response interpolated onto arbitrary frequencies (log-freq),
        held flat beyond the calibrated range."""
        f = np.asarray(target_freqs, dtype=float)
        lf = np.log10(np.clip(f, 1e-6, None))
        return np.interp(lf, np.log10(self.freqs), self.gains_db,
                         left=self.gains_db[0], right=self.gains_db[-1])

    def correct_magnitude_db(self, freqs: np.ndarray, measured_db: np.ndarray) -> np.ndarray:
        """Remove the mic's own response from a measured magnitude curve."""
        return measured_db - self.response_db(freqs)


def load_umik(path: str) -> MicCal:
    """Parse a UMIK-1 calibration .txt file."""
    freqs: list[float] = []
    gains: list[float] = []
    sens = 0.0
    serial: str | None = None

    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if (m := _SENS_RE.search(line)):
                sens = float(m.group(1))
            if (m := _SERNO_RE.search(line)):
                serial = m.group(1)
            if (m := _ROW_RE.match(line)):
                freqs.append(float(m.group(1)))
                gains.append(float(m.group(2)))

    if len(freqs) < 2:
        raise ValueError(f"{path}: found {len(freqs)} calibration points, need >= 2")

    f = np.asarray(freqs)
    g = np.asarray(gains)
    order = np.argsort(f)
    return MicCal(freqs=f[order], gains_db=g[order], sens_factor_db=sens, serial=serial)


def band_mean_db(cal, lo_hz: float, hi_hz: float, points: int = 512) -> float:
    """How much the mic inflates or deflates the RMS of BAND-LIMITED white noise, dB.

    0.0 when there is no calibration. Used to take the microphone out of the alignment's level
    check, which probes each output inside its own passband -- a subwoofer over 20-80 Hz, a
    full-range main over the whole spectrum. Those two readings sit on different parts of the mic's
    response curve, and a calibrated mic deviates most at the extremes, which is exactly where a
    sub's band is. Without this, "levels differ by N dB between these outputs" is partly a
    description of the microphone.

    Averaged as POWER over LINEAR frequency, because that is how the probe's energy is actually
    distributed: the bursts are band-limited white noise, so energy per Hz is flat and the RMS is
    dominated by the top of the band. A log-spaced average would weight each octave equally and so
    over-weight the bass -- which, for a full-range channel, is the part of the mic curve that is
    least representative of what it measured.
    """
    if cal is None or hi_hz <= lo_hz:
        return 0.0
    import numpy as np
    f = np.linspace(max(1e-3, lo_hz), hi_hz, int(points))
    power = 10.0 ** (np.asarray(cal.response_db(f), dtype=float) / 10.0)
    return float(10.0 * np.log10(max(float(np.mean(power)), 1e-30)))


# ---- owning the file, rather than remembering where it was -------------------------------------
#
# A stored PATH is a reference to something the app does not control. The file gets moved, the
# Downloads folder is emptied, the machine is replaced -- and the calibration is silently gone,
# which is worse than obviously gone: every measurement afterwards is a good measurement of the
# microphone's own response rather than the room's, and nothing about it looks wrong.
#
# Reported 2026-09-06: "the UMIK calibration file path had gone blank", and with it the Capture
# button did nothing. The owner's diagnosis was the fix -- the app should take the file and store
# it, as if it were being uploaded, rather than remember a path that might move.
#
# So there are two failures to close, not one:
#
#   * the FILE moves or is deleted   -> we keep our own copy, taken when it is chosen;
#   * the SETTING is lost or blanked -> the copy is discoverable without the setting, so an empty
#     `cal_path` with exactly one stored calibration finds it again rather than measuring bare.

def _cal_dir() -> str:
    import os
    from .store import home
    d = os.path.join(home(), "mic-cal")
    os.makedirs(d, exist_ok=True)
    return d


def adopt(path: str) -> str:
    """Copy a UMIK calibration into our own storage. Returns the stored path.

    Validated before it is copied: a file that does not parse is not a calibration, and storing it
    would only move the moment of discovery to the next measurement. Raises the parse error.

    Idempotent -- adopting a file that is already ours returns it unchanged, so re-picking the same
    file from the picker does not accumulate copies.
    """
    import os
    import shutil
    src = os.path.abspath(os.path.expanduser(str(path or "")))
    if not src or not os.path.isfile(src):
        raise FileNotFoundError(f"no calibration file at {path!r}")
    load_umik(src)                       # parses, or raises -- never store something unreadable
    d = _cal_dir()
    if os.path.dirname(src) == d:
        return src
    # Keep the original NAME: a UMIK file is named for its serial, and that is the one thing a
    # person uses to check they have the right mic's curve.
    dst = os.path.join(d, os.path.basename(src))
    if os.path.abspath(dst) != src:
        shutil.copyfile(src, dst)
    return dst


def stored() -> list:
    """Calibration files we hold, newest first. The answer to a lost setting."""
    import os
    d = _cal_dir()
    try:
        names = [os.path.join(d, n) for n in os.listdir(d) if n.lower().endswith(".txt")]
    except OSError:
        return []
    return sorted((p for p in names if os.path.isfile(p)),
                  key=lambda p: os.path.getmtime(p), reverse=True)


def resolve(path: str) -> str:
    """The calibration to actually use, given whatever the settings remembered.

    In order: the remembered path if it still reads; our own copy of a file by that name; and --
    only when nothing is remembered at all -- the single stored calibration, if there is exactly
    one. Never guesses between several, because using the wrong mic's curve is indistinguishable
    from using the right one until the room sounds wrong.
    """
    import os
    p = str(path or "").strip()
    if p:
        p = os.path.abspath(os.path.expanduser(p))
        if os.path.isfile(p):
            return p
        mine = os.path.join(_cal_dir(), os.path.basename(p))
        if os.path.isfile(mine):
            return mine
        return ""                        # named something we cannot find: say so, do not substitute
    have = stored()
    return have[0] if len(have) == 1 else ""
