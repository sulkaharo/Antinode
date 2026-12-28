"""Direct unit tests for the UI-agnostic DSP orchestration module (`src/corrector/pipeline.py`)."""
from __future__ import annotations

import numpy as np

from corrector import pipeline


def _synthetic_ir(fs: int = 48000, delay_samp: int = 100, refl_gain: float = 0.25) -> np.ndarray:
    ir = np.zeros(fs // 4, dtype=np.float64)
    ir[delay_samp] = 1.0
    ir[delay_samp + 80] = refl_gain
    return ir


def test_design_verify_and_refine_pipeline_end_to_end():
    fs = 48000
    ir0 = _synthetic_ir(fs, 100, 0.25)
    ir1 = _synthetic_ir(fs, 105, 0.20)
    stages: list[str] = []

    res = pipeline.design_profile(
        positions=[{0: ir0, 1: ir1}],
        groups=[[0], [1]],
        arrivals={0: 100, 1: 105},
        fs=fs,
        target_name="Vocal clarity",
        realization="parallel",
        role_by_ch={0: "main", 1: "main"},
        name_by_ch={0: "FL", 1: "FR"},
        taps=4096,
        on_progress=lambda _pct, stage, _msg: stages.append(stage),
    )
    assert set(res["corrs"].keys()) == {0, 1}
    assert "channels" in stages and "coherence" in stages
    assert res["before_after"] and len(res["before_after"]["f"]) > 50

    ver = pipeline.score_verification(
        irs={0: ir0, 1: ir1, 2: ir0 + ir1},
        groups=[[0], [1], [0, 1]],
        fs=fs,
        target_name="Vocal clarity",
        role_by_ch={0: "main", 1: "main"},
        predicted_corrs=res["corrs"],
    )
    assert ver["dev_target"] is not None
    assert ver["dev_sum"] is not None
    assert ver["verdict"] == "verified"
    assert ver["curve"]["achieved"] is not None
    assert ver["curve"]["sum"] is not None

    refined, ba, changes = pipeline.refine_profile(
        res["corrs"],
        ver["achieved"],
        target_name="Vocal clarity",
        n_positions=1,
        role_by_ch={0: "main", 1: "main"},
        name_by_ch={0: "FL", 1: "FR"},
    )
    assert set(refined.keys()) == {0, 1}
    assert ba and len(ba["f"]) > 50
    assert len(changes) == 2 and all("max_db" in c and "rms_db" in c for c in changes)


def test_refine_profile_auto_trims_sub_from_acoustic_sum():
    """When Acoustic Sum is -3 dB below target in 30-80 Hz and sub has headroom, refine lifts the sub."""
    from dataclasses import replace as _replace
    from corrector import targets
    from corrector.parallel import design_channel_parallel

    fs = 48000
    ir_main = _synthetic_ir(fs, 100, 0.2)
    ir_sub = _synthetic_ir(fs, 120, 0.1)
    tgt_fn = targets.target_fn("Vocal clarity")
    c_main = design_channel_parallel([ir_main], fs, target_fn=tgt_fn, taps=4096)
    c_sub = design_channel_parallel([ir_sub], fs, target_fn=tgt_fn, taps=4096)
    # Give sub plenty of headroom (-12 dB) like a real subwoofer attenuated to match mains
    c_sub = _replace(c_sub, fir=np.asarray(c_sub.fir, float) * (10.0 ** (-12.0 / 20.0)))

    refined, _ba, changes = pipeline.refine_profile(
        {0: c_main, 1: c_sub},
        achieved={0: (c_main.freqs, c_main.predicted_db)},
        target_name="Vocal clarity",
        max_boost_db=6.0,
        role_by_ch={0: "main", 1: "sub"},
        name_by_ch={0: "FL", 1: "SUB"},
        sub_band_err_db=-3.0,
    )
    ratio_db = 20.0 * np.log10(np.linalg.norm(refined[1].fir) / np.linalg.norm(c_sub.fir))
    # Damping=0.7 * 3.0 dB = +2.1 dB lift on the sub
    assert 1.8 <= ratio_db <= 2.4
    assert any(c["name"] == "SUB" and c["max_db"] >= 1.8 for c in changes)


def test_inter_channel_align_never_trims_mains_to_sub_stopband():
    """Regression: a sub at -81 dB in 200-2000 Hz vs mains at -57 dB must NOT trim mains by -24 dB."""
    from corrector.export import inter_channel_align

    class _C:
        def __init__(self, lv):
            self.level_db = lv

    corrs = {0: _C(-57.7), 1: _C(-57.4), 4: _C(-81.1), 7: _C(-58.9)}
    gains_heuristic, _ = inter_channel_align(corrs, 48000)
    assert gains_heuristic[0] > -2.0 and gains_heuristic[1] > -2.0 and gains_heuristic[4] == 0.0

    # Even if a sub were only -10 dB below mains in the mids, explicit role='sub' must still exclude it
    corrs_close = {0: _C(-57.7), 1: _C(-57.4), 4: _C(-68.0)}
    gains_role, _ = inter_channel_align(corrs_close, 48000, roles={0: "main", 1: "main", 4: "sub"})
    assert gains_role[0] == 0.0 and abs(gains_role[1] - (-0.3)) < 0.05 and gains_role[4] == 0.0


def test_analyze_sweep_and_level_recordings():
    from corrector.sweep import make_sweep, staggered_excitation

    fs = 48000
    sweep = make_sweep(duration=1.0, fs=fs, f2=18000.0)
    sched = staggered_excitation(sweep, 3, [[0], [1], [2]])
    # Synthesize recording where ch 1 is 2x louder than ch 0: must still lock onto ch 0, not ch 1
    buf = sched.buffer
    mono = np.zeros(len(buf) + 400, dtype=np.float64)
    mono[100:100 + len(buf)] += 0.2 * buf[:, 0]
    mono[120:120 + len(buf)] += 0.5 * buf[:, 1]
    mono[100:100 + len(buf)] += 0.3 * buf[:, 2]

    irs, arrivals = pipeline.analyze_sweep_recording(mono, sweep, sched, fs, ir_seconds=0.5, return_arrivals=True)
    assert set(irs.keys()) == {0, 1, 2}
    assert arrivals is not None
    assert abs((arrivals[1] - arrivals[0]) - 20) <= 2
    assert abs(arrivals[2] - arrivals[0]) <= 2

    # Level recording: weak pass requests +6 dB retry
    rng = np.random.default_rng(11)
    burst_n = int(0.5 * fs)
    gap_n = int(0.4 * fs)
    slots = {0: (gap_n, gap_n + burst_n), 1: (gap_n * 2 + burst_n, gap_n * 2 + burst_n * 2)}
    total = gap_n * 3 + burst_n * 2
    weak = 1e-3 * rng.standard_normal(total)
    out = pipeline.analyze_level_recording(
        weak, fs, [0, 1], slots, seconds=0.5, gap=0.4, dbfs=-40.0,
        roles={0: "main", 1: "main"}, bands={}, names={0: "FL", 1: "FR"},
    )
    assert out["retry_dbfs"] == -34.0
