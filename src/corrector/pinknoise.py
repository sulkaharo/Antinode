"""Band-limited pink noise, and matching speaker levels with it before a sweep.

Why this exists at all, when the sweep already measures every channel: a sweep tells you what a
speaker DID, and this tells you what it is about to do. On a system whose channels are on
different amplifiers -- separate power amps, an AVR's internal ones, a plate amp in the sub -- the
gain in front of each speaker is a physical knob nobody recorded, so the channels can differ by
20 dB before any correction is designed. Measured on this appliance's 4.1: the rears came back
5.6 and 7.9 dB above the fronts, and the first anyone knew was the sweep being uncomfortably loud
out of the back of the room.

Two consequences, and the second is the one that costs a measurement:

* **It is unpleasant, and can be unsafe.** A sweep is several seconds of near-full-band energy;
  out of an amplifier that is 10 dB hotter than its neighbours it is genuinely loud.
* **It wastes the converter's range.** The excitation level is chosen once for all channels, so it
  has to be low enough for the loudest. Every quieter channel is then measured further down into
  the noise, and their impulse responses carry the difference as SNR.

So the levels are matched FIRST, with something that can be played quietly and briefly.

**Why pink and not white.** Equal energy per octave, which is both what the cinema reference
standards specify and what makes a level reading stable: white noise puts most of its energy in
the top octave, where a tweeter's response and the microphone's own top end dominate the number
you read.

**Why band-limited.** A full-range reading compares a speaker's whole response including its
roll-offs, so two speakers that differ only in bass extension read as differing in level. The
matching band is the one where every full-range speaker in a system is meant to be flat, and for
a subwoofer there is no overlap with that band at all -- which is why `SUB_BAND` exists and why a
sub is never compared against a main in `MAIN_BAND`. Making that mistake once trimmed both mains
49 dB (see `export._level_trims`).
"""
from __future__ import annotations

import numpy as np

#: Where full-range speakers are compared. The reference standards use a band around the midrange
#: for exactly the reason above; this is wide enough to average room detail out of the reading and
#: narrow enough to avoid both the modal region and the top octave.
MAIN_BAND = (500.0, 2000.0)
#: Where a subwoofer is compared -- to other subwoofers, never to a main.
SUB_BAND = (40.0, 120.0)

#: Deliberately quiet. This plays out of speakers whose gain is unknown, which is the whole point,
#: so the first thing the user hears must not be the loud case. `measure_level` says when it needs
#: more, and the flow raises it a step at a time rather than starting where a sweep would.
START_DBFS = -40.0
#: Never louder than this while probing, whatever the SNR says. A level check is not a stress test.
MAX_DBFS = -12.0
#: How far above the noise floor a reading has to sit before it means anything.
MIN_SNR_DB = 12.0
#: Silence before and after each burst: somewhere for the mute swap to happen, and a sample of the
#: room's OWN floor taken from the same recording -- so the SNR check compares like with like
#: rather than against a floor measured at some other time with the fridge off.
LEAD_S = 0.5


def pink(fs: int, seconds: float, band: tuple = MAIN_BAND, dbfs: float = START_DBFS,
         seed: int = 12345) -> np.ndarray:
    """Band-limited pink noise at `dbfs` RMS, deterministic for a given seed.

    Shaped in the frequency domain (white * 1/sqrt(f), then a brick-wall band) rather than with a
    filter cascade, because the exact slope is what makes two readings comparable and an IIR
    approximation of pink drifts by a decibel or so across the band.

    Deterministic because a level check is run twice -- once to read, once to VERIFY -- and if the
    two used different noise, the difference between them would include the noise's own variance.
    """
    n = max(1, int(round(seconds * fs)))
    rng = np.random.default_rng(seed)
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1.0 / fs)
    shape = np.zeros_like(f)
    lo, hi = float(band[0]), float(band[1])
    inside = (f >= lo) & (f <= hi)
    shape[inside] = 1.0 / np.sqrt(np.maximum(f[inside], 1.0))     # -3 dB/octave
    x = np.fft.irfft(spec * shape, n=n)
    rms = float(np.sqrt(np.mean(x * x)))
    if rms <= 0:
        return np.zeros(n, dtype="float32")
    x = x * (10.0 ** (float(dbfs) / 20.0) / rms)
    # A pink burst's crest factor is ~4x, so an RMS set near full scale clips. Scale the whole
    # burst down if it would, rather than clipping it -- a clipped probe reads high and would
    # trim the channel it measured in the wrong direction.
    peak = float(np.max(np.abs(x)))
    if peak > 0.99:
        x = x * (0.99 / peak)
    return x.astype("float32")


def band_level_db(x, fs: int, band: tuple = MAIN_BAND) -> float:
    """RMS level of `x` inside `band`, in dB. -inf for silence.

    The same measure on both sides of the comparison, so what it is relative TO does not matter --
    only that the two readings are taken the same way.
    """
    x = np.asarray(x, dtype=float).ravel()
    if x.size == 0:
        return float("-inf")
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(x.size, 1.0 / fs)
    m = (f >= float(band[0])) & (f <= float(band[1]))
    if not np.any(m):
        return float("-inf")
    p = float(np.mean(np.abs(X[m]) ** 2))
    return 10.0 * np.log10(p) if p > 0 else float("-inf")


#: Below this much excess over the room's own floor, subtracting the floor is not a correction but
#: a guess: the two powers are within measurement noise of each other and the difference is mostly
#: error. A channel this close to the floor is reported rather than estimated.
#:
#: 2 dB rather than something rounder because the VERIFY stage reads a channel that was just cut,
#: so it is deliberately closer to the floor than anything the first stage saw -- and refusing to
#: answer there would replace "the trim did not land" with "the trim could not be checked" without
#: making either of them true. Measured at 2.26 dB of excess, the subtraction still recovered a
#: known -9.4 dB trim to within 0.08 dB.
MIN_EXCESS_DB = 2.0


def signal_level_db(level_db: float, floor_db: float) -> float:
    """`level_db` with the room's own noise POWER removed. -inf when nothing is left.

    A microphone reading is the speaker PLUS the room, added in power, and near the floor that
    second term is most of the number. Which makes a level a poor thing to compare against another
    level taken at a different distance above the floor -- and comparing exactly that is what the
    trim verification does.

    Measured on the reference appliance on 2026-09-06, cutting one output by a known amount:

        engine applied                       -9.4 dB   (read back from its chain gain)
        microphone, raw                      -6.09 dB  -> reported as a trim that did not land
        microphone, floor subtracted         -9.32 dB  -> 0.08 dB from the truth

    The 3.3 dB error was not noise and not a fault in the appliance. The room's floor in that band
    sat about 8 dB under the burst, so cutting the speaker 10 dB moved the reading into the floor,
    where it stopped following. Every stage downstream then behaved correctly on a number that was
    wrong: `landed()` reported a real gap, the spread never closed, and the next run cut again --
    which is why the level drifted DOWN a few dB per calibration and the second pink-noise round
    sounded quieter than the first.
    """
    if not (np.isfinite(level_db) and np.isfinite(floor_db)):
        return float(level_db)
    if float(level_db) - float(floor_db) < MIN_EXCESS_DB:
        return float("-inf")
    p = 10.0 ** (float(level_db) / 10.0) - 10.0 ** (float(floor_db) / 10.0)
    return 10.0 * np.log10(p) if p > 0 else float("-inf")


def trims_to_match(levels_db: dict, headroom_db: float = 0.0, roles: dict | None = None) -> dict:
    """Per-channel gain so every channel reads the same. Cut-only, and WITHIN ONE BAND.

    Matched DOWN to the quietest, never up: boosting a channel spends digital headroom the
    correction has not been designed with yet, and on a system whose amplifiers already differ by
    8 dB the loud one is the problem, not the quiet one.

    `headroom_db` lowers everything by a further constant, for the case where even the quietest
    channel is louder than wanted.

    ⚠️ **Channels are only comparable when they were measured the same way.** Each is probed in
    the band it actually radiates -- a subwoofer in 40-120 Hz, a main in 500-2000 -- because a
    broadband burst sent to a sub says more about the crossover than about the amplifier. That
    makes the two readings different QUANTITIES, and pooling them is comparing a sub's in-band
    output against a main's midband output.

    It ran away on the reference appliance on 2026-09-06. A subwoofer in its passband, with room
    gain behind it, reads far hotter at the microphone than a main in the midband at the same
    drive -- so the matcher cut it, found it still hot on the next run because efficiency is not
    something a trim changes, and cut it again. It reached **-35 dB**, at which point the sub's
    reading was near the room's own low-frequency noise floor, a further cut moved it by much less
    than asked, and stage two correctly reported "the level trims did not land". Both symptoms,
    one cause.

    AGENTS.md already says a band-limited output is never judged by a full-range measure;
    `gui_plots._compute_fr` and `provechain` each learned it separately. This is the third place.

    Where a sub's level BELONGS is the crossover: how loud it plays relative to the mains is a
    bass-management decision the design stage makes, not something to average away here. With one
    subwoofer its group has a single member and it is left alone, which is the correct answer.
    """
    usable = {int(c): float(v) for c, v in levels_db.items() if np.isfinite(v)}
    if not usable:
        return {}
    roles = {int(k): str(v) for k, v in (roles or {}).items()}
    out: dict = {}
    for band in {band_for(roles.get(c, "main")) for c in usable}:
        peers = {c: v for c, v in usable.items() if band_for(roles.get(c, "main")) == band}
        ref = min(peers.values())
        out.update({c: round(ref - v - float(headroom_db), 2) for c, v in peers.items()})
    return out


def landed(before_db: dict, after_db: dict, applied: dict, tol_db: float = 1.5) -> dict:
    """Which channels did NOT move as the trims said they would: {ch: (expected, actual)}.

    The stage the user asked for by name, and the reason is that a trim can silently fail to
    apply -- a strip whose gain went somewhere the engine did not read, a config that did not
    hot-swap, a channel whose amplifier is already clipping so attenuating the digital side moves
    the acoustic level by less than asked. Every one of those looks like success from the app's
    side. Re-reading the level is the only thing that distinguishes them, and it is cheap.

    Empty means every channel landed within `tol_db`.
    """
    bad = {}
    for ch, want in applied.items():
        b, a = before_db.get(ch), after_db.get(ch)
        if b is None or a is None or not (np.isfinite(b) and np.isfinite(a)):
            continue
        expected = float(b) + float(want)
        if abs(float(a) - expected) > float(tol_db):
            bad[int(ch)] = (round(expected, 2), round(float(a), 2))
    return bad


def band_for(role: str) -> tuple:
    """The comparison band for a channel with this routing role."""
    return SUB_BAND if str(role) == "sub" else MAIN_BAND


def run_level_match(channels, play, record, roles=None, tol_db: float = 1.5,
                    headroom_db: float = 0.0, log=lambda _m: None) -> dict:
    """The two-stage check: read every speaker, compute trims, then PROVE they landed.

    `play(ch, dbfs, band)` makes the noise happen and returns the probe level actually used;
    `record(ch)` returns (level_db, floor_db) for what the microphone heard. Both are injected so
    this is the same orchestration whether the speakers and the microphone are on one machine or
    two -- which on this appliance they usually are not.

    Returns {levels_db, trims_db, verified, gaps, weak}. `gaps` is the point of the exercise: a
    trim can silently fail to apply -- a strip whose gain went somewhere the engine did not read, a
    config that did not hot-swap, an amplifier already clipping so attenuating the digital side
    moves the acoustic level by less than asked -- and every one of those looks like success from
    the app's side. Re-reading is the only thing that tells them apart.

    The caller applies `trims_db` between the two stages. It is not applied here, because what a
    trim means depends on where it is stored (a routing strip's gain, an engine's channel gain),
    and this module has no business knowing.
    """
    roles = roles or {}
    levels, floors, used, snr = {}, {}, {}, {}
    for ch in channels:
        band = band_for(roles.get(ch, "main"))
        dbfs = START_DBFS
        while True:
            used[ch] = play(ch, dbfs, band)
            lvl, floor = record(ch)
            if lvl - floor >= MIN_SNR_DB or dbfs >= MAX_DBFS:
                # The SNR test is on the RAW reading, because that is what SNR means. What is
                # STORED for comparison has the room's power taken out -- see `signal_level_db`.
                # Both are kept: the raw margin is what decides "weak", and subtracting the room
                # first would call a channel 3 dB out of the noise perfectly healthy.
                levels[ch], floors[ch] = signal_level_db(lvl, floor), floor
                snr[ch] = lvl - floor
                break
            dbfs = min(MAX_DBFS, dbfs + 6.0)
            log(f"output {ch + 1} was only {lvl - floor:.0f} dB over the floor; "
                f"trying {dbfs:.0f} dBFS")
    # Comparable only at the SAME probe level, so undo any stepping before deriving anything.
    ref = max(used.values()) if used else 0.0
    norm = {c: levels[c] + (ref - used[c]) for c in levels if np.isfinite(levels[c])}
    trims = trims_to_match(norm, headroom_db=headroom_db, roles=roles)
    # The level the probe SETTLED ON is a measurement, and the only one this stage makes about how
    # loud the room needs to be driven. Returned so the sweep can be scaled from it: without it the
    # sweep fell back to a fixed amplitude of 0.5 -- about -9 dBFS RMS against a probe that
    # normally settles at -40 -- so the excitation jumped roughly 31 dB the instant the pink noise
    # stopped. Reported on 2026-09-06 as "after measuring the pink noise the sweep volume was
    # excessively high", which is what a 35x step in amplitude sounds like.
    return {"levels_db": norm, "trims_db": trims, "verified": False, "gaps": {},
            "probe_dbfs": float(ref),
            # Weak is still "never cleared the room", measured on the RAW margin. A channel with
            # nothing left after subtraction is weak too, by definition.
            "weak": sorted(c for c in levels
                           if snr.get(c, 0.0) < MIN_SNR_DB or not np.isfinite(levels[c]))}


def verify_level_match(state: dict, channels, play, record, roles=None,
                       tol_db: float = 1.5) -> dict:
    """Stage two: re-read after the trims were applied and say which did not land.

    Same `play`/`record` as stage one and the same deterministic noise, so the comparison contains
    the trim and nothing else.
    """
    roles = roles or {}
    after = {}
    for ch in channels:
        band = band_for(roles.get(ch, "main"))
        dbfs = play(ch, START_DBFS, band)
        lvl, floor = record(ch)
        # Normalised back to the probe level stage one settled on, so the comparison contains the
        # TRIM and nothing else. Without this, a channel the player had to probe louder would look
        # like a trim that overshot.
        #
        # And with the room's own power removed, for the same reason stage one does it -- more so
        # here, because this reading is taken AFTER a cut and is therefore closer to the floor than
        # anything stage one measured. Comparing a floor-dominated number against a clean one is
        # what made a trim that landed perfectly look like one that had not.
        after[ch] = signal_level_db(lvl, floor) + (START_DBFS - dbfs)
    gaps = landed(state.get("levels_db", {}), after, state.get("trims_db", {}), tol_db=tol_db)
    # A channel the room swallowed is NOT a channel that failed. `landed` skips a reading it cannot
    # use, which would otherwise mean "verified" quietly covered a channel nobody checked -- the
    # silent-success shape this whole second stage exists to remove.
    unverified = sorted(c for c in state.get("trims_db", {})
                        if not np.isfinite(after.get(c, float("-inf"))))
    return {**state, "after_db": after, "gaps": gaps, "verified": not gaps,
            "unverified": unverified}


SWEEP_OVER_PROBE_DB = 12.0
SWEEP_CEIL_DBFS = -9.0
SWEEP_FLOOR_DBFS = -45.0


def sweep_level_dbfs(probe_dbfs: float) -> float:
    """The sweep's RMS level, dBFS, given the level the pink-noise stage settled on."""
    return max(SWEEP_FLOOR_DBFS, min(SWEEP_CEIL_DBFS, probe_dbfs + SWEEP_OVER_PROBE_DB))
