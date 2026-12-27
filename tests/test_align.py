"""Passband-aware time alignment: the arithmetic, without a room.

The old alignment looked for a direct-sound onset in every output. That is meaningless for a
subwoofer -- an 80 Hz-limited impulse has no sharp onset, one cycle is 12.5 ms, and "first peak
above threshold" lands a half-cycle out. These tests pin the replacement: compare each PAIR of
outputs inside the band they actually share, then solve the whole set together.

Everything here is synthetic, with the answer known in advance, including the group delay a real
crossover contributes -- which is the part the old method could not see at all.
"""
import os
import sys

import numpy as np
from scipy.signal import butter, sosfilt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import passbands, sync                              # noqa: E402
from corrector.hardware import Crossover, Send, Strip              # noqa: E402
import pytest

FS = 48000


def _imp(ms, n=8192, amp=1.0):
    x = np.zeros(n)
    x[int(round(ms * 1e-3 * FS))] = amp
    return x


def _driver(x, lo, hi):
    """Emulate a real driver's band: CAUSAL filters, so their group delay is in the IR -- exactly
    what the measurement has to account for."""
    if lo > passbands.FULL_RANGE[0]:
        x = sosfilt(butter(4, lo / (0.5 * FS), btype="high", output="sos"), x)
    if hi < passbands.FULL_RANGE[1]:
        x = sosfilt(butter(4, hi / (0.5 * FS), btype="low", output="sos"), x)
    return x


def _strips_21(xo=80.0):
    return [Strip(out=0, name="FL", sends=[Send(input=0)]),
            Strip(out=1, name="FR", sends=[Send(input=1)]),
            Strip(out=2, name="Sub", role="sub", lowpass=Crossover(freq=xo, order=4),
                  sends=[Send(input=0), Send(input=1)])]


# ---- passbands --------------------------------------------------------------


def test_passband_comes_from_the_filters_not_the_role():
    """A "main" the user has high-passed IS a satellite; the arithmetic must follow the filters, so
    renaming a role tomorrow cannot change the alignment."""
    full, sub = _strips_21()[0], _strips_21()[2]
    assert passbands.strip_passband(full, FS) == passbands.FULL_RANGE
    assert passbands.strip_passband(sub, FS) == (20.0, 80.0)
    hp = Strip(out=3, name="Sat", highpass=Crossover(freq=80, order=4), sends=[Send(input=0)])
    assert passbands.strip_passband(hp, FS) == (80.0, passbands.FULL_RANGE[1])


def test_adjacent_drivers_overlap_because_a_crossover_is_not_a_brick_wall():
    """A tweeter (2.5k+) and a mid (200-2.5k) have nominal bands that merely TOUCH. Treating that as
    no overlap leaves a 3-way system with no links at all and nothing alignable, so the slope's
    skirt is modelled: they share about an octave around the crossover."""
    tweet = (2500.0, 20000.0)
    mid = (200.0, 2500.0)
    band = passbands.shared_band(tweet, mid)
    assert band is not None, "adjacent drivers must share the crossover region"
    assert 1700 < band[0] < 1800 and 3400 < band[1] < 3600, band
    assert passbands.usable(band)
    # A full-range output's nominal edges have no filter, so they are NOT stretched outward.
    assert passbands.shared_band(passbands.FULL_RANGE, passbands.FULL_RANGE) \
        == passbands.FULL_RANGE


def test_no_overlap_at_all_is_reported_not_invented():
    """A sub and a 200 Hz-high-passed satellite share nothing even with the skirt. That is a real
    setup fact the solver must surface, not a number to make up."""
    assert passbands.shared_band((20.0, 80.0), (200.0, 20000.0)) is None


# ---- pairwise lag ----------------------------------------------------------


def test_band_limited_lag_recovers_a_known_delay():
    a, b = _imp(5.0), _imp(9.0)
    r = sync.band_lag(a, b, FS, passbands.FULL_RANGE)
    assert abs(r["lag_ms"] - 4.0) < 0.05, r
    assert r["coherence"] > 0.95 and not r["inverted"]


def test_lag_includes_the_crossover_group_delay():
    """The whole reason to measure through the crossover. A sub 4 ms further away, behind an LR4 at
    80 Hz, is LATER than 4 ms -- the filter's own group delay is part of what must be corrected, and
    onset-picking on a band-limited impulse could not see it."""
    mains, sub = _imp(5.0), _driver(_imp(9.0), 20.0, 80.0)
    band = passbands.shared_band(passbands.FULL_RANGE, (20.0, 80.0))
    r = sync.band_lag(mains, sub, FS, band)
    assert r["lag_ms"] > 6.0, f"must include the LR4 group delay, got {r['lag_ms']}"
    assert r["lag_ms"] < 20.0, r
    assert r["coherence"] > 0.5


def test_polarity_inversion_is_flagged_not_aligned_to():
    """Aligning to a cancellation is meaningless, so an inverted channel is reported."""
    r = sync.band_lag(_imp(5.0), _imp(5.0, amp=-1.0), FS, passbands.FULL_RANGE)
    assert r["inverted"] is True
    assert abs(r["lag_ms"]) < 0.05


# ---- the solve -------------------------------------------------------------


def test_solve_delays_aligns_a_21_and_makes_the_sub_the_reference():
    strips = _strips_21()
    irs = {0: _imp(5.0), 1: _imp(5.0), 2: _driver(_imp(9.0), 20.0, 80.0)}
    bands = passbands.pair_bands(strips, FS)
    res = sync.solve_delays(sync.pair_lags(irs, FS, bands), [0, 1, 2],
                            {0: "FL", 1: "FR", 2: "Sub"})
    assert res["reference"] == 2, "the latest output is the reference; others wait for it"
    assert res["delays_ms"][2] == 0.0
    assert res["delays_ms"][0] > 6.0 and res["delays_ms"][1] > 6.0
    assert abs(res["delays_ms"][0] - res["delays_ms"][1]) < 0.05, "the mains stay together"
    assert res["residual_ms"] < 0.1, "consistent constraints must solve exactly"
    assert res["components"] == [[0, 1, 2]]


def test_a_three_way_tweeter_is_aligned_to_the_sub_transitively():
    """The generalisation that matters: the tweeter and the sub share NO band, so no direct
    measurement between them exists. Solving the whole graph links them through mid -> woofer ->
    sub, which is why this scales to any number of outputs."""
    strips = [
        Strip(out=0, name="Tweet", highpass=Crossover(freq=2500, order=4), sends=[Send(input=0)]),
        Strip(out=1, name="Mid", highpass=Crossover(freq=200, order=4),
              lowpass=Crossover(freq=2500, order=4), sends=[Send(input=0)]),
        Strip(out=2, name="Woof", highpass=Crossover(freq=80, order=4),
              lowpass=Crossover(freq=200, order=4), sends=[Send(input=0)]),
        Strip(out=3, name="Sub", lowpass=Crossover(freq=80, order=4), sends=[Send(input=0)])]
    bands = passbands.pair_bands(strips, FS)
    assert (0, 3) not in bands, "tweeter and sub share nothing directly"
    assert (0, 1) in bands and (1, 2) in bands and (2, 3) in bands, "the chain must link them"
    irs = {0: _driver(_imp(5.0), 2500, 20000), 1: _driver(_imp(5.0), 200, 2500),
           2: _driver(_imp(5.0), 80, 200), 3: _driver(_imp(5.0), 20, 80)}
    res = sync.solve_delays(sync.pair_lags(irs, FS, bands), [0, 1, 2, 3])
    assert res["components"] == [[0, 1, 2, 3]], "all four must end up in ONE connected group"
    assert res["residual_ms"] < 0.5, res["residual_ms"]
    assert all(v >= 0.0 for v in res["delays_ms"].values()), "delays are never negative"


def test_disconnected_outputs_are_reported_rather_than_guessed():
    res = sync.solve_delays({}, [0, 1], {0: "FL", 1: "Sub"})
    assert res["components"] == [[0], [1]], "no shared band -> two groups"
    why = sync.failure_explanation(3, res, {})
    assert "share no frequency band" in why
    assert "NOT applied" in why, "the user must be told nothing was changed"


# ---- step 1: levels --------------------------------------------------------


def test_level_check_judges_against_the_measured_noise_floor():
    """A sweep into a silent or whisper-quiet channel yields an IR of room noise and a confident
    wrong answer, so levels are checked BEFORE measuring -- and judged against the noise THIS
    microphone actually hears, because a UMIK-1 at 18 dB gain and a laptop mic read the same room
    30 dB apart, making any absolute dBFS threshold a statement about the microphone."""
    rep = sync.level_report({0: -20.0, 1: -60.0, 2: -1000.0}, {0: "FL", 1: "FR", 2: "Sub"},
                            noise_dbfs=-70.0)
    assert rep["ok"] is False
    assert rep["silent"] == [2] and rep["quiet"] == [1], (
        "-60 is only 10 dB over a -70 floor, short of the 20 dB a deconvolution needs")
    assert rep["snr_db"][0] == 50.0 and rep["snr_db"][1] == 10.0
    # The same ABSOLUTE level is fine or not depending on the room, which is the whole point:
    # -60 dBFS fails over a -70 floor and passes over a -95 one. The room decides, not a constant.
    assert sync.level_report({0: -58.0, 1: -60.0}, noise_dbfs=-70.0)["ok"] is False
    assert sync.level_report({0: -58.0, 1: -60.0}, noise_dbfs=-95.0)["ok"] is True
    joined = " ".join(rep["problems"])
    assert "nothing reached the microphone" in joined
    assert "above the room noise" in joined
    assert "levels differ by" in joined, "an excessive spread between devices must be called out"


def test_level_check_passes_a_sane_system():
    rep = sync.level_report({0: -20.0, 1: -22.0, 2: -25.0}, noise_dbfs=-90.0)
    assert rep["ok"] is True and rep["problems"] == []
    assert rep["delta_db"] == 5.0


# ---- step 2: verification --------------------------------------------------


def test_verification_accepts_only_a_measured_result():
    assert sync.verify_verdict(0.1)["ok"] is True
    bad = sync.verify_verdict(1.8)
    assert bad["ok"] is False and "still 1.80 ms apart" in bad["note"]


def test_failure_explanation_names_the_actual_evidence():
    """Each cause has a different fix, so the explanation must distinguish them -- and must lead
    with the CAUSE rather than its consequences. A polarity flip makes the pairwise constraints
    disagree, so when polarity is the finding the residual is not also recited as if it were a
    separate problem (the same reason _best_error prefers a specific error over a generic one)."""
    lags = {"0-2": {"used": True, "inverted": True, "coherence": 0.9},
            "1-2": {"used": False, "inverted": False, "coherence": 0.1}}
    why = sync.failure_explanation(sync.MAX_ATTEMPTS,
                                   {"components": [[0, 1, 2]], "residual_ms": 2.0}, lags)
    assert "opposite polarity" in why
    assert "too little in common" in why
    assert "disagree by" not in why, "polarity is the cause; the residual is its consequence"
    # With no polarity flip and everything connected, the residual IS the finding.
    plain = sync.failure_explanation(sync.MAX_ATTEMPTS,
                                     {"components": [[0, 1]], "residual_ms": 2.0}, {})
    assert "disagree by 2.00 ms" in plain


# ---- the whole flow --------------------------------------------------------


def _run(strips, level_map, ir_maker, **kw):
    """Drive run_alignment with fake I/O. `ir_maker(applied)` returns IRs given applied delays,
    so a verification pass genuinely sees the effect of what was applied."""
    state = {"applied": {}, "sweeps": 0, "steps": []}

    def apply_delays(d):
        state["applied"] = dict(d)

    def measure_irs(level_dbfs=None):
        state["sweeps"] += 1
        state["levels_used"] = level_dbfs
        return ir_maker(state["applied"])

    def measure_levels(level_dbfs):
        state.setdefault("probe_levels", []).append(level_dbfs)
        return {"levels": level_map, "noise_dbfs": -80.0}

    rec = sync.run_alignment(strips, FS, measure_levels, measure_irs, apply_delays,
                             progress=lambda s, m="": state["steps"].append(s), **kw)
    return rec, state


def test_flow_stops_at_the_level_check_and_never_sweeps():
    """A silent channel must stop the wizard BEFORE the sweep, not produce a confident wrong
    alignment from an impulse response full of room noise."""
    strips = _strips_21()
    rec, state = _run(strips, {0: -20.0, 1: -20.0, 2: -1000.0}, lambda applied: {})
    assert rec["ok"] is False
    assert rec["step"] == "levels" and state["sweeps"] == 0, "must not sweep"
    assert any("nothing reached the microphone" in p for p in rec["levels"]["problems"])
    assert state["applied"] == {}, "nothing may be written to the engine"


def test_flow_aligns_verifies_and_applies_once_confirmed():
    """The happy path: sweep, solve, then PROVE it by measuring again with the delays in place."""
    strips = _strips_21()
    true_delay = {0: 0.0, 1: 0.0, 2: 4.0}          # the sub is 4 ms further away

    def ir_maker(applied):
        # Each output's arrival moves later by whatever delay is currently applied to it.
        return {0: _imp(5.0 + applied.get(0, 0.0)),
                1: _imp(5.0 + applied.get(1, 0.0)),
                2: _driver(_imp(5.0 + true_delay[2] + applied.get(2, 0.0)), 20.0, 80.0)}

    rec, state = _run(strips, {0: -20.0, 1: -21.0, 2: -22.0}, ir_maker)
    assert rec["ok"] is True, rec["message"]
    assert rec["step"] == "done"
    assert rec["verify"]["ok"] is True
    assert state["sweeps"] >= 2, "must measure again to verify, not just calculate"
    # The mains are delayed to wait for the sub, and the sub itself is the reference.
    assert rec["delays_ms"][0] > 6.0 and rec["delays_ms"][2] == 0.0
    assert "Aligned" in rec["message"]


def test_flow_gives_up_after_three_attempts_and_reverts():
    """When verification keeps failing, the delays must be REMOVED and the reason explained --
    never left half-applied on a result we could not confirm."""
    strips = _strips_21()

    def stubborn(applied):
        # The sub's arrival ignores the applied delay, so verification can never succeed.
        return {0: _imp(5.0), 1: _imp(5.0), 2: _driver(_imp(9.0), 20.0, 80.0)}

    rec, state = _run(strips, {0: -20.0, 1: -20.0, 2: -20.0}, stubborn)
    assert rec["ok"] is False
    assert rec["attempts"] == sync.MAX_ATTEMPTS == 3
    assert rec["delays_ms"] == {}, "a failed alignment must not report delays as applied"
    assert set(state["applied"].values()) == {0.0}, "the engine must be put back as it was"
    assert "Could not time-align" in rec["message"]
    assert "NOT applied" in rec["message"]


def test_flow_does_not_pretend_to_verify_disconnected_outputs():
    """Outputs that share no band cannot be timed against each other, so the flow must report that
    instead of applying a meaningless delay."""
    strips = [Strip(out=0, name="Sat", highpass=Crossover(freq=200, order=4),
                    sends=[Send(input=0)]),
              Strip(out=1, name="Sub", lowpass=Crossover(freq=80, order=4),
                    sends=[Send(input=0)])]
    rec, state = _run(strips, {0: -20.0, 1: -21.0},
                      lambda applied: {0: _imp(5.0), 1: _driver(_imp(9.0), 20.0, 80.0)})
    assert rec["ok"] is False
    assert rec["attempts"] == 1, "no point retrying something unmeasurable"
    assert "share no frequency band" in rec["message"]
    assert set(state["applied"].values() or {0.0}) == {0.0}


# ---- measurement mode ------------------------------------------------------




def test_level_probe_is_band_limited_per_output():
    """A broadband burst into a subwoofer is mostly energy it cannot reproduce, so the level read
    back would describe the crossover rather than the amplifier."""
    from corrector.sweep import level_probe, probe_levels
    probe = level_probe({0: (20.0, 20000.0), 1: (20.0, 80.0)}, fs=FS, lead=0.2)
    assert probe.buffer.shape[1] == 2
    lo_slot = probe.slots[1]
    sub = probe.buffer[lo_slot[0]:lo_slot[1], 1]
    spec = np.abs(np.fft.rfft(sub))
    freqs = np.fft.rfftfreq(len(sub), 1.0 / FS)
    below = spec[freqs <= 80].sum()
    above = spec[(freqs > 200)].sum()
    assert below > above * 5, "the sub's burst must be mostly below its crossover"
    # And the slots read back the level that was played.
    mono = np.zeros(len(probe.buffer))
    for c, g in ((0, 1.0), (1, 0.05)):
        a, b = probe.slots[c]
        mono[a:b] += probe.buffer[a:b, c] * g
    lv = probe_levels(mono, probe)
    assert lv[0] > lv[1] + 15, lv
    assert lv[0] > -40 and lv[1] < -40, "one healthy, one clearly too quiet"


# ---- microphone calibration ------------------------------------------------


def test_mic_calibration_is_removed_from_the_level_comparison():
    """Each output is probed inside its OWN passband, so the readings sit on different parts of the
    mic's response -- and a calibrated mic deviates most at the extremes, exactly where a sub lives.
    Left uncorrected, the mic's own curve is reported as a level mismatch between the outputs."""
    from corrector.calibration import MicCal, band_mean_db
    # A mic that reads 5 dB low below ~100 Hz and is flat above 200 Hz.
    cal = MicCal(freqs=np.array([10., 20., 50., 80., 200., 1000., 20000.]),
                 gains_db=np.array([-6., -5., -5., -5., 0., 0., 0.]),
                 sens_factor_db=0.0, serial="TEST")
    assert abs(band_mean_db(cal, 20, 80) - (-5.0)) < 0.2, "sub's band sits on the low reading"
    assert abs(band_mean_db(cal, 20, 20000)) < 0.5, (
        "a full-range channel's RMS is dominated by the flat top of the band, because the probe is "
        "band-limited WHITE noise -- a log-spaced mean would wrongly weight the bass")
    # Two outputs that are genuinely level-matched must read as matched once the mic is removed.
    raw = {0: -20.0, 2: -25.0}
    bands = {0: (20.0, 20000.0), 2: (20.0, 80.0)}
    corrected = {c: v - band_mean_db(cal, *bands[c]) for c, v in raw.items()}
    assert abs(raw[0] - raw[2]) > 4.5, "uncorrected, the mic invents a 5 dB mismatch"
    assert abs(corrected[0] - corrected[2]) < 0.5, "corrected, they read as matched"
    assert band_mean_db(None, 20, 80) == 0.0, "no calibration is a no-op, not a guess"


def test_timing_does_not_need_the_mic_calibration():
    """One mic filters every channel identically, and a COMMON filter cannot change the relative lag
    between two of them -- so the alignment's timing is mic-independent by construction. Guarded
    because 'apply the calibration everywhere' looks like an obvious improvement and is not."""
    from scipy.signal import butter, sosfiltfilt
    a, b = _imp(5.0), _imp(9.0)
    plain = sync.band_lag(a, b, FS, passbands.FULL_RANGE)["lag_ms"]
    # Any common linear filter standing in for a mic response leaves the lag alone.
    sos = butter(2, [40 / (0.5 * FS), 15000 / (0.5 * FS)], btype="bandpass", output="sos")
    miked = sync.band_lag(sosfiltfilt(sos, a), sosfiltfilt(sos, b), FS,
                          passbands.FULL_RANGE)["lag_ms"]
    assert abs(plain - miked) < 0.05, (plain, miked)


def test_measurement_mode_is_entered_before_the_recorder_opens():
    """Entering measurement mode restarts every engine and polls each until it reports Running --
    seconds of work. Doing that INSIDE the play call meant the recording buffer was already full of
    silence before a sample came out: the progress bar finished before any sound, and the level check
    reported "nothing reached the microphone" on a healthy system. So prepare is its own call, made
    before the stream opens, and always released afterwards."""
    import inspect
    from corrector import runtime
    for fn in (runtime.measure_levels_split, runtime.measure_split):
        src = inspect.getsource(fn)
        i_prep = src.index("measure_prepare")
        i_stream = src.index("sd.InputStream")
        assert i_prep < i_stream, f"{fn.__name__}: must prepare BEFORE opening the recorder"
        assert "finally:" in src and "measure_release" in src, \
            f"{fn.__name__}: measurement mode must be released even on failure"



def test_level_bursts_are_loud_enough_to_measure_against_a_room():
    """Peak-normalised noise is ~12 dB below its peak in RMS, and band-limiting drops it further, so
    the bursts were far quieter than music and easily lost in a room's noise floor -- the one thing a
    level CHECK must not be. Normalise to RMS instead, so a narrow-band burst (a sub) is as LOUD as
    a full-range one rather than merely sharing its peak."""
    from corrector.sweep import level_probe, PROBE_RMS_DBFS, PROBE_PEAK_CEIL
    probe = level_probe({0: (20.0, 20000.0), 2: (20.0, 80.0)}, fs=FS, lead=0.2)
    for c, (a, b) in probe.slots.items():
        x = probe.buffer[a:b, c].astype(np.float64)
        rms_db = 20 * np.log10(np.sqrt(np.mean(x ** 2)))
        peak = float(np.max(np.abs(x)))
        assert abs(rms_db - PROBE_RMS_DBFS) < 1.0, (c, rms_db)
        assert peak <= PROBE_PEAK_CEIL + 1e-6, (c, peak)
    assert PROBE_RMS_DBFS > -20.0, "quieter than this is lost in a normal room"


def test_the_level_check_auto_ranges_instead_of_assuming():
    """The gain between a digital level and what the microphone hears is a property of the
    amplifier, the distance and the mic -- unknowable in advance. So the flow starts quiet and
    raises the excitation only as far as needed, then sweeps at THAT level so the whole measurement
    is consistent. A level loud enough for a quiet system would be startling on a loud one."""
    strips = _strips_21()
    tries = []

    def measure_levels(level_dbfs):
        tries.append(level_dbfs)
        # A system with 50 dB of acoustic loss: only loud excitation clears the noise floor.
        return {"levels": {c: level_dbfs - 50.0 for c in (0, 1, 2)}, "noise_dbfs": -85.0}

    used = {}

    def measure_irs(level_dbfs=None):
        used["level"] = level_dbfs
        return {0: _imp(5.0), 1: _imp(5.0), 2: _driver(_imp(5.0), 20.0, 80.0)}

    rec = sync.run_alignment(strips, FS, measure_levels, measure_irs, lambda d: None)
    assert tries[0] == sync.PROBE_START_DBFS, "must start quiet"
    assert len(tries) > 1, "must raise the level when the first try is too quiet"
    assert tries == sorted(tries), "the level only ever goes up"
    assert max(tries) <= sync.PROBE_MAX_DBFS, "never past the ceiling (noise clips above it)"
    assert rec["levels"]["ok"] is True, rec["levels"]["problems"]
    assert used["level"] == rec["excitation_dbfs"], "the sweep uses the level that worked"


def test_auto_range_gives_up_honestly_when_even_maximum_is_too_quiet():
    """With enough acoustic loss no digital level can help, and the advice must change from
    'turn this channel up' to 'the test signal is already at maximum -- turn the amplifier up'."""
    strips = _strips_21()

    def measure_levels(level_dbfs):
        # Audible but never clearing the noise floor, even at maximum -- so it is "too quiet",
        # not "silent": silence is a wiring fault, this is a gain problem.
        return {"levels": {c: level_dbfs - 55.0 for c in (0, 1, 2)}, "noise_dbfs": -85.0}

    rec = sync.run_alignment(strips, FS, measure_levels,
                             lambda level=None: {}, lambda d: None)
    assert rec["ok"] is False
    assert rec["excitation_dbfs"] == sync.PROBE_MAX_DBFS, "must have tried the loudest it can"
    joined = " ".join(rec["levels"]["problems"])
    assert "already at its maximum" in joined and "AMPLIFIER" in joined


def test_a_card_attenuating_in_hardware_is_named_as_the_cause():
    """A USB card's own mixer sits AFTER Antinode: the engine's fader, the strips' trims and the
    routing can all read 0 dB while the card throws away 18 dB. It then looks like "everything is
    too quiet", and the natural response -- turning the amplifier up -- leaves the system running
    with the digital signal attenuated and analog gain compensating, the worst way round for noise.
    Found on the real rig, where the mains card sat at -18 dB and the sub card at 0."""
    rep = sync.level_report(
        {0: -67.0, 1: -67.0, 2: -45.0}, {0: "FL", 1: "FR", 2: "Sub"},
        noise_dbfs=-77.0, excitation_dbfs=-13.0, at_max=True,
        card_gains={"hw:Audio": {"control": "PCM", "percent": 57, "db": -18.0},
                    "hw:Audio_1": {"control": "Headphones", "percent": 100, "db": 0.0}})
    assert rep["ok"] is False
    first = rep["problems"][0]
    assert "hardware volume at -18 dB" in first, "the CAUSE must lead, not its consequences"
    assert "TURN THE AMPLIFIER DOWN FIRST" in first, "raising it is an 18 dB jump; say so"
    assert "amixer -c Audio" in first, "give the actual command"
    assert not any("Audio_1" in p for p in rep["problems"]), "a card at 0 dB is not a problem"


def test_attenuated_cards_are_raised_automatically_before_measuring():
    """A card's own mixer sits AFTER everything Antinode does, so leaving it down means measuring
    (and listening to) a system that is quiet for an invisible reason. Put it at full scale and let
    the AMPLIFIER set the level: correct for noise, and the only way the measurement sees the
    resolution the DAC actually has."""
    strips = _strips_21()
    raised = []
    gains = {"hw:Audio": {"control": "PCM", "percent": 57, "db": -18.0},
             "hw:Audio_1": {"control": "Headphones", "percent": 100, "db": 0.0}}

    def set_gain(dev, percent):
        raised.append((dev, percent))
        return ""                               # no error

    def measure_levels(level_dbfs):
        return {"levels": {c: -40.0 for c in (0, 1, 2)}, "noise_dbfs": -85.0}

    rec = sync.run_alignment(strips, FS, measure_levels,
                             lambda level=None: {0: _imp(5.0), 1: _imp(5.0),
                                                 2: _driver(_imp(5.0), 20.0, 80.0)},
                             lambda d: None, card_gains=gains, set_card_gain=set_gain)
    assert raised == [("hw:Audio", 100)], "only the attenuated card is touched"
    assert rec["cards_raised"] == [{"device": "hw:Audio", "was_db": -18.0, "control": "PCM"}]
    joined = " ".join(rec["levels"]["notes"])
    assert "raised to full scale" in joined and "amplifier" in joined, (
        "the user must be told the system just got louder and where to set the level now")
    # Once raised it is no longer reported as a problem.
    assert not any("hardware volume" in p for p in rec["levels"]["problems"])



def test_the_wizard_aligns_the_engine_not_whatever_routing_displays():
    """Routing can be showing this computer while the ENGINE is a Pi. Sizing the measurement from
    the displayed config meant a 2-channel desktop config was used to align a 2.1 appliance."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._sync_worker)
    assert "eng.get_config()" in src, "the wizard must read the ENGINE's routing"
    i_cfg = src.index("cfg = ")
    assert "U.hw" not in src[:src.index("run_alignment")], \
        "no part of the measurement may be sized from the displayed config"




# ---- measurement by hot-swap ------------------------------------------------


def test_measurement_never_opens_a_device():
    """The root-cause fix for the intermittent silent card. Bringing up an snd-aloop cable is a race
    (docs/backlog.md): a fresh cable can overflow, be recovered, and wedge -- both ends RUNNING, both
    pointers advancing, silence delivered forever. Production is immune only because it starts its
    cables once at boot. So measurement stops building cables altogether and hot-swaps the standing
    chain's config instead; the race cannot be entered because nothing is ever opened."""
    import inspect
    from corrector import remote
    src = inspect.getsource(remote)
    assert not hasattr(remote, "_measure_chain_enter"), "the spare-cable path must be gone"
    assert not hasattr(remote, "_SourceFeeder"), "no writer of our own to a cable we built"
    assert "legacy_cables" not in src, "no escape hatch back to the racy path"
    for fn in (remote.play_probe, remote.play_sweep):
        assert "hotswap" in inspect.getsource(fn), f"{fn.__name__} must take the hot-swap path"


def test_hotswap_keeps_the_devices_section_byte_identical():
    """CamillaDSP only swaps seamlessly when `devices` is unchanged -- and an unchanged devices
    section is also exactly what guarantees no cable is reopened. So the running config is read back
    and only its processing replaced; the devices come through untouched, by construction."""
    from corrector import remote
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig(inputs=2, outputs=3, enabled=True, strips=_strips_21(),
                         playback_device="hw:Audio")
    live = {"devices": {"samplerate": 48000, "chunksize": 4096, "capture_samplerate": 44100,
                        "resampler": {"type": "AsyncSinc", "profile": "Balanced"},
                        "enable_rate_adjust": True,
                        "capture": {"type": "Alsa", "device": "hw:Loopback,1,1",
                                    "channels": 2, "format": "S32_LE"},
                        "playback": {"type": "Alsa", "device": "hw:Audio",
                                     "channels": 2, "format": "S32_LE"}},
            "filters": {"old": {}}, "mixers": {"old": {}}, "pipeline": [{"old": True}]}
    out = remote._hotswap_pipeline(live, cfg, "hw:Audio", only_out=0)
    assert out["devices"] == live["devices"], "devices must survive byte-for-byte"
    assert out["pipeline"] != live["pipeline"], "the processing must actually be replaced"
    # Only the addressed output is live; the rest are muted, so one output is excited at a time
    # through its own real signal path.
    muted = {m["dest"]: (m["sources"] == []) for m in out["mixers"]["route"]["mapping"]}
    assert muted.get(0) is False, "the addressed output must pass signal"
    assert all(v for k, v in muted.items() if k != 0), "every other output must be silent"


@pytest.mark.slow
def test_the_output_swaps_are_anchored_on_the_audio_not_the_wall_clock():
    """The bug this guards, as reported: "the right speaker plays a noise twice and the sub sounds
    like it is playing two signals at two different volumes".

    Isolation is a mute pattern swapped between segments, which needs no sample accuracy -- but it
    does need to be in step with the SOUND. `aplay` spends time writing a temp file, spawning,
    opening the loopback and prefilling it: measured at ~0.385 s on the appliance, more than the
    whole gap between bursts. Scheduling the swaps from the moment the play call was issued put
    every one of them that far early, so each burst was radiated partly by the previous output and
    partly by its own. The schedule must therefore hang off the audio being HEARD -- the engines
    report their capture level, and the buffer leads in with silence -- not off the wall clock.
    """
    import threading
    import time
    from corrector import remote, remote_measure
    fs, lead, seg, startup, guard = 48000, 0.3, 0.5, 0.6, 0.2
    outs = [0, 1, 2]
    switch_at = [int(lead * fs), int((lead + seg) * fs), int((lead + 2 * seg) * fs)]
    swaps, t_audio = [], {}
    real = (remote_measure._focus, remote_measure._play_buffer_alsa, remote_measure.PLAY)

    class Engine:
        def levels(self):
            # Silent until the audio actually starts -- which is `startup` after the play call.
            live = t_audio.get("t0") and time.monotonic() >= t_audio["t0"]
            return {"capture_rms": [-20.0 if live else -120.0]}

    class Play:
        primary = Engine()
        def measure_restore(self):
            pass

    def play(buf, rate, dev):
        t_audio["t0"] = time.monotonic() + startup
        time.sleep(startup + lead + len(outs) * seg)
        return ""

    try:
        remote_measure.PLAY = Play()
        remote_measure._focus = lambda out, corrected=False: (swaps.append((time.monotonic(), out)), "")[1]
        remote_measure._play_buffer_alsa = play
        t_call = time.monotonic()
        r = remote_measure._hotswap_play(None, fs, outs, switch_at, guard=guard)
        assert not r.get("error"), r
    finally:
        remote_measure._focus, remote_measure._play_buffer_alsa, remote_measure.PLAY = real

    assert [o for _t, o in swaps] == outs, f"each output must get the signal in turn: {swaps}"
    audio_t0 = t_audio["t0"] - lead          # where buffer sample 0 landed, in audio time
    for i, out in enumerate(outs[1:], start=1):
        when = swaps[i][0] - audio_t0        # the swap, in buffer time
        burst = switch_at[i] / fs
        assert burst - seg < when < burst, (
            f"the swap to output {out} landed at {when:.2f}s of buffer time, outside the "
            f"{burst - seg:.2f}-{burst:.2f}s silence before its burst")
        # ...and NOT where the wall clock would have put it, which is what was wrong.
        assert abs((swaps[i][0] - t_call) - (burst - guard)) > startup / 2.0, (
            "the swap is still being scheduled from the call, not from the audio")
    assert isinstance(threading.current_thread(), threading.Thread)


def test_the_engines_are_put_back_however_the_play_ends():
    from corrector import remote
    import inspect
    src = inspect.getsource(remote._hotswap_play)
    assert "PLAY.measure_restore()" in src and "finally:" in src


@pytest.mark.slow
def test_offset_resolution_is_far_finer_than_a_crossover_needs():
    """Sub-millisecond is the requirement: at an 80 Hz crossover 1 ms is 29 degrees of phase, and
    how deeply the sub and mains cancel through the overlap depends on it. This pins how finely the
    method can resolve an offset between two engines, in the band they actually share, with room
    noise present -- so a regression in the correlation or the sub-sample interpolation shows up as
    a number rather than as a vague loss of quality."""
    from scipy.signal import butter, sosfilt

    def imp(ms, n=16384):
        x = np.zeros(n)
        i = ms * 1e-3 * FS
        k = int(np.floor(i))
        x[k], x[k + 1] = 1.0 - (i - k), i - k        # fractional-sample placement
        return x

    def noisy(x, snr_db, seed):
        rng = np.random.default_rng(seed)
        return x + rng.standard_normal(len(x)) * float(np.sqrt(np.mean(x ** 2))) \
            * 10 ** (-snr_db / 20)

    band = passbands.shared_band(passbands.FULL_RANGE, (20.0, 80.0))
    for true_ms in (0.05, 0.25, 1.0):
        errs = []
        for seed in range(8):
            mains = noisy(imp(5.0), 25, seed)
            sub = noisy(_driver(imp(5.0 + true_ms), 20.0, 80.0), 25, seed + 100)
            ref = noisy(_driver(imp(5.0), 20.0, 80.0), 25, seed + 200)
            # The crossover's own group delay is common to sub and ref, so it cancels here and what
            # remains is purely the offset under test.
            got = (sync.band_lag(mains, sub, FS, band)["lag_ms"]
                   - sync.band_lag(mains, ref, FS, band)["lag_ms"])
            errs.append(abs(got - true_ms))
        worst = max(errs)
        assert worst < 0.02, f"{true_ms} ms offset recovered to only {worst:.3f} ms"
    # And the wizard's acceptance tolerance stays comfortably above that noise floor.
    assert sync.ALIGN_TOL_MS <= 0.5, "a looser tolerance than this is audible at a crossover"


def test_the_level_check_analysis_is_not_quadratic():
    """The bug this guards, as reported: "there was maybe 15 seconds between the loudness tests".

    The offset of the recording against the probe was found with np.correlate on the full-rate
    envelope. That is a direct O(n*m) sum with no FFT: a 160,000-tap kernel over a 320,000-sample
    signal, 2.6e10 multiply-adds, ~4.5 s -- and it ran twice per round, once for the levels and
    once for the noise floor. Four auto-range rounds is 36 s of arithmetic to read six numbers.
    The search now runs on a decimated envelope at the resolution the answer is used at.
    """
    import time
    import numpy as np
    from corrector import sweep
    fs = 48000
    probe = sweep.level_probe({0: (20.0, 20000.0), 1: (20.0, 20000.0), 2: (20.0, 80.0)}, fs=fs)
    delay = int(0.73 * fs)
    rec = np.zeros(len(probe.buffer) + 3 * fs)
    rec[delay:delay + len(probe.buffer)] += np.asarray(probe.buffer).sum(axis=1) * 0.1
    rec += np.random.default_rng(1).standard_normal(len(rec)) * 1e-4

    t = time.monotonic()
    off = sweep.probe_offset(rec, probe)
    levels = sweep.probe_levels(rec, probe, offset=off)
    noise = sweep.probe_noise_floor(rec, probe, offset=off)
    took = time.monotonic() - t
    assert took < 0.5, f"the whole analysis took {took:.2f}s; it used to be ~9 s"
    # Still correct, which is the point of doing it at 10 ms resolution rather than not at all.
    assert abs(off - delay) < 0.02 * fs, f"offset off by {(off - delay) / fs * 1000:.0f} ms"
    assert sorted(levels) == [0, 1, 2] and all(v > -60.0 for v in levels.values()), levels
    assert noise < min(levels.values()) - 20.0, (noise, levels)
    # And the two readings must agree on where the probe is -- one search, one answer.
    assert sweep.probe_levels(rec, probe) == levels, "an unshared search must find the same offset"


def test_the_wizards_explanations_wrap():
    """The bug this guards: "the error messages about too low volume don't wrap to fit the wizard
    panel". imgui's BulletText measures with wrapping off and renders with no wrap width, so a
    push_text_wrap_pos around it does nothing and the long lines -- which are long precisely because
    they explain what to fix -- ran off the side of the modal."""
    import glob
    import os
    import inspect
    from corrector import gui_widgets
    pkg = os.path.dirname(os.path.abspath(gui_widgets.__file__))
    for path in sorted(glob.glob(os.path.join(pkg, "gui*.py"))):
        src = open(path, encoding="utf-8").read()
        assert "imgui.bullet_text(" not in src, f"{os.path.basename(path)} still uses bullet_text"
    body = inspect.getsource(gui_widgets._bullet)
    assert "push_text_wrap_pos" in body and "text_unformatted" in body


def test_the_loudest_test_level_is_the_users_choice_and_cannot_lie():
    """-13 dBFS was a constant with no way to say "my speakers need more than that".

    It was also, with the old noise bursts, the point where the peak guard began eating everything
    asked for: their crest factor is ~12.5 dB, so every request above about -13 came out as the same
    sound at the same level. A ceiling the user can raise is only useful if raising it does
    something, so the burst is a swept one (crest ~4.7 dB) and the control is clamped to what that
    can actually deliver rather than to a number that reads louder.
    """
    import numpy as np
    from corrector import sweep
    from corrector.hardware import Send, Strip
    from corrector.sync import PROBE_MAX_DBFS, PROBE_START_DBFS, run_alignment

    top = sweep.reachable_max_dbfs()
    assert -8.0 < top < -4.0, f"a swept burst should reach about -6 dBFS, got {top}"
    assert PROBE_MAX_DBFS < top, "the default must stay politely below the maximum"

    # Every level below the ceiling is delivered as asked; above it, nothing more exists.
    for want in (-24.0, -18.0, -13.0, -9.0):
        p = sweep.level_probe({0: (20.0, 20000.0)}, fs=48000, rms_dbfs=want)
        a, b = p.slots[0]
        x = np.asarray(p.buffer[a:b, 0], dtype=float)
        got = 20.0 * np.log10(np.sqrt(np.mean(x ** 2)))
        assert abs(got - want) < 0.6, f"asked {want}, got {got:.1f}"
        assert np.max(np.abs(x)) <= sweep.PROBE_PEAK_CEIL + 1e-6

    strips = [Strip(out=0, name="FL", sends=[Send(input=0)]),
              Strip(out=1, name="FR", sends=[Send(input=1)])]

    def run(max_dbfs):
        tried = []

        def levels(lvl):
            tried.append(lvl)
            return {"levels": {0: -70.0, 1: -70.0}, "noise_dbfs": -60.0}   # never loud enough

        rec = run_alignment(strips, 48000, levels, lambda l: {}, lambda d: "",
                            max_attempts=1, max_dbfs=max_dbfs)
        return rec, tried

    rec, tried = run(-13.0)
    assert max(tried) == -13.0 and rec["max_dbfs"] == -13.0, tried
    rec, tried = run(top)
    assert max(tried) == top, f"a raised ceiling must actually be tried: {tried}"
    # An impossible request is clamped, not attempted several times over.
    rec, tried = run(0.0)
    assert rec["max_dbfs"] == top and max(tried) == top, tried
    assert len(tried) == len(set(tried)), f"the same level was tried twice: {tried}"
    # ...and it can be turned DOWN, for a system loud enough that -13 is startling.
    rec, tried = run(-21.0)
    assert max(tried) == -21.0 and min(tried) <= PROBE_START_DBFS, tried


def test_a_silent_bass_only_output_is_diagnosed_as_a_microphone_problem():
    """Asked as "no signal from channel 2. Is this the sub? That channel obviously only plays very
    low frequencies."

    Both halves of that were the report's fault. It named the output without its number, so which
    speaker it meant was a guess; and it gave the same advice for a silent subwoofer as for a silent
    tweeter -- check the amplifier and the wiring -- when the overwhelmingly likely cause for a
    20-80 Hz channel is the microphone. A laptop's built-in one is typically 20-30 dB down at 50 Hz,
    so a working subwoofer measures as silence while being plainly audible in the room.
    """
    from corrector.hardware import Crossover, Send, Strip
    from corrector.sync import LF_ONLY_HZ, _strip_bands, level_report
    strips = [Strip(out=0, name="FL", sends=[Send(input=0)]),
              Strip(out=1, name="FR", sends=[Send(input=1)]),
              Strip(out=2, name="Sub", sends=[Send(input=0), Send(input=1)],
                    lowpass=Crossover(freq=80.0, order=4))]
    labels = {int(s.out): s.name for s in strips}
    bands = _strip_bands(strips, 48000)
    assert bands[2][1] <= LF_ONLY_HZ and bands[0][1] > LF_ONLY_HZ

    sub = level_report({0: -42.0, 1: -42.5, 2: -1000.0}, labels, noise_dbfs=-70.0,
                       bands=bands)["problems"][0]
    # Which speaker, unambiguously: the name AND the number the rest of the UI uses.
    assert "Sub (output 3)" in sub, sub
    assert "20-80 Hz" in sub, "say what band it actually plays"
    assert "microphone" in sub.lower() and sub.lower().index("microphone") < sub.lower().index(
        "amplifier"), "the microphone comes first for a bass-only channel"

    # A full-range channel with nothing on it is a different fault and keeps the direct advice.
    fl = level_report({0: -1000.0, 1: -42.5, 2: -40.0}, labels, noise_dbfs=-70.0,
                      bands=bands)["problems"][0]
    assert "FL (output 1)" in fl and "amplifier" in fl
    assert "20-30 dB down" not in fl, "do not blame the microphone for a silent tweeter"

    # A merely QUIET sub gets the same steer appended to the level advice.
    q = level_report({0: -42.0, 1: -42.5, 2: -66.0}, labels, noise_dbfs=-70.0,
                     bands=bands)["problems"][0]
    assert "Sub (output 3)" in q and "low-frequency response" in q, q

    # And with no bands supplied at all it still works, just without the extra steer.
    plain = level_report({2: -1000.0}, labels)["problems"][0]
    assert "Sub (output 3)" in plain and "20-30 dB down" not in plain


def test_a_subwoofer_is_not_mistaken_for_a_disconnected_channel():
    """Reported as: "the sweep portion complaining about no signal is especially weird since the sub
    passes the volume check."

    Both halves were right, and the difference between the two steps is the whole bug. The level check
    band-limits each burst to that output's OWN passband, so a subwoofer is judged on equal terms. The
    sweep is full-range, and the dead-channel test compared PEAK amplitudes across channels -- which
    measures bandwidth as much as level. Deconvolving a full-range sweep gives a sharp impulse; a sub
    returns only the two octaves it can reproduce, so the same energy is spread over a slow waveform.

    Measured on this sweep: a healthy 80 Hz sub peaks 48 dB below a full-range main, and the test
    condemned anything more than 40 dB down. On ENERGY the same sub is 25 dB down and a channel with
    nothing on it is 95 dB down, so the threshold now sits in a 35 dB-wide gap.
    """
    import numpy as np
    from scipy.signal import butter, sosfilt
    from corrector.runtime import DEAD_IR_DB
    from corrector.sweep import deconvolve, make_sweep

    fs = 48000
    sweep = make_sweep(duration=4.0, fs=fs)
    x = np.asarray(sweep.excitation, dtype=float)
    delay = 240

    def ir_of(band, gain=1.0):
        y = x.copy()
        if band:
            lo, hi = band
            y = sosfilt(butter(4, [lo / (fs / 2), min(0.99, hi / (fs / 2))],
                               btype="bandpass", output="sos"), y)
        rec = np.zeros(len(y) + 2 * fs)
        rec[delay:delay + len(y)] = y * gain
        rec += np.random.default_rng(1).standard_normal(len(rec)) * 1e-5
        full = deconvolve(rec, sweep)
        st = delay + sweep.ref_index - delay
        return full[st:st + int(0.5 * fs)]

    main, sub, nothing = ir_of((20.0, 20000.0)), ir_of((20.0, 80.0)), ir_of(None, gain=0.0)

    def rel_db(ir, ref, how):
        return 20.0 * np.log10(max(how(ir), 1e-30) / max(how(ref), 1e-30))

    peak = lambda a: float(np.max(np.abs(a)))
    energy = lambda a: float(np.sqrt(np.mean(np.square(a))))

    # The premise: on PEAK a healthy sub really is past the old -40 dB line.
    assert rel_db(sub, main, peak) < -40.0, "the old test would not have misfired; premise gone"
    # ...and on ENERGY it is nowhere near the new one, while nothing-at-all is far past it.
    assert rel_db(sub, main, energy) > DEAD_IR_DB + 20.0, rel_db(sub, main, energy)
    assert rel_db(nothing, main, energy) < DEAD_IR_DB - 20.0, rel_db(nothing, main, energy)


def test_a_dead_channel_is_named_by_its_output_not_its_group_index():
    """"no signal from channel(s) 2" was a GROUP index -- neither the output number the rest of the UI
    uses nor anything a person can point at. Asked as "Is this the sub?"."""
    from corrector.runtime import MeasureParams, _group_name
    p = MeasureParams(out_device="", in_device=0, n_channels=3,
                      groups=[[0], [1], [2]], fs=48000)
    assert _group_name(p, 2) == "output 3"
    assert _group_name(p, 0) == "output 1"
    mixed = MeasureParams(out_device="", in_device=0, n_channels=3,
                          groups=[[0, 1], [2]], fs=48000)
    assert _group_name(mixed, 0) == "output 1+2" and _group_name(mixed, 1) == "output 3"
    # Nothing to go on: say so rather than inventing a number.
    assert _group_name(MeasureParams(out_device="", in_device=0, n_channels=2,
                                     groups=[], fs=48000), 1) == "group 1"


def test_the_correction_measurement_is_sized_by_the_engine_not_the_open_tab():
    """Reported as: "correction measuring uses the speaker setup that's in the active Routing tab
    rather than the setup on the selected output device ... I need to change to be viewing the
    Antinode 2.1 in order to see 2.1 for measuring."

    U.n_channels follows whichever instance the Routing tab shows, so with the Mac's 2.0 on screen a
    2.1 appliance was measured as two channels and the subwoofer was never swept. Whose speakers are
    being measured is not a function of what is on screen."""
    import inspect
    from corrector import gui_imgui
    cap = inspect.getsource(gui_imgui._capture_worker)
    assert "_engine_out_channels()" in cap, "the channel count must come from the engine"
    assert "range(U.n_channels)" not in cap, "not from the tab that happens to be open"
    # The accessor lives in gui_core with RT()/REC()/HW_RT() -- one place that knows which machine
    # a fact is about, rather than each worker deciding.
    from corrector import gui_core
    fn = inspect.getsource(gui_core.engine_routing)
    assert "RT().get_config()" in fn, "ask the machine that drives the speakers"
    assert "hw_host" in fn and "remote_host" in fn, (
        "U.hw is the right answer only when the tab IS the engine's machine")


def test_a_measurement_is_sized_by_the_engine_at_every_hop():
    """The test that should have existed before anyone was told measuring handles N channels.

    The algorithms always did -- passbands, the graph solve and staggered_excitation are all written
    for N. What was stereo was the WIRING: the channel count came from U.n_channels, which follows
    whichever instance the Routing tab has open, so with the Mac's 2.0 on screen a 2.1 appliance was
    measured as two channels and the subwoofer never swept. Every component was N-channel and the
    chain was not, which no per-component test could catch.

    So this walks the count through every hop with the Mac on screen and a 2.1 on the host, and
    asserts the three sides agree: what the capture worker measures, what the appliance plays, and
    what the analysis slices. Stubs stand in for the network and the microphone -- it proves the
    wiring, not the acoustics.
    """
    from corrector import gui_core, gui_imgui, gui_workers
    from corrector.gui_core import U
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    mac = HardwareConfig(inputs=2, outputs=2, strips=[
        Strip(out=0, sends=[Send(input=0)], device="Speakers", device_channel=0),
        Strip(out=1, sends=[Send(input=1)], device="Speakers", device_channel=1)]).normalise()
    pi = HardwareConfig(inputs=2, outputs=3, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1),
        Strip(out=2, name="Sub", sends=[Send(input=0), Send(input=1)], device="hw:Audio_1",
              device_channel=0, lowpass=Crossover(freq=80.0, order=4))]).normalise()

    class FakeRT:
        def get_config(self):
            return pi

    def appliance_would_play(groups):
        """remote.play_sweep_hotswap's grouping rule, which is what actually reaches the speakers."""
        outs = sorted(int(s.out) for s in pi.strips)
        g = [[int(c) for c in grp if int(c) in outs] for grp in (groups or [])]
        return [x for x in g if x] or [[o] for o in outs]

    saved = (U.hw, U.hw_host, U.remote_host, U.n_channels, U.engine_hw,
             gui_core.RT, gui_workers.RT, U.measure_mixed)
    try:
        gui_core.RT = gui_workers.RT = lambda: FakeRT()
        U.hw, U.hw_host, U.remote_host = mac, "", "antinode.local:8080"
        U.n_channels, U.engine_hw, U.measure_mixed = 2, None, False

        assert gui_core.engine_out_channels() == 3, "the host's outputs, not the tab's"
        n_out = gui_imgui._engine_out_channels()
        groups = [[c] for c in range(n_out)]
        assert n_out == 3 and groups == [[0], [1], [2]]
        assert appliance_would_play(groups) == groups, "the host must play what the analysis slices"

        # Mixed mode adds a stereo pair, and that has to survive the round trip too -- the hot-swap
        # focus used to excite one output at a time regardless, silently misreading every segment.
        mixed = groups + [[0, 1]]
        assert appliance_would_play(mixed) == mixed

        # An 8-channel host is not a special case; nothing in the chain is written for three.
        wide = HardwareConfig(inputs=2, outputs=8, strips=[
            Strip(out=c, sends=[Send(input=c % 2)], device="hw:Eight", device_channel=c)
            for c in range(8)]).normalise()

        class WideRT:
            def get_config(self):
                return wide

        gui_core.RT = gui_workers.RT = lambda: WideRT()
        assert gui_core.engine_out_channels() == 8
        assert gui_imgui._engine_out_channels() == 8
    finally:
        (U.hw, U.hw_host, U.remote_host, U.n_channels, U.engine_hw,
         gui_core.RT, gui_workers.RT, U.measure_mixed) = saved


def test_the_design_adopts_the_layout_of_the_system_it_measured():
    """Reported as: "the sub seems to just labeled 2 and is rendered as if its full range".

    Sizing the MEASUREMENT from the engine was only half the fix. The design's own idea of the system
    -- how many channels, which is the sub, whether bass management applies -- still came from
    U.layout, which follows the Routing tab. So a 2.1 measured into a 2.0 design produced a third
    channel with no name (layouts.get("2.0").label(2) is literally "2") and no role, drawn and
    corrected as a full-range main.
    """
    from corrector import gui_core, gui_imgui, gui_workers, layouts
    from corrector.gui_core import U
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    assert layouts.get("2.0").label(2) == "2", "the premise: an out-of-range channel has no name"

    pi = HardwareConfig(inputs=2, outputs=3, strips=[
        Strip(out=0, name="FL", role="main", sends=[Send(input=0)],
              device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", role="main", sends=[Send(input=1)],
              device="hw:Audio", device_channel=1),
        Strip(out=2, name="Sub", role="sub", sends=[Send(input=0)], device="hw:Audio_1",
              device_channel=1, lowpass=Crossover(freq=80.0, order=4))]).normalise()

    class FakeRT:
        def get_config(self):
            return pi

    saved = (U.n_channels, U.layout, U.bass_enabled, U.sub_channel, U.hw_host, U.remote_host,
             U.engine_hw, gui_core.RT, gui_workers.RT, gui_workers._save_settings, U.status)
    try:
        gui_core.RT = gui_workers.RT = lambda: FakeRT()
        gui_workers._save_settings = lambda: None
        U.hw_host, U.remote_host, U.engine_hw = "", "127.0.0.1:9", None
        U.n_channels, U.layout, U.bass_enabled, U.sub_channel = 2, "2.0", False, 2

        gui_imgui._adopt_engine_layout(gui_imgui._engine_out_channels())

        assert U.n_channels == 3 and U.layout == "2.1"
        assert U.bass_enabled is True, "a sub is bass-managed, not a third main"
        assert U.sub_channel == 2
        lay = layouts.get(U.layout)
        assert [lay.label(c) for c in range(3)] == ["FL", "FR", "SUB"], "the sub has a name now"

        # The sub's ROLE comes from the engine's own strips, not from assuming which index it is.
        moved = HardwareConfig(inputs=2, outputs=3, strips=[
            Strip(out=0, name="Sub", role="sub", sends=[Send(input=0)],
                  device="hw:Audio_1", device_channel=0, lowpass=Crossover(freq=80.0, order=4)),
            Strip(out=1, name="FL", role="main", sends=[Send(input=0)],
                  device="hw:Audio", device_channel=0),
            Strip(out=2, name="FR", role="main", sends=[Send(input=1)],
                  device="hw:Audio", device_channel=1)]).normalise()

        class MovedRT:
            def get_config(self):
                return moved

        gui_core.RT = gui_workers.RT = lambda: MovedRT()
        U.n_channels, U.engine_hw = 2, None
        gui_imgui._adopt_engine_layout(3)
        assert U.sub_channel == 0, "the sub is where the routing says it is"

        # Idempotent when the engine already agrees: no state churn, no saved settings. This runs
        # from the poller now, so writing on every call would save settings several times a second.
        saves = []
        gui_workers._save_settings = lambda: saves.append(1)
        gui_core.RT = gui_workers.RT = lambda: FakeRT()      # sub back on channel 2
        U.n_channels, U.layout, U.bass_enabled, U.sub_channel, U.engine_hw = 3, "2.1", True, 2, None
        before = (U.layout, U.bass_enabled, U.sub_channel)
        gui_imgui._adopt_engine_layout(3)
        assert (U.layout, U.bass_enabled, U.sub_channel) == before
        assert saves == [], "an unchanged answer must not be written back"

        # ...but a STALE layout is corrected even when the channel count already matches, which is
        # the case that matters at startup: U.layout is restored from settings and describes
        # whichever tab was open when the app last closed, not the engine. Left at "2.0" on a 2.1
        # appliance, _layout().has_sub is False, bass management forces itself off and the crossover
        # control is never drawn -- "looks like I can't even configure the bass crossover frequency".
        U.n_channels, U.layout, U.bass_enabled, U.engine_hw = 3, "2.0", False, None
        gui_imgui._adopt_engine_layout(3)
        assert (U.layout, U.bass_enabled) == ("2.1", True), (U.layout, U.bass_enabled)
        assert saves, "a real change is persisted"
    finally:
        (U.n_channels, U.layout, U.bass_enabled, U.sub_channel, U.hw_host, U.remote_host,
         U.engine_hw, gui_core.RT, gui_workers.RT, gui_workers._save_settings, U.status) = saved


def test_an_excitation_is_written_at_the_rate_the_device_runs_at():
    """Reported as a 2.1 sweep where "FL and FR have huge discrepancy" and the sub "rendered as if
    its full range". Both were one cause, and I introduced it by routing the sweep through the
    engines: the buffer is generated at 48 kHz and the program cable is pinned at AirPlay's 44.1 kHz,
    because shairport cannot emit anything else. A raw hw: write does not resample and does not
    complain -- measured on the appliance, one second of 48 kHz audio took 1.13 s to play, aplay
    returning success -- so everything came out 8.8% slow.

    Nothing downstream survives that: staggered segments land 0.18 s, 0.66 s and 1.15 s late against
    an extractor searching +/-85 ms, so each channel's response is taken from the wrong place by a
    different amount, and the deconvolution reference no longer matches the recording.
    """
    import inspect
    from corrector import remote

    # The decision is its own function, separate from the check that verifies it. They shared a
    # lookup at first, so a test that defeated the resample defeated the guard too -- and the guard
    # reported success on exactly the case it was written for.
    assert inspect.getsource(remote._write_rate).count("running") == 1
    play = inspect.getsource(remote._play_buffer_alsa)
    assert "_write_rate(device, fs)" in play, "the rate must come from the device"
    assert "resample_poly" in play, "and the buffer must be brought to it"
    assert "_dev.running(device).rate" in play, "then verified against the device, not by timing"
    assert "time-scaled" in play, "and said plainly when it is wrong"
    # Timing was the first attempt and does not work: aplay's ~0.4 s startup swamps an 8.8% error on
    # any convenient buffer length. Make sure nobody reinstates it as the check.
    assert "expect * 1.03" not in play, "a duration heuristic cannot see this; check the rate"


def test_an_output_with_no_transient_does_not_get_a_made_up_arrival():
    """The bug behind "the bass does not sound great" on a freshly designed 2.1 profile.

    A subwoofer's impulse response has no arrival to find. 20-80 Hz content has a 12-50 ms period, so
    a whole IR window of it is a slow oscillation with a maximum somewhere and no transient anywhere,
    and "the first peak above -10 dB of the window peak" fires on the first sample. Measured on this
    appliance: 0.9 dB of contrast before the sub's "peak" against 38-56 dB for the mains.

    The number that came out was not merely useless. It was the LARGEST of the three, so
    inter_channel_align made it the reference and delayed both mains to meet it -- 11.7 and 15.4 ms --
    putting the mains and the sub 338 degrees apart at the crossover, which is very nearly
    cancellation. One unmeasurable channel corrupted every channel.
    """
    import numpy as np
    from corrector.export import inter_channel_align
    from corrector.sweep import arrival_is_measurable

    fs = 48000
    n = int(0.5 * fs)
    t = np.arange(n) / fs

    # A main: a real impulse, quiet before it.
    main = np.zeros(n)
    main[240] = 1.0
    main[260:400] = np.random.default_rng(0).standard_normal(140) * 0.05
    # A sub: band-limited, so a continuous wobble at roughly one level throughout.
    sub = (np.sin(2 * np.pi * 45 * t) + 0.6 * np.sin(2 * np.pi * 31 * t)) * 0.3

    assert arrival_is_measurable(np.abs(main), int(np.argmax(np.abs(main))), 0, fs)
    assert not arrival_is_measurable(np.abs(sub), int(np.argmax(np.abs(sub))), 0, fs), (
        "a slow oscillation has a maximum, not an arrival")

    class Corr:
        def __init__(self):
            self.level_db = 0.0

    # With the sub's bogus arrival present and LATEST, everything is dragged to it.
    bogus = {0: 100, 1: 105, 2: 700}
    _g, bad = inter_channel_align({c: Corr() for c in bogus}, fs, bogus)
    assert bad[0] > 10.0 and bad[1] > 10.0, bad

    # Absent instead, the mains align to each other and the sub is left alone rather than guessed.
    _g, good = inter_channel_align({c: Corr() for c in (0, 1, 2)}, fs, {0: 100, 1: 105})
    assert good.get(0, 0.0) <= 0.11 and good.get(1, 0.0) == 0.0, good
    assert good.get(2, 0.0) == 0.0, "no arrival means no delay, not a delay of zero-by-accident"


def test_a_band_limited_output_is_timed_inside_the_band_it_shares():
    """Refusing to invent an arrival is only half an answer: a subwoofer's delay IS measurable, just
    not by peak-picking. It is cross-correlated against a full-range output inside the band the two
    actually share, with a zero-phase band-pass so the measurement filter adds no group delay -- the
    same method the alignment wizard already uses pairwise.

    Checked against a known delay, and for the polarity report, which matters here: at a crossover an
    inverted subwoofer cancels rather than sums, so it has to be named rather than "aligned" to.
    """
    import numpy as np
    from corrector.sync import arrivals_in_band

    fs = 48000
    n = int(0.5 * fs)
    from scipy.signal import butter, sosfilt, sosfiltfilt
    # A clean direct arrival as the reference. A dense broadband noise tail was the first version and
    # it biased the correlation by -1.6 ms: in the 20-113 Hz band the tail carries comparable energy
    # to a single-sample impulse once both are band-limited, so it pulls the peak. Real room decay is
    # there in a measurement, but the direct sound dominates it -- which is the case being tested.
    imp = np.zeros(n)
    imp[240] = 1.0
    lp = butter(4, 80.0 / (fs / 2), btype="lowpass", output="sos")

    shift = 96                                       # 2 ms later, and only in the bass
    sub_raw = np.zeros(n)
    sub_raw[240 + shift] = 1.0
    # Built ZERO-PHASE, so the ground truth is exactly `shift`. A causal low-pass would add its own
    # group delay -- ~4.4 ms for 4th order at 80 Hz -- and the first version of this test called the
    # resulting 6.4 ms a failure when it was the right answer to a different question.
    sub = sosfiltfilt(lp, sub_raw)

    bands = {0: (20.0, 20000.0), 2: (20.0, 80.0)}
    got, notes = arrivals_in_band({0: imp, 2: sub}, {0: 1000}, fs, bands)
    assert 2 in got, notes
    measured = got[2] - got[0]
    # 0.5 ms of tolerance: the band-pass skirt leaves a consistent ~0.25 ms bias, which is 7 degrees
    # at 80 Hz -- far inside what a crossover cares about, and measured rather than assumed.
    assert abs(measured - shift) < 0.5e-3 * fs, (
        f"timed {measured / fs * 1e3:.2f} ms against a true {shift / fs * 1e3:.2f} ms")

    # It tracks, rather than happening to be right at one delay.
    for true_shift in (0, 48, 240):
        raw = np.zeros(n)
        raw[240 + true_shift] = 1.0
        g, _ = arrivals_in_band({0: imp, 2: sosfiltfilt(lp, raw)}, {0: 1000}, fs, bands)
        err = abs((g[2] - g[0]) - true_shift) / fs * 1e3
        assert err < 0.5, f"at {true_shift / fs * 1e3:.2f} ms the error was {err:.2f} ms"

    # And the crossover's OWN group delay is part of the arrival, which is the point of measuring it
    # rather than assuming it: a causally low-passed sub really does arrive later, and by how much is
    # a property of the filter that no amount of geometry would tell you.
    causal = sosfilt(lp, sub_raw)
    got_c, _n = arrivals_in_band({0: imp, 2: causal}, {0: 1000}, fs, bands)
    extra = (got_c[2] - got[2]) / fs * 1e3
    assert 3.0 < extra < 6.0, f"the low-pass should add ~4 ms of group delay, measured {extra:.2f} ms"
    assert any("no transient" in nt for nt in notes), notes

    # Inverted polarity is reported, not silently aligned to.
    _got, inv_notes = arrivals_in_band({0: imp, 2: -sub}, {0: 1000}, fs, bands)
    assert any("POLARITY" in nt for nt in inv_notes), inv_notes

    # Nothing shares its band: left absent, and said so.
    _got2, alone = arrivals_in_band({0: imp, 2: sub}, {0: 1000}, fs,
                                    {0: (500.0, 20000.0), 2: (20.0, 80.0)})
    assert 2 not in _got2 and any("no other output shares" in nt for nt in alone), alone


def test_every_response_curve_shares_one_reference_level():
    """Reported as: "from the graph it looks like the sub is plotted 40 dB higher on the axis than
    intended". Measured on the capture it came from: 44.7 dB.

    Each curve was shifted so that ITS OWN median across 200-2000 Hz sat at 0 dB. For a subwoofer that
    band is the stopband -- nothing is there -- so the whole curve was lifted by however far down its
    stopband happened to be, and its 25 Hz output plotted level with the mains' midrange. Worse than
    ugly: a crossover is a statement about the RELATIVE level of two outputs, and per-curve
    normalisation destroys precisely that, so there was no way to see where the sub and mains cross.
    """
    import numpy as np
    from scipy.signal import butter, sosfiltfilt

    from corrector import gui_imgui as g

    fs = 48000
    n = int(0.5 * fs)
    rng = np.random.default_rng(7)
    main = np.zeros(n)
    main[240] = 1.0
    main[241:2000] += rng.standard_normal(1759) * 0.01
    sub = sosfiltfilt(butter(4, 80.0 / (fs / 2), btype="lowpass", output="sos"), main) * 1.0

    saved = (g.U.fs, g.U.groups, g.U.positions, g.U.fr)
    try:
        g.U.fs = fs
        g.U.groups = [[0], [1], [2]]
        g.U.positions = {0: {0: main, 1: main.copy(), 2: sub}}
        g._compute_fr()
        curves = {lab: (f, sm) for lab, (f, sm) in g.U.fr.items()}
        assert len(curves) == 3, curves.keys()

        def at(label, hz):
            f, sm = curves[label]
            return float(sm[int(np.argmin(np.abs(f - hz)))])

        sub_label = [k for k in curves if k not in ("FL", "FR", "0", "1")][0]
        # The mains define the reference, so they sit near 0 dB in the reference band...
        for m in ("0", "FL"):
            if m in curves:
                assert abs(at(m, 1000)) < 6.0, at(m, 1000)
        # ...and the sub is far BELOW them there, which is the whole point.
        assert at(sub_label, 1000) < -25.0, (
            f"the sub plots at {at(sub_label, 1000):.1f} dB at 1 kHz; it reproduces nothing there")
        # In its own passband it is comparable to the mains, so the crossover is visible.
        assert abs(at(sub_label, 40) - at("0" if "0" in curves else "FL", 40)) < 12.0
        # And it rolls off: well down by 300 Hz, further by 3 kHz.
        assert at(sub_label, 300) < at(sub_label, 50) - 15.0
        assert at(sub_label, 3000) < at(sub_label, 300)
    finally:
        g.U.fs, g.U.groups, g.U.positions, g.U.fr = saved


def test_a_response_plot_does_not_depend_on_how_loud_the_sweep_was():
    """Reported as: "the plotted frequency response is clearly plotted too low ... suggests
    dependencies somewhere". It did, and the dependency was the excitation level.

    spatial_stats returns ABSOLUTE dB. The Correct tab's before/after drew the measured and predicted
    curves unlevelled, against a target curve that is always at 0 dB -- so the pair sat wherever the
    sweep happened to be loud, and dropped 18 dB the moment the measurement path got quieter. Both
    curves are levelled by the SAME offset, so the correction's effect (the whole point of the graph)
    is untouched while its absolute height stops meaning anything.
    """
    import numpy as np
    from corrector.analyze import REF_BAND, reference_level
    from corrector.design import spatial_stats

    fs = 48000
    rng = np.random.default_rng(11)
    ir = np.zeros(4096)
    ir[64] = 1.0
    ir[65:900] += rng.standard_normal(835) * 0.02

    placed = []
    for scale in (1.0, 10 ** (-18 / 20), 10 ** (12 / 20)):
        f, db, _ = spatial_stats([ir * scale], fs, 1 << 14)
        levelled = db - reference_level(f, db)
        m = (f >= REF_BAND[0]) & (f <= REF_BAND[1])
        placed.append(float(np.median(levelled[m])))
    assert max(abs(v) for v in placed) < 0.01, (
        f"the same response plotted at {placed} for three different sweep levels")

    # An empty band must not shift a curve by a NaN.
    assert reference_level(np.array([10.0, 20.0]), np.array([1.0, 2.0])) == 0.0

    # And the pair is levelled TOGETHER: a correction of +6 dB must still read as +6 dB.
    f, db, _ = spatial_stats([ir], fs, 1 << 14)
    corr = np.full_like(db, 6.0)
    off = reference_level(f, db)
    meas, pred = db - off, (db + corr) - off
    assert abs(float(np.median((pred - meas))) - 6.0) < 1e-9


def test_one_owner_for_the_display_reference():
    """Seven places subtracted "the median of 200-2000 Hz" independently, so fixing the subwoofer's
    plot in one of them put the Correct tab's before/after out of step with the Measure tab's. The
    display paths go through analyze.reference_level now."""
    from tests.split_modules import gui_source

    # The whole app, not `gui_imgui` alone. This read `inspect.getsource(gui_imgui)` until the
    # curve code moved to `gui_plots` on 2026-08-29, and then went green while looking at a module
    # that no longer contained a single one of the paths it is about -- the same silent narrowing
    # the service guards were given `service_source()` for a week earlier.
    src = gui_source()
    # The display paths must not hand-roll it any more.
    assert "np.median(db[(f >= 200) & (f <= 2000)])" not in src
    assert "mean_db -= np.median(mean_db[(f >= 200) & (f <= 2000)])" not in src
    assert src.count("reference_level(") >= 3, "the curve paths should share the one helper"


def test_a_measurement_does_not_depend_on_where_the_music_comes_from(monkeypatch):
    """This test used to assert the opposite, and the change is deliberate.

    Found by measuring: a 2.1 sweep came back as three channels of noise with no arrivals, and it
    looked like a dead room. The excitation is written to the bus, and the tee's source then followed
    the routing's CAPTURE device -- so with a hardware input as the program, the tee was reading that
    and the excitation reached nothing. The first response was to make prepare REFUSE and say so,
    which was honest but wrong: measuring the speakers has nothing to do with where the music comes
    from, and telling someone to change their program source in order to measure is backwards.

    The dependency is inverted now (feeder.py): the tee always reads the bus, a feeder copies a
    hardware source onto it, and a measurement pauses the feeder. So prepare succeeds whatever the
    program source is, and the refusal is gone.
    """
    import inspect
    from corrector import remote

    src = inspect.getsource(remote.measure_prepare)
    assert "the excitation is injected into" not in src, (
        "the refusal was replaced by inverting the dependency, not by hiding it")
    assert "feeder.pause()" in src, "the bus is freed for the excitation instead"

    # And the property the refusal was protecting still holds: a measurement never half-happens.
    # Nothing may write the bus while the excitation does.
    from corrector import feeder
    assert "one snd-aloop cable admits one writer" in inspect.getsource(feeder.pause).lower() \
        or "one writer" in inspect.getsource(feeder.pause).lower(), (
        "why the feeder must be paused should be stated where it is paused")


def test_a_subwoofer_does_not_drag_the_mains_down_fifty_decibels():
    """Found while checking that the correction is right for the sub, on a real 2.1 measurement.

    `level_db` is the median across 200-2000 Hz -- the mid-band for a loudspeaker, the STOPBAND for
    a subwoofer. "Attenuate the louder channels down to the quietest" then compared them there: the
    sub measured -89 dB against the mains' -39, so both mains were trimmed 49 dB to match a channel
    that simply does not reproduce the band being compared.

    Same mistake, same place, as the arrival with no transient and the plot that lifted the sub
    44.7 dB: a band-limited output judged by a full-range measure. A band-limited channel is now
    identified and left alone -- its level against the mains is a crossover decision, set by the
    routing and by what the alignment measures in the band they share.
    """
    from corrector.export import BAND_LIMITED_BELOW_DB, inter_channel_align

    class C:
        def __init__(self, db):
            self.level_db = db

    # The measured 2.1: mains within a dB of each other, sub 50 dB down in the mid-band.
    gains, _ = inter_channel_align({0: C(-39.2), 1: C(-40.2), 2: C(-89.0)}, 48000)
    assert gains[2] == 0.0, "the sub must not be the reference"
    assert abs(gains[0]) < 2.0 and abs(gains[1]) < 2.0, gains
    assert abs(abs(gains[0] - gains[1]) - 1.0) < 0.11, "the mains are still matched to each other"

    # A genuinely quiet MAIN is still matched -- the rule keys on being band-limited, not on being
    # quiet, so a 6 dB channel imbalance is corrected exactly as before.
    gains, _ = inter_channel_align({0: C(-40.0), 1: C(-46.0)}, 48000)
    assert gains[0] == -6.0 and gains[1] == 0.0, gains

    # The boundary is stated, not implied.
    assert -40.0 < BAND_LIMITED_BELOW_DB < -12.0
    # Just inside the threshold, the quiet channel is still MATCHED -- as the reference, since the
    # policy attenuates toward the quietest and never boosts. So the loud one carries the trim.
    edge = inter_channel_align({0: C(-40.0), 1: C(-40.0 + BAND_LIMITED_BELOW_DB + 1.0)}, 48000)[0]
    assert edge[0] != 0.0 and edge[1] == 0.0, edge

    # The rule keys on being far below the LOUDEST channel, not on an absolute level -- so a
    # subs-only design (two subwoofers and nothing else) still matches them to each other, which is
    # what you want. "Band-limited" is a statement about a channel's place in a SET.
    gains, _ = inter_channel_align({0: C(-89.0), 1: C(-90.0)}, 48000)
    assert gains[0] == -1.0 and gains[1] == 0.0, gains


def test_an_excitation_buffer_too_narrow_for_its_groups_says_so():
    """It used to fail as "index 2 is out of bounds for axis 1 with size 2", three frames down in
    numpy, naming neither the channel nor the buffer -- so a request that simply did not fit read
    as a bug in the sweep. A 2.1's third output hit this whenever n_channels was left at its
    stereo default."""
    import pytest
    from corrector.sweep import make_sweep, staggered_excitation
    sw = make_sweep(duration=0.2, fs=48000)
    with pytest.raises(ValueError, match="need 3"):
        staggered_excitation(sw, 2, [[0], [1], [2]])
    assert staggered_excitation(sw, 3, [[0], [1], [2]]).buffer.shape[1] == 3


def test_a_through_engines_sweep_never_builds_the_direct_buffer():
    """The hot-swap path plays a 2-channel bus buffer of its own and needs none of the direct
    path's setup. Deciding after building it meant a 2.1 crashed on a buffer it would not have
    used -- before reaching the branch that handles it correctly."""
    from corrector import remote_measure
    seen = {}
    real = remote_measure.play_sweep_hotswap
    try:
        def _stub(p):
            seen["called"] = p
            return {"ok": True}
        remote_measure.play_sweep_hotswap = _stub
        r = remote_measure.play_sweep({"through_engines": True, "groups": [[0], [1], [2]],
                                       "n_channels": 2, "duration": 0.2})
        assert r == {"ok": True} and "called" in seen, (r, seen)
    finally:
        remote_measure.play_sweep_hotswap = real
