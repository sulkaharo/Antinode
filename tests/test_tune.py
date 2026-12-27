"""The closed loop: what makes iterating on measurements safe to automate.

The dangerous part of automatic tuning is not the arithmetic, it is that measured data is partly
random, so a loop that always applies its last answer can end up shipping something worse than one
pass. These tests are mostly about the safeguards.
"""
import numpy as np

from corrector import tune


def _flat(_f):
    return np.zeros_like(np.asarray(_f, float))


def test_the_score_ignores_level_because_the_master_fader_owns_it():
    """A correction is not worse for being quieter, and a loop that thought so would spend its
    passes chasing the volume control."""
    f = np.geomspace(20, 20000, 512)
    a = np.zeros_like(f)
    assert tune.deviation_db(f, a, _flat) < 0.01
    assert abs(tune.deviation_db(f, a + 7.0, _flat)
               - tune.deviation_db(f, a, _flat)) < 0.01


def test_the_score_rises_with_real_error():
    f = np.geomspace(20, 20000, 512)
    tilt = 3.0 * np.log2(f / 1000.0)
    assert tune.deviation_db(f, tilt, _flat) > tune.deviation_db(f, tilt * 0.5, _flat) > 0.2


# ---- crossover alignment ----------------------------------------------------------------

def _band_ir(fs, n, lo, hi, delay_samples=0, invert=False):
    """A band-limited impulse, optionally delayed and flipped -- a speaker, near enough."""
    from scipy.signal import butter, sosfilt
    x = np.zeros(n)
    x[n // 8] = 1.0
    if lo > 0:
        x = sosfilt(butter(4, lo / (fs / 2), btype="highpass", output="sos"), x)
    if hi < fs / 2:
        x = sosfilt(butter(4, hi / (fs / 2), btype="lowpass", output="sos"), x)
    if delay_samples:
        x = np.roll(x, int(delay_samples))
    return -x if invert else x


def test_a_sub_wired_out_of_polarity_is_diagnosed_as_polarity_not_as_delay():
    """Both polarities are always tried, because an inverted subwoofer is common and the fix is a
    flip -- not the delay that happens to look equivalent at one frequency and wrong either side of
    it. Half a period at 80 Hz is 6.25 ms, comfortably inside any useful search range, so with only
    one polarity on the table the two really are indistinguishable.

    The test that this is not being disguised as delay: an inverted sub must come back with the
    SAME delay as an upright one, and the flag flipped.
    """
    fs, n, xo = 48000, 8192, 80.0
    main = _band_ir(fs, n, 0, xo * 4)
    upright = tune.align_crossover(main, _band_ir(fs, n, 0, xo), fs, xo)
    flipped = tune.align_crossover(main, _band_ir(fs, n, 0, xo, invert=True), fs, xo)
    assert flipped.invert is True and upright.invert is False, (upright, flipped)
    assert abs(flipped.delay_ms - upright.delay_ms) < 0.2, (
        f"polarity leaked into the delay: {upright.delay_ms:.2f} vs {flipped.delay_ms:.2f} ms")


def test_a_delayed_sub_is_pulled_back_by_exactly_what_delayed_it():
    """Measured against the same pair undelayed, because the answer legitimately also compensates
    the crossover filter's OWN group delay -- a 4th-order 80 Hz lowpass is about 4.5 ms late by
    construction, and correcting that is the useful part of the job, not an error."""
    fs, n, xo = 48000, 8192, 80.0
    main = _band_ir(fs, n, 0, xo * 4)
    base = tune.align_crossover(main, _band_ir(fs, n, 0, xo), fs, xo)
    late = tune.align_crossover(
        main, _band_ir(fs, n, 0, xo, delay_samples=int(0.003 * fs)), fs, xo)
    assert abs((base.delay_ms - late.delay_ms) - 3.0) < 0.2, (
        f"3 ms of delay should move the answer by 3 ms: {base.delay_ms:.2f} -> {late.delay_ms:.2f}")


def test_applying_the_alignment_leaves_nothing_further_to_find():
    """Idempotence, which is the real "do not invent work" test: once the pair is aligned, running
    the search again asks for essentially nothing. A loop whose correction step keeps finding more
    to do on unchanged data would never converge."""
    fs, n, xo = 48000, 8192, 80.0
    main = _band_ir(fs, n, 0, xo * 4)
    sub = _band_ir(fs, n, 0, xo)
    first = tune.align_crossover(main, sub, fs, xo)
    aligned = np.roll(sub, int(round(first.delay_ms * 1e-3 * fs)))
    again = tune.align_crossover(main, aligned, fs, xo)
    assert abs(again.delay_ms) < 0.2, f"still asking for {again.delay_ms:.2f} ms after aligning"
    assert again.improvement_db < 0.2, again


def test_alignment_refuses_to_buy_level_by_digging_a_hole_in_the_crossover():
    """Scored on mean-of-dB, not on summed energy. A cancellation notch is enormous in dB and
    barely moves a linear total, so an energy score will happily trade the middle of the crossover
    for level either side of it -- which is the exact failure this is meant to prevent."""
    fs, n, xo = 48000, 8192, 80.0
    main = _band_ir(fs, n, 0, xo * 4)
    sub = _band_ir(fs, n, 0, xo)
    al = tune.align_crossover(main, sub, fs, xo)
    f = np.fft.rfftfreq(1 << 14, 1.0 / fs)
    A = np.fft.rfft(main, 1 << 14)
    B = np.fft.rfft(sub, 1 << 14)
    shift = np.exp(-2j * np.pi * f * al.delay_ms * 1e-3)
    tot = np.abs(A + (-1 if al.invert else 1) * B * shift)
    band = (f >= xo / 2) & (f <= xo * 2)
    depth = 20 * np.log10((tot[band].max() + 1e-12) / (tot[band].min() + 1e-12))
    assert depth < 20.0, f"the chosen alignment leaves a {depth:.0f} dB notch in the crossover"


# ---- the loop's safeguards --------------------------------------------------------------

def test_a_run_keeps_the_best_pass_and_not_the_last_one():
    """The safeguard that makes automation safe at all. Measured data is partly random, so a loop
    that always ships its final answer can end up worse than a single pass."""
    run = tune.Run()
    tune.decide(run, 4.0, max_passes=5)
    tune.decide(run, 2.5, max_passes=5)
    keep, stop = tune.decide(run, 3.9, max_passes=5)
    assert keep is False
    assert run.best_index == 1 and run.best_score == 2.5
    assert "best one is kept" in stop, stop


def test_a_run_stops_when_the_gain_is_inside_measurement_scatter():
    """Past this point the loop is fitting the microphone's own repeatability, and each pass still
    costs headroom."""
    run = tune.Run()
    tune.decide(run, 3.00, max_passes=5)
    keep, stop = tune.decide(run, 2.95, max_passes=5)
    assert keep is True, "a small gain is still a gain and is kept"
    assert "converged" in stop, stop


def test_a_run_that_keeps_improving_uses_its_passes_and_then_stops():
    run = tune.Run()
    stops = []
    for s in (5.0, 4.0, 3.0, 2.0, 1.0):
        _keep, stop = tune.decide(run, s, max_passes=5)
        stops.append(stop)
    assert stops[:-1] == ["", "", "", ""], stops
    assert "5 passes" in stops[-1], stops[-1]
    assert run.best_score == 1.0


def test_the_first_pass_never_stops_the_run():
    """There is nothing to compare it with, and a run that ended on its first measurement would
    simply be the manual Verify with extra steps."""
    run = tune.Run()
    keep, stop = tune.decide(run, 3.0, max_passes=5)
    assert keep is True and stop == ""


def test_a_failed_measurement_ends_the_run_without_shipping_it():
    """A sweep that produced nothing must not be scored as an improvement, and must not be kept."""
    run = tune.Run()
    tune.decide(run, 3.0, max_passes=5)
    keep, stop = tune.decide(run, float("nan"), max_passes=5)
    assert keep is False and "usable measurement" in stop, stop
    assert run.best_score == 3.0


# ---- iterating at one seat, constrained by the others ------------------------------------

def test_a_single_seat_pass_declines_to_chase_what_the_other_seats_disagreed_about():
    """The multi-position question: measure three or five spots, then iterate at the middle one.

    The outer seats cannot be re-measured every pass -- that would mean moving the microphone
    between passes, which is the opposite of automatic -- but they have already said where they
    DISAGREE, and that spread is carried on the Correction. Weighting the residual by it lets the
    loop chase what every seat saw and refuse what only the middle one did, which is the whole
    difference between refining a correction and overfitting a chair.
    """
    from dataclasses import replace
    from corrector.design import Correction, refine_from_measured
    f = np.geomspace(20, 20000, 1025)
    fir = np.zeros(512); fir[0] = 1.0
    # The seats agreed everywhere except a narrow region around 300 Hz.
    std = np.where((f > 250) & (f < 360), 12.0, 0.0)
    c = Correction(fir=fir, fs=48000, taps=512, latency_samples=0, budget_taps=512,
                   freqs=f, measured_db=np.zeros_like(f), std_db=std)
    achieved = {0: (f, np.where((f > 250) & (f < 360), -6.0, 0.0))}   # a dip only here

    loose = refine_from_measured({0: c}, achieved, _flat, seat_weighted=False)[0]
    tight = refine_from_measured({0: replace(c)}, achieved, _flat, seat_weighted=True)[0]

    def gain_at(corr, f_lo, f_hi):
        H = 20 * np.log10(np.abs(np.fft.rfft(corr.fir, 2 * (len(f) - 1)))[:len(f)] + 1e-12)
        m = (f >= f_lo) & (f <= f_hi)
        return float(np.max(H[m]))

    assert gain_at(loose, 260, 350) > 1.5, "unweighted, it chases the one-seat dip"
    assert gain_at(tight, 260, 350) < gain_at(loose, 260, 350) / 2.0, (
        "weighted by seat agreement, it must largely decline to")


def test_damping_applies_a_fraction_so_a_repeated_loop_settles_instead_of_ringing():
    """Applying all of a partly-random error overshoots and then oscillates about the target.
    A fraction converges, because the next pass gets another look at whatever is left."""
    from dataclasses import replace
    from corrector.design import Correction, refine_from_measured
    f = np.geomspace(20, 20000, 1025)
    fir = np.zeros(512); fir[0] = 1.0
    c = Correction(fir=fir, fs=48000, taps=512, latency_samples=0, budget_taps=512,
                   freqs=f, measured_db=np.zeros_like(f))
    achieved = {0: (f, np.full_like(f, 0.0) + np.where(f > 5000, -4.0, 0.0))}

    def top_gain(corr):
        H = 20 * np.log10(np.abs(np.fft.rfft(corr.fir, 2 * (len(f) - 1)))[:len(f)] + 1e-12)
        return float(np.max(H[f > 6000]))

    full = top_gain(refine_from_measured({0: c}, achieved, _flat, damping=1.0)[0])
    half = top_gain(refine_from_measured({0: replace(c)}, achieved, _flat, damping=0.5)[0])
    assert full > 1.0, full
    assert 0.35 * full < half < 0.65 * full, f"damping 0.5 should roughly halve it: {full} {half}"


# ---- the loop as a whole ----------------------------------------------------------------

def _run_loop(scores, max_passes=5):
    """Drive `decide` with a scripted sequence of measurements; return (best, passes_used, why)."""
    run = tune.Run()
    shipped = None
    for i, s in enumerate(scores[:max_passes]):
        keep, stop = tune.decide(run, s, max_passes)
        if keep:
            shipped = s
        if stop:
            return shipped, i + 1, stop
    return shipped, len(scores[:max_passes]), "ran out"


def test_a_run_that_improves_then_falls_apart_ships_the_good_one():
    """The realistic bad case: two useful passes, then the refinement overshoots. Automation is
    only defensible if this ends better than not running at all."""
    shipped, used, why = _run_loop([5.0, 3.2, 2.4, 6.1, 6.4])
    assert shipped == 2.4, shipped
    assert used == 4, f"it should stop as soon as it regresses, used {used}"
    assert "best one is kept" in why


def test_a_room_that_was_already_right_costs_two_passes_and_changes_nothing_much():
    """A well-set-up system should not be churned. Two measurements to establish there is nothing
    to gain, then stop."""
    shipped, used, why = _run_loop([1.20, 1.18, 1.17, 1.16, 1.15])
    assert used == 2 and "converged" in why, (used, why)
    assert shipped == 1.18


def test_the_worst_case_of_a_five_pass_run_is_the_result_of_one_pass():
    """The guarantee that makes it safe to hand to a user: whatever the passes measure, what ships
    is never worse than the first pass, because a pass is only kept when it beat everything
    before it."""
    import random
    rng = random.Random(7)
    for _ in range(200):
        scores = [rng.uniform(0.5, 8.0) for _ in range(5)]
        shipped, _used, _why = _run_loop(scores)
        assert shipped is not None and shipped <= scores[0] + 1e-9, (scores, shipped)


# ---- how many sources the mode-nulling stage gets ----------------------------------------

def test_three_sources_null_modes_that_two_cannot_touch():
    """The measured reason the stage never did anything on this system.

    With two sources there is one degree of freedom, and `design_mode_null_lf` returned None on
    BOTH of the room's real multi-position measurements -- "the honest outcome in a symmetric room
    with two sources", as it says itself. A subwoofer is a third source somewhere else in the room,
    and modenull.plan_nulls has always known what that buys: "with N >= 3 sources most nulls are
    cheap ... the concrete benefit of running a subwoofer as its own corrected source". It was
    written for three and the caller only ever handed it two.

    Simulated so the coupling is known rather than hoped for: each mode is excited in proportion to
    where the source sits in it, and the sub sits where the mains do not.
    """
    from corrector.modal import estimate_common_poles
    from corrector.modenull import design_mode_null_lf
    rng = np.random.default_rng(3)
    fs, n = 48000, 24000
    room_modes = [(36.0, 1.4), (61.0, 0.7), (92.0, 0.5)]

    def room_ir(src_pos, mic_pos):
        t = np.arange(n) / fs
        h = np.zeros(n)
        h[int(0.004 * fs) + int(src_pos * 40)] = 1.0
        for k, (fq, t60) in enumerate(room_modes):
            amp = 0.35 * np.cos(np.pi * (k + 1) * src_pos) * np.cos(np.pi * (k + 1) * mic_pos)
            h += amp * np.exp(-6.9 * t / t60) * np.sin(2 * np.pi * fq * t)
        return h + rng.normal(0, 1e-4, n)

    src = {0: 0.18, 1: 0.82, 2: 0.50}          # FL, FR, and a sub somewhere else entirely
    seats = [{s: room_ir(p, m) for s, p in src.items()} for m in (0.45, 0.52, 0.60)]
    modes = estimate_common_poles({0: [s[0] for s in seats], 1: [s[1] for s in seats]}, fs)
    assert modes, "the room has to have modes for this to mean anything"

    two = design_mode_null_lf([{s: p[s] for s in (0, 1)} for p in seats], modes, fs,
                              sources=(0, 1), f_xo=80.0)
    three = design_mode_null_lf([{s: p[s] for s in (0, 1, 2)} for p in seats], modes, fs,
                                sources=(0, 1, 2), f_xo=80.0)
    assert two is None, "two sources in a symmetric room should honestly decline"
    assert three is not None, "a third source is what makes the null space big enough"
    assert three.report["n_nullable"] >= 1, three.report


def test_a_high_passed_satellite_is_not_a_low_frequency_source():
    """Counting sources by how many speakers there are would hand the stage a channel with nothing
    to contribute below the crossover, and the arithmetic would quietly rely on it."""
    from corrector import gui_imgui as G
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip
    saved_hw, saved_xo, saved_fs = G.U.hw, G.U.lfmode_xo, G.U.fs
    try:
        G.U.lfmode_xo, G.U.fs = 80.0, 48000
        G.U.hw = HardwareConfig(
            inputs=2, outputs=3, enabled=True,
            strips=[Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:A"),
                    Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:A",
                          highpass=Crossover(freq=120.0)),
                    Strip(out=2, name="Sub", sends=[Send(input=0)], device="hw:B")])
        got = G._lf_source_channels([0, 1, 2])
        assert got == (0, 2), f"the 120 Hz-high-passed satellite has no bass to offer; got {got}"
    finally:
        G.U.hw, G.U.lfmode_xo, G.U.fs = saved_hw, saved_xo, saved_fs


def test_the_subs_own_card_gets_the_third_sources_drive_filter(tmp_path):
    """Mode-nulling needs every source to apply its own share of the bass, and in a 2.1 the third
    source is on a different card driven by a different engine. `_emit_lf_mode` builds the split for
    the front pair and a subwoofer fell straight through it into the plain per-strip loop, where
    nothing looked at lf_modes at all -- so the third source's drive was designed, saved, and then
    dropped. That is the source whose absence makes the whole stage decline to act.
    """
    from corrector.export import build_device_config
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip
    firs = {}
    for ch in (0, 1, 2):
        p = tmp_path / f"lf_{ch}.wav"
        p.write_bytes(b"RIFF")               # only the path is read at build time
        firs[ch] = str(p)
    lf = {"crossover_hz": 80.0, "fir_files": firs, "delay_ms": 0.0, "invert": False}
    cfg = HardwareConfig(
        inputs=2, outputs=3, enabled=True, fs=48000,
        strips=[Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:A", device_channel=0),
                Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:A", device_channel=1),
                Strip(out=2, name="Sub", sends=[Send(input=0), Send(input=1)], device="hw:B",
                      device_channel=1, role="sub", lowpass=Crossover(freq=80.0))])

    sub_cfg = build_device_config(cfg, "hw:B", {}, lf_modes=lf, capture_device="hw:Loopback,1,2",
                                  backend="Alsa", out_channels=2)
    convs = {n: (f.get("parameters") or {}).get("filename")
             for n, f in (sub_cfg.get("filters") or {}).items() if f.get("type") == "Conv"}
    assert any(v == firs[2] for v in convs.values()), (
        f"the sub's card must convolve channel 2's drive; it has {convs}")
    assert not any(v in (firs[0], firs[1]) for v in convs.values()), (
        "and must not reference a filter for a speaker on the other card")
    # It has to be IN the signal path, not merely defined.
    used = {n for st in sub_cfg.get("pipeline", []) if st.get("type") == "Filter"
            for n in st.get("names", [])}
    assert used & set(convs), f"the drive is defined but never used: pipeline {sub_cfg['pipeline']}"

    mains_cfg = build_device_config(cfg, "hw:A", {}, lf_modes=lf,
                                    capture_device="hw:Loopback,1,1", backend="Alsa",
                                    out_channels=2)
    assert "lf_split" in (mains_cfg.get("mixers") or {}), (
        "the front pair still needs the split topology: high-passed mains plus a mono LF branch")


def test_the_mode_null_crossover_is_the_users_choice_and_not_overridden():
    """It was forced to equal the bass-management crossover, so a picker set to 100 Hz produced a
    design at 80 -- reported as "I had the UI set to 100 Hz, is that not plugged in?".

    The justification was wrong as well as silent: `_emit_lf_mode` high-passes the mains at the
    mode-null crossover AND gives them an LF branch low-passed at the same frequency, so the mains
    reproduce everything below it whatever the subwoofer is doing. There is no hole to prevent.

    What IS true is worth saying rather than acting on: above the sub's low-pass the sub stops
    contributing, so that band has two sources rather than three.
    """
    from corrector.gui_imgui import lf_source_ceiling
    assert lf_source_ceiling(100.0, True, 80.0), "asking above the sub's reach deserves a note"
    assert "80" in lf_source_ceiling(100.0, True, 80.0)
    assert lf_source_ceiling(80.0, True, 80.0) == "", "at or below it there is nothing to say"
    assert lf_source_ceiling(120.0, False, 80.0) == "", "no bass management, no ceiling"


# ---- what stopped mode-nulling from ever firing ------------------------------------------

def test_the_coupling_reference_is_the_strongest_source_not_the_first_one():
    """Every ratio is divided by the reference, so a weak reference amplifies both the ratios and
    their noise -- and `sources[0]` is an arbitrary ordering, which made whether a mode was nullable
    depend on which channel happened to be listed first. Measured on a real 2.1: referencing a main
    gave a relative spread of 0.451 against a 0.45 limit and the mode was refused; referencing the
    subwoofer, which coupled 6.4x harder, gave 0.338 on the same data.

    The normalised coupling vector is the same either way. This is conditioning, and it decided
    the answer.
    """
    from corrector.modenull import coupling_vectors
    from corrector.modal import Mode
    fs, n = 48000, 16384
    t = np.arange(n) / fs
    mode = Mode(f_hz=40.0, t60_s=0.9, t60_target_s=0.3, q=15.0)

    def ir(weight, seat, jitter):
        h = np.zeros(n)
        h[64] = 0.01
        return h + weight * seat * (1 + jitter) * np.exp(-6.9 * t / 0.9) * np.sin(2 * np.pi * 40 * t)

    # source 2 couples far harder than 0 and 1; seats differ only by the common seat factor.
    seats = [{0: ir(0.15, s, j), 1: ir(0.12, s, j), 2: ir(1.0, s, j)}
             for s, j in ((1.0, 0.0), (0.7, 0.02), (0.45, -0.02))]
    a = coupling_vectors(seats, [mode], fs, sources=(0, 1, 2))[0]
    b = coupling_vectors(seats, [mode], fs, sources=(2, 0, 1))[0]
    assert abs(a.dispersion - b.dispersion) < 0.05, (
        f"the answer must not depend on the order sources are listed in: "
        f"{a.dispersion:.3f} vs {b.dispersion:.3f}")


def test_adding_a_strong_source_does_not_fail_the_spread_test_by_scale_alone():
    """The spread is measured RELATIVE to the vector it is a spread of. An absolute figure means
    something different for every source set: adding a strongly-coupled subwoofer lengthens the
    vector, so the same proportional agreement crosses a fixed threshold purely because there is
    more vector to disagree about."""
    from corrector.modenull import coupling_vectors
    from corrector.modal import Mode
    fs, n = 48000, 16384
    t = np.arange(n) / fs
    mode = Mode(f_hz=40.0, t60_s=0.9, t60_target_s=0.3, q=15.0)

    def ir(weight, seat, jitter):
        h = np.zeros(n)
        h[64] = 0.01
        return h + weight * seat * (1 + jitter) * np.exp(-6.9 * t / 0.9) * np.sin(2 * np.pi * 40 * t)

    seats = [{0: ir(1.0, s, j), 1: ir(0.8, s, j), 2: ir(8.0, s, j)}
             for s, j in ((1.0, 0.0), (0.7, 0.03), (0.45, -0.03))]
    two = coupling_vectors([{s: p[s] for s in (0, 1)} for p in seats], [mode], fs, sources=(0, 1))[0]
    three = coupling_vectors(seats, [mode], fs, sources=(0, 1, 2))[0]
    assert three.dispersion < 3 * two.dispersion + 0.05, (
        f"an 8x-coupled third source inflated the spread from {two.dispersion:.3f} to "
        f"{three.dispersion:.3f} on data that agrees just as well")


def test_the_alignment_limit_and_the_retained_budget_are_one_decision():
    """They are two spellings of the same constraint: projecting the mode direction out leaves
    sqrt(1-a^2) of the drive, so an alignment IS a retained level. They were separate constants
    with different values -- 0.70 means -2.9 dB, beside a stated budget of -6 dB -- and the
    stricter silently won, so the declared budget was never reachable. A mode costing -3.0 dB,
    well inside -6, was refused for an alignment of 0.705 against a limit of 0.70."""
    from corrector.modenull import alignment_limit
    for retained in (-3.0, -6.0, -10.0):
        a = alignment_limit(retained)
        assert abs(20 * np.log10(np.sqrt(1 - a * a)) - retained) < 0.01, (retained, a)
    assert alignment_limit(-6.0) > 0.705, "the case that was refused must now fit"


def test_a_mode_that_cannot_afford_its_full_attenuation_gets_what_it_can_afford():
    """The planned attenuation is what a mode DESERVES on audibility grounds; what it can have is
    whatever the effort budget affords. Treating that as all-or-nothing threw the mode away
    whenever the full request did not fit -- on a real 2.1 the room's one mode asked for 11 dB,
    cost 12.5 dB of extra drive against a 10 dB ceiling, and was dropped, so the stage did nothing
    at all rather than the attenuation it could comfortably have had."""
    import inspect
    from corrector import modenull
    src = inspect.getsource(modenull.shape_drive)
    assert "want *= 0.6" in src, "the effort constraint needs the same graceful back-off as depth"
    calls = []
    real = modenull.solve_drive

    def spy(h, cps, freqs, sources, **kw):
        calls.append(kw.get("lam"))
        return real(h, cps, freqs, sources, **kw)
    try:
        modenull.solve_drive = spy
        freqs = np.linspace(0, 200, 256)
        h = np.ones((3, 256), complex)
        sc = type("SC", (), {"atten_db": 12.0, "nullable": True, "f_hz": 40.0,
                             "c": np.array([1.0, 0.9, 0.8], complex)})()
        modenull.shape_drive(h, [sc], freqs, (0, 1, 2), max_effort_db=0.0)
        lams = [c for c in calls if c is not None]
        assert len(lams) > 1, f"it must retry at a smaller request, not give up: {calls}"
        assert lams[-1] < lams[0], f"and the retries must ask for LESS: {lams}"
    finally:
        modenull.solve_drive = real


def test_a_successful_mode_null_design_does_not_crash_the_whole_design():
    """The failure path was the only one that worked.

    After the LF stage, one line summarised it as a seat-variance change -- a figure only the
    seat-fitting algorithm produces. A mode-null design has no `seat_std_before_db`, so the moment
    the stage actually SUCCEEDED the f-string raised AttributeError, the design aborted before it
    had corrected a single channel, and the user saw "design error". Every run that got as far as
    saving a profile was therefore a run where mode-nulling had declined.
    """
    from corrector.modenull import LFNullDesign
    d = LFNullDesign(firs={0: None}, fs=48000, f_xo=80.0, latency_samples=0, couplings=[],
                     report={"n_nullable": 1, "n_total": 1}, effort_db=3.0)
    assert not hasattr(d, "seat_std_before_db"), "the premise: it never had these fields"
    import inspect
    from corrector import gui_imgui
    src = inspect.getsource(gui_imgui._design_worker)
    assert 'hasattr(lf, "seat_std_before_db")' in src, (
        "the summary must be guarded by the fields it reads, not by whether lf is truthy")


def test_a_filters_own_group_delay_is_compensated_in_full_not_clipped():
    """The last thing standing between mode-nulling and working.

    The delay between the main and LF paths here is not an estimate from a room measurement -- it
    is the group delay of filters this program designed, read from their own coefficients. Capping
    it at the 30 ms meant for runaway acoustic estimates refuses to compensate a delay we created
    ourselves, and the residual lands squarely in the crossover. A mode-null drive is a long filter:
    on this room 43.9 ms against the cap left 13.9 ms uncompensated, a 10.2 dB dip through 80 Hz,
    and the stage was then discarded as "crossover would suck out". The better the LF filter, the
    more certainly it was thrown away.
    """
    from corrector.lfalign import align_crossover, FILTER_DELAY_CEILING_MS
    fs, n = 48000, 8192
    seat = {}
    for s in (0, 1):
        h = np.zeros(n)
        h[int(0.007 * fs)] = 1.0
        seat[s] = h
    unit = np.zeros(2048); unit[0] = 1.0
    # A deliberately long LF filter: 40 ms of bulk delay, far past the old 30 ms cap.
    late = np.zeros(8192); late[int(0.040 * fs)] = 1.0
    _d, _inv, _ok, detail = align_crossover(seat, {0: unit, 1: unit},
                                            {0: late, 1: late}, fs, 80.0)
    assert detail["mains_delay_ms"] > 30.0, (
        f"the mains must take the filter's whole delay, got {detail['mains_delay_ms']:.1f} ms")
    assert abs(detail["mains_delay_ms"] - detail["lf_group_delay_ms"]) < 1.0, detail
    assert FILTER_DELAY_CEILING_MS > 100.0, "the ceiling catches a broken filter, not a long one"


def test_the_identical_correction_warning_counts_the_LF_drives_too():
    """Reported as "antinode warns the new correction is byte identical to previous" on a design
    that had just gained mode-nulling -- several new filters, the mains newly high-passed, a
    different sound in the bass. The signature hashed only the per-channel FIRs, and the LF drives
    are separate files, so everything the new stage produced was invisible to it. A check that
    argues against work that was done is worse than no check."""
    from corrector.gui_imgui import _filter_signature
    from corrector.design import Correction
    fir = np.zeros(64); fir[0] = 1.0
    corrs = {0: Correction(fir=fir, fs=48000, taps=64, latency_samples=0)}
    a = _filter_signature(corrs)
    drive = np.zeros(128); drive[0] = 0.9
    b = _filter_signature(corrs, {"crossover_hz": 80.0, "delay_ms": 0.0, "invert": False,
                                  "firs": {0: drive}})
    assert a != b, "gaining a mode-null drive must change the signature"
    other = np.zeros(128); other[0] = 0.5
    c = _filter_signature(corrs, {"crossover_hz": 80.0, "delay_ms": 0.0, "invert": False,
                                  "firs": {0: other}})
    assert b != c, "and a DIFFERENT drive must too"


def test_selecting_the_registered_LF_variant_does_not_die_on_its_arguments():
    """`mode-null-lf` was called as (pos_irs, fs) against a signature of
    (position_irs, modes, fs) -- so fs landed in the modes slot, fs itself was missing, and
    choosing it raised TypeError and killed the design. It was also never passed `sources`, so
    even had it run it would have defaulted to the front pair: the two-source case that nulls
    nothing."""
    import inspect
    from corrector import gui_imgui
    src = inspect.getsource(gui_imgui._design_worker)
    assert "pos_irs, modes_for_null, U.fs, sources=lf_srcs" in src, (
        "the registered variant must be called with modes, fs and the source list")


def test_the_LF_sources_come_from_the_machine_that_drives_the_speakers():
    """The reason three separate "restart and re-design" rounds still produced no mode-nulling,
    with the app demonstrably running the fixed code -- its `code` stamp matched the tree exactly.

    `_lf_source_channels` read `U.hw`, which is the routing the Routing TAB is showing. With this
    Mac's stereo routing on screen it answered (0, 1) for a 2.1 appliance: two sources, the case
    that nulls nothing. So the stage returned None and the profile saved without lf_modes, for
    reasons that had nothing to do with the room. Same defect as the measurement being sized from
    the open tab, and the meters showing the engine's levels against the other machine's strips.
    """
    from corrector import gui_core, gui_hardware, gui_imgui
    from corrector.gui_core import U
    from corrector.hardware import HardwareConfig, Send, Strip
    mac = HardwareConfig(inputs=2, outputs=2, enabled=True, strips=[
        Strip(out=0, name="Left", sends=[Send(input=0)], device="hw:Mac"),
        Strip(out=1, name="Right", sends=[Send(input=1)], device="hw:Mac")])
    pi = HardwareConfig(inputs=2, outputs=3, enabled=True, strips=[
        Strip(out=0, name="FL", role="main", sends=[Send(input=0)], device="hw:Audio"),
        Strip(out=1, name="FR", role="main", sends=[Send(input=1)], device="hw:Audio"),
        Strip(out=2, name="Sub", role="sub", sends=[Send(input=0)], device="hw:Audio_1")])
    saved = U.hw, U.fs, U.lfmode_xo, gui_hardware.engine_routing
    try:
        U.hw, U.fs, U.lfmode_xo = mac, 48000, 120.0     # the tab shows the Mac...
        gui_hardware.engine_routing = lambda cached_ok=False: pi   # ...the Pi plays
        assert gui_hardware._lf_source_channels([0, 1, 2]) == (0, 1, 2), (
            "the sub is a source because the ENGINE has one, whatever the tab is showing")
    finally:
        U.hw, U.fs, U.lfmode_xo, gui_hardware.engine_routing = saved


def test_a_profile_records_why_the_LF_stage_did_or_did_not_act():
    """Three rounds of "restart and try again" went by with the answer sitting in a variable
    nobody wrote down. A profile that silently lacks mode-nulling has to be able to say why."""
    import inspect
    from corrector import gui_imgui
    src = inspect.getsource(gui_imgui._save_profile_worker)
    assert '"lfmode_note"' in src, "the LF stage's own verdict belongs in the saved profile"
