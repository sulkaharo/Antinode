"""The routing / crossover model, and the config it compiles to.

Every compiled config in here is checked against the real CamillaDSP binary when one is
installed. That matters more than usual: this module's whole job is emitting a config file
for another program, so "the dict looks right" is not evidence. The engine's own parser is.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import plat                                      # noqa: E402
from corrector.export import build_config                       # noqa: E402
from corrector.hardware import (                                # noqa: E402
    Crossover, HardwareConfig, PEQ, Send, Strip)

# This platform's backend, exactly as the app picks it. Hardcoding CoreAudio passed
# wherever no engine was installed (the --check step just skipped); with a real
# Windows engine present it fails, because that build only knows Wasapi.
BACKEND = plat.camilla_backend()


def _compile(cfg, corr_files=None):
    return build_config(
        fs=cfg.fs, out_channels=cfg.outputs, in_channels=cfg.inputs,
        corr_files=corr_files or {}, capture_device="cap", playback_device="out",
        backend=BACKEND, capture_format="F32", playback_format="F32",
        strips=cfg.strips)


def _engine_accepts(cfg_dict, tmpname) -> str | None:
    """Run the config past CamillaDSP itself. None if no engine is installed."""
    from corrector import plat
    binary = plat.find_camilla_binary()
    if not binary:
        return None
    import tempfile
    import yaml
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, tmpname)
        with open(p, "w") as fh:
            yaml.safe_dump(cfg_dict, fh, sort_keys=False)
        r = subprocess.run([binary, "--check", p], capture_output=True, text=True)
    return "" if r.returncode == 0 else (r.stdout + r.stderr)


# ---- the model --------------------------------------------------------------


def test_patchbay_maps_logical_channels_to_hardware_channels():
    """Each logical channel names the hardware channel it plays (device + index). Distinct devices
    become distinct engines (drift-safe per card), custom names are shown, and two logical channels
    on one hardware channel is a blocking error."""
    cfg = HardwareConfig(
        inputs=2, outputs=3, enabled=True,
        device_names={"Audio": "Mains DAC", "Audio_1": "Sub amp"},
        strips=[
            Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
            Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1),
            Strip(out=2, name="Sub", role="sub", sends=[Send(input=0), Send(input=1)],
                  device="hw:Audio_1", device_channel=0)])
    assert cfg.output_devices() == ["hw:Audio", "hw:Audio_1"], "each card is its own engine"
    assert [s.name for s in cfg.strips_for_device("hw:Audio")] == ["FL", "FR"]
    assert [s.name for s in cfg.strips_for_device("hw:Audio_1")] == ["Sub"]
    assert cfg.resolved_output(cfg.strips[2]) == ("hw:Audio_1", 0), "stored openable, used verbatim"
    assert cfg.device_label("hw:Audio") == "Mains DAC"
    assert cfg.device_label("Zed", "Fallback HW") == "Fallback HW"
    assert cfg.problems() == []
    # survives a round-trip
    c2 = HardwareConfig.from_dict(cfg.as_dict())
    assert c2.strips[2].device == "hw:Audio_1" and c2.device_names["Audio_1"] == "Sub amp"
    # two logical channels on one hardware channel -> blocking problem
    clash = HardwareConfig(inputs=2, outputs=2, enabled=True, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=0)])
    assert any("both play hw:Audio channel 1" in p for p in clash.problems())


def test_unset_device_falls_back_to_the_single_playback_device():
    """A config with no per-strip device assigned resolves every channel to the one
    playback_device at its own index -- a plain single-engine setup, no patchbay needed."""
    cfg = HardwareConfig(inputs=2, outputs=2, enabled=True, playback_device="hw:Audio",
                         strips=[Strip(out=0, name="FL", sends=[Send(input=0)]),
                                 Strip(out=1, name="FR", sends=[Send(input=1)])])
    assert cfg.output_devices() == ["hw:Audio"]
    assert cfg.resolved_output(cfg.strips[1]) == ("hw:Audio", 1)
    assert cfg.problems() == []


def test_defaults_are_valid():
    for cfg in (HardwareConfig.stereo(), HardwareConfig.stereo_with_sub()):
        assert cfg.problems() == [], cfg.problems()
        assert cfg.valid


def test_roundtrip_through_json():
    """It crosses a network and lands on disk, so it has to survive both."""
    cfg = HardwareConfig.stereo_with_sub(crossover=75.0)
    cfg.strips[2].peq = [PEQ("Peaking", 45.0, 3.0, -5.0)]
    cfg.strips[2].delay_ms = 4.5
    cfg.strips[0].invert = True
    back = HardwareConfig.from_dict(json.loads(json.dumps(cfg.as_dict())))
    assert back.as_dict() == cfg.as_dict()
    assert back.strips[2].peq[0].freq == 45.0
    assert back.strips[0].invert is True
    assert back.strips[1].highpass.freq == 75.0


def test_a_muted_strip_compiles_to_silence():
    """Reported: muting a channel in Routing did nothing, and an output with a stray send kept
    playing. `mute` was honoured in a comment only -- the compiler must give a muted strip NO
    sources (CamillaDSP's way of saying silence), regardless of any sends it still carries."""
    cfg = HardwareConfig(inputs=2, outputs=2, strips=[
        Strip(out=0, name="Left", role="main", sends=[Send(input=0)]),
        Strip(out=1, name="Right", role="main", sends=[Send(input=1)], mute=True)])
    byd = {m["dest"]: m["sources"] for m in _compile(cfg)["mixers"]["route"]["mapping"]}
    assert byd[0], "the unmuted channel must still have its source"
    assert byd[1] == [], "the muted channel must compile to no sources (silence)"


def test_unrouted_output_is_a_warning_not_a_blocking_problem():
    """An unrouted output is SILENCE -- a valid config. It must be a WARNING, not a problem,
    because the routing only auto-applies a problem-FREE config: as a hard error, a single
    unrouted sub blocked every other edit (even muting it) from reaching the engine. So it must
    NOT appear in problems() (which would block apply) and MUST appear in warnings()."""
    cfg = HardwareConfig.stereo()
    cfg.strips[1].sends = []
    assert not any("nothing is routed" in p for p in cfg.problems()), \
        "an unrouted output must not block the config from applying"
    assert cfg.valid, "a config whose only issue is a silent output is still valid"
    assert any("nothing is routed" in w for w in cfg.warnings()), "still surfaced as a hint"


def test_missing_strip_is_reported():
    cfg = HardwareConfig.stereo()
    cfg.outputs = 4
    probs = cfg.problems()
    assert any("no strip for output" in p for p in probs), probs


def test_send_from_a_nonexistent_input_is_reported():
    cfg = HardwareConfig.stereo()
    cfg.strips[0].sends = [Send(input=5)]
    assert any("only 2 exist" in p for p in cfg.problems())


def test_inverted_bandpass_is_reported():
    """High-pass above low-pass passes nothing. Silent in the config, obvious in the model."""
    cfg = HardwareConfig.stereo()
    cfg.strips[0].highpass = Crossover(freq=2000.0)
    cfg.strips[0].lowpass = Crossover(freq=200.0)
    assert any("inverted" in p for p in cfg.problems())


def test_a_tactile_output_may_not_follow_the_room_correction():
    """A transducer bolted to furniture has no room in its path, so a room-mode notch would
    correct a resonance that never existed there."""
    cfg = HardwareConfig.stereo()
    cfg.strips[0].role = "tactile"
    cfg.strips[0].source = "corrected"
    assert any("never measured" in p for p in cfg.problems())


def test_all_problems_are_reported_at_once():
    """A routing screen should show every fault, not one per reload."""
    cfg = HardwareConfig.stereo()
    cfg.strips[0].sends = []
    cfg.strips[1].role = "nonsense"
    cfg.strips[1].delay_ms = -1.0
    assert len(cfg.problems()) >= 3, cfg.problems()


def test_measurement_excludes_non_acoustic_outputs():
    """The one that would quietly ruin a measurement: a shaker running during a sweep puts
    structure-borne energy into the mic, and the correction would flatten a resonance that
    never travelled through the air."""
    cfg = HardwareConfig.stereo()
    cfg.outputs = 3
    cfg.strips.append(Strip(out=2, name="Shaker", role="tactile", source="manual",
                            sends=[Send(0)], lowpass=Crossover(freq=80.0), measure=False))
    assert cfg.problems() == [], cfg.problems()
    assert cfg.measured_outputs() == [0, 1]
    assert 2 not in cfg.corrected_outputs()


def test_a_config_that_measures_nothing_is_refused():
    cfg = HardwareConfig.stereo()
    for st in cfg.strips:
        st.measure = False
    assert any("no output takes part in measurement" in p for p in cfg.problems())


# ---- compilation ------------------------------------------------------------


def test_absent_strips_leave_the_existing_path_untouched():
    """The measured path must be byte-identical without a HardwareConfig.

    The whole reason the compiler is a separate branch: there is no version of this change
    that silently alters an existing profile's config.
    """
    kw = dict(fs=48000, out_channels=2, corr_files={}, capture_device="cap",
              playback_device="out", backend="CoreAudio", capture_format="F32",
              playback_format="F32")
    assert build_config(**kw) == build_config(**kw, strips=None)
    # And the new input-count argument defaults to the old hardcoded value.
    assert build_config(**kw) == build_config(**kw, in_channels=2)


def test_multichannel_input_reaches_the_config():
    """`n_capture` was hardcoded to 2, which is wrong for an 8-in interface."""
    cfg = HardwareConfig(inputs=8, outputs=8, strips=[
        Strip(out=i, sends=[Send(i)], source="manual") for i in range(8)])
    assert cfg.problems() == [], cfg.problems()
    c = _compile(cfg)
    assert c["devices"]["capture"]["channels"] == 8
    assert c["devices"]["playback"]["channels"] == 8
    assert c["mixers"]["route"]["channels"] == {"in": 8, "out": 8}


def test_device_selection_persists_through_the_config():
    """The output kept "reverting to loopback" because the selection was a UI index into the
    desktop's device list, meaningless on the Pi. It lives in the config now, so it survives a
    put/get roundtrip -- which is what makes it stick per-instance."""
    cfg = HardwareConfig.stereo()
    cfg.capture_device = "plughw:Loopback,1,0"
    cfg.playback_device = "USB HIFI Audio: Audio (hw:3,0)"
    back = HardwareConfig.from_dict(cfg.as_dict())
    assert back.capture_device == "plughw:Loopback,1,0"
    assert back.playback_device == "USB HIFI Audio: Audio (hw:3,0)"
    # And absent from an old config, they default to empty rather than erroring.
    old = HardwareConfig.from_dict({"inputs": 2, "outputs": 2, "strips": []})
    assert old.capture_device == "" and old.playback_device == ""


def test_lf_mode_folds_into_the_strips_front_pair():
    """LF mode-nulling rides the selected routing instead of forcing the measured path: the
    strips compiler folds it into the front pair. Given a stereo corrected config and an
    lf_modes drive, it emits the split/sum mixers and per-source drive, high-passing the mains
    and low-passing the mono-folded LF -- the measured path's topology, but downstream of the
    strips' own routing mixer, so the routing chosen in Routing is honoured."""
    cfg = HardwareConfig.stereo()
    lf = {"crossover_hz": 80.0, "delay_ms": 3.0, "invert": False,
          "fir_files": {0: "lfm0.wav", 1: "lfm1.wav"}}
    d = build_config(fs=48000, out_channels=2, in_channels=2,
                     corr_files={0: "c0.wav", 1: "c1.wav"},
                     capture_device="cap", playback_device="out", backend=BACKEND,
                     capture_format="F32", playback_format="F32",
                     strips=cfg.strips, lf_modes=lf)
    assert d["mixers"]["lf_split"]["channels"] == {"in": 2, "out": 4}
    assert d["mixers"]["lf_sum"]["channels"] == {"in": 4, "out": 2}
    assert {"lfm_hp", "lfm_lp", "lfm_delay", "lfm_0", "lfm_1"} <= set(d["filters"])
    # The routing mixer runs FIRST (selected routing honoured), then the split, then the sum.
    assert [s["name"] for s in d["pipeline"] if s["type"] == "Mixer"] == \
        ["route", "lf_split", "lf_sum"]
    fsteps = [(tuple(s["channels"]), s["names"]) for s in d["pipeline"]
              if s["type"] == "Filter"]
    main0 = next(nm for chs, nm in fsteps if chs == (0,) and "corr_0" in nm)
    assert "lfm_hp" in main0, "the main must be high-passed above the crossover"
    lf2 = next(nm for chs, nm in fsteps if chs == (2,))
    assert "lfm_0" in lf2 and "lfm_lp" in lf2, "LF source driven and low-passed"
    assert "lfm_1" in next(nm for chs, nm in fsteps if chs == (3,))


def test_lf_mode_yields_to_a_manual_front_crossover():
    """LF mode-nulling owns the front-pair crossover. If a front strip already carries one,
    folding LF in would filter the same band twice -- so the compiler ignores the LF drive and
    falls back to plain per-strip processing rather than double-filtering."""
    from corrector.hardware import Crossover
    cfg = HardwareConfig.stereo()
    cfg.strips[0].highpass = Crossover(freq=60.0)
    lf = {"crossover_hz": 80.0, "delay_ms": 0.0, "invert": False,
          "fir_files": {0: "lfm0.wav", 1: "lfm1.wav"}}
    d = build_config(fs=48000, out_channels=2, in_channels=2, corr_files={},
                     capture_device="cap", playback_device="out", backend=BACKEND,
                     capture_format="F32", playback_format="F32",
                     strips=cfg.strips, lf_modes=lf)
    assert "lf_split" not in d["mixers"], "LF fold must yield to a manual front crossover"


def test_strip_order_is_correction_then_eq_then_level_then_delay():
    """Order is a decision, not an accident.

    Delay comes after the crossover so the number the user typed is the delay they get,
    rather than that plus the crossover's own group delay. The limiter is last so nothing
    downstream can overshoot it.
    """
    cfg = HardwareConfig.stereo()
    st = cfg.strips[0]
    st.source = "manual"
    st.peq = [PEQ("Peaking", 100.0, 2.0, -3.0)]
    st.highpass = Crossover(freq=40.0)
    st.lowpass = Crossover(freq=8000.0)
    st.gain_db = -2.0
    st.delay_ms = 3.0
    c = _compile(cfg)
    names = next(s["names"] for s in c["pipeline"]
                 if s.get("type") == "Filter" and s["channels"] == [0])
    order = [n.split("_")[0] for n in names]
    assert order == ["peq", "hp", "lp", "lvl", "dly", "volume", "limiter"], names


def test_corrected_strip_ignores_manual_eq():
    """One or the other per channel, as asked. Layering them would make "what is this
    channel doing" unanswerable from any single field."""
    cfg = HardwareConfig.stereo()
    cfg.strips[0].peq = [PEQ("Peaking", 100.0, 2.0, -6.0)]     # must be ignored
    c = _compile(cfg, corr_files={0: "a.wav", 1: "b.wav"})
    names = next(s["names"] for s in c["pipeline"]
                 if s.get("type") == "Filter" and s["channels"] == [0])
    assert "corr_0" in names
    assert not [n for n in names if n.startswith("peq_")], names


def test_mute_and_invert_reach_the_gain_filter():
    cfg = HardwareConfig.stereo()
    cfg.strips[0].mute = True
    cfg.strips[1].invert = True
    c = _compile(cfg)
    assert c["filters"]["lvl_0"]["parameters"]["mute"] is True
    assert c["filters"]["lvl_1"]["parameters"]["inverted"] is True


def test_routing_matrix_compiles_to_the_mixer():
    cfg = HardwareConfig.stereo()
    cfg.outputs = 3
    cfg.strips.append(Strip(out=2, role="sub", source="manual",
                            sends=[Send(0, -6.0), Send(1, -6.0, invert=True)],
                            lowpass=Crossover(freq=80.0)))
    c = _compile(cfg)
    dest2 = next(m for m in c["mixers"]["route"]["mapping"] if m["dest"] == 2)
    assert len(dest2["sources"]) == 2
    assert dest2["sources"][0] == {"channel": 0, "gain": -6.0, "inverted": False}
    assert dest2["sources"][1]["inverted"] is True


def test_the_mixer_runs_before_the_correction():
    """So a manual strip taps the program signal PRE-correction — which for a tactile output
    is the acoustically correct tap, not merely a convenient one."""
    cfg = HardwareConfig.stereo()
    c = _compile(cfg, corr_files={0: "a.wav", 1: "b.wav"})
    kinds = [s.get("type") for s in c["pipeline"]]
    assert kinds[0] == "Mixer", kinds
    first_filter = next(i for i, s in enumerate(c["pipeline"]) if s.get("type") == "Filter")
    assert first_filter > 0


# ---- the engine's own verdict ----------------------------------------------


def test_the_engine_accepts_a_shaker_setup():
    """Corrected mains plus a manual low-passed tactile channel: the case that drove the
    per-channel manual/corrected split, since a global switch cannot express it."""
    cfg = HardwareConfig.stereo()
    cfg.outputs = 3
    cfg.strips.append(Strip(out=2, name="Sofa shaker", role="tactile", source="manual",
                            sends=[Send(0, -6.0), Send(1, -6.0)],
                            lowpass=Crossover(freq=80.0), gain_db=-3.0, delay_ms=8.0,
                            measure=False))
    assert cfg.problems() == []
    # Real FIR files, not placeholder names: the engine loads Conv filters during --check, so
    # a fake path fails with a missing-file error that would mask a genuine schema problem.
    import tempfile
    import numpy as np
    import soundfile as sf
    with tempfile.TemporaryDirectory() as td:
        paths = {}
        for ch in (0, 1):
            p = os.path.join(td, f"corr{ch}.wav")
            ir = np.zeros(512, dtype="float32")
            ir[8] = 1.0
            sf.write(p, ir, cfg.fs, subtype="FLOAT")
            paths[ch] = p
        verdict = _engine_accepts(_compile(cfg, paths), "shaker.yml")
    if verdict is None:
        return                                        # no engine installed here
    assert verdict == "", verdict


def test_the_engine_accepts_lf_mode_folded_into_strips():
    """The LF-mode fold is intricate -- a 2->4->2 mixer pair and per-channel drive chains.
    The structure test proves the shape; this proves CamillaDSP actually loads it, which is
    the only thing that catches a mixer channel-count or a filter-name mistake."""
    import tempfile
    import numpy as np
    import soundfile as sf
    cfg = HardwareConfig.stereo()
    with tempfile.TemporaryDirectory() as td:
        f = {}
        for n in ("c0", "c1", "lfm0", "lfm1"):
            p = os.path.join(td, n + ".wav")
            ir = np.zeros(512, dtype="float32")
            ir[8] = 1.0 if n[0] == "c" else 0.5
            sf.write(p, ir, cfg.fs, subtype="FLOAT")
            f[n] = p
        lf = {"crossover_hz": 80.0, "delay_ms": 3.0, "invert": True,
              "fir_files": {0: f["lfm0"], 1: f["lfm1"]}}
        d = build_config(fs=cfg.fs, out_channels=2, in_channels=2,
                         corr_files={0: f["c0"], 1: f["c1"]},
                         capture_device="cap", playback_device="out", backend=BACKEND,
                         capture_format="F32", playback_format="F32",
                         strips=cfg.strips, lf_modes=lf)
        verdict = _engine_accepts(d, "lfmode.yml")
    if verdict is None:
        return                                        # no engine installed here
    assert verdict == "", verdict


def test_the_engine_accepts_a_fully_manual_setup():
    """No microphone yet: PEQ and a crossover, nothing measured. No Conv files involved, so
    this one has to validate cleanly."""
    cfg = HardwareConfig.stereo_with_sub(crossover=90.0)
    for st in cfg.strips:
        st.source = "manual"
        st.peq = [PEQ("Peaking", 120.0, 2.0, -4.0), PEQ("Highshelf", 8000.0, 0.7, 1.5)]
    verdict = _engine_accepts(_compile(cfg), "manual.yml")
    if verdict is None:
        return
    assert verdict == "", verdict


def test_the_engine_accepts_an_eight_by_eight_active_system():
    """The hardware this is being built for: 8 in, 8 out, active three-way plus sub and a
    tactile channel."""
    cfg = HardwareConfig(inputs=8, outputs=8)
    plan = [("L woof", "main", None, 300.0), ("L mid", "main", 300.0, 3000.0),
            ("L tweet", "main", 3000.0, None), ("R woof", "main", None, 300.0),
            ("R mid", "main", 300.0, 3000.0), ("R tweet", "main", 3000.0, None),
            ("Sub", "sub", None, 60.0), ("Shaker", "tactile", None, 70.0)]
    for i, (nm, role, hp, lp) in enumerate(plan):
        cfg.strips.append(Strip(
            out=i, name=nm, role=role, source="manual", sends=[Send(0 if i < 3 else 1)],
            highpass=Crossover(freq=hp) if hp else None,
            lowpass=Crossover(freq=lp) if lp else None,
            measure=(role != "tactile")))
    assert cfg.problems() == [], cfg.problems()
    assert cfg.measured_outputs() == [0, 1, 2, 3, 4, 5, 6]
    verdict = _engine_accepts(_compile(cfg), "8x8.yml")
    if verdict is None:
        return
    assert verdict == "", verdict


# ---- crossover type and slope -----------------------------------------------


def test_crossover_orders_are_per_type_and_match_the_engine():
    """Verified against camilladsp --check separately: Butterworth takes odd orders, LR does
    not. The model must agree, or Apply fails on a config the UI called valid."""
    from corrector.hardware import Crossover
    # Butterworth allows 3; LR does not.
    assert Crossover(freq=500, order=3, type="Butterworth").problems(48000) == []
    assert Crossover(freq=500, order=3, type="LinkwitzRiley").problems(48000)
    for o in (2, 4, 6, 8):
        assert Crossover(freq=500, order=o, type="LinkwitzRiley").problems(48000) == []
        assert Crossover(freq=500, order=o, type="Butterworth").problems(48000) == []


def test_first_order_butterworth_is_available():
    """6 dB/octave. Butterworth order 1 -- accepted by the engine (LR is even-only, so LR1
    is not)."""
    from corrector.hardware import Crossover, XO_ORDERS
    assert 1 in XO_ORDERS["Butterworth"]
    assert 1 not in XO_ORDERS["LinkwitzRiley"]
    assert Crossover(freq=500, order=1, type="Butterworth").problems(48000) == []
    assert Crossover(freq=500, order=1, type="Butterworth").slope_db_oct() == 6


def test_crossover_magnitude_matches_the_alignment():
    """The plotted curve must be the real alignment: LR sits 6 dB down at the corner, a
    Butterworth of the same order 3 dB down. If these drift, the graph lies."""
    import numpy as np
    from corrector.hardware import Crossover
    fc = np.array([500.0])
    assert abs(Crossover(500, 4, "LinkwitzRiley").mag_db(fc, "lowpass")[0] + 6.0) < 0.1
    assert abs(Crossover(500, 4, "Butterworth").mag_db(fc, "lowpass")[0] + 3.0) < 0.1
    # A high-pass is the mirror image: full level well above fc, falling below it.
    hp = Crossover(500, 4, "Butterworth")
    assert hp.mag_db(np.array([5000.0]), "highpass")[0] > -0.5
    assert hp.mag_db(np.array([50.0]), "highpass")[0] < -30.0


def test_bessel_is_rejected_because_the_engine_has_none():
    from corrector.hardware import Crossover, XO_TYPES
    assert "Bessel" not in XO_TYPES
    assert Crossover(freq=500, order=4, type="Bessel").problems(48000)


def test_slope_is_six_db_per_order():
    from corrector.hardware import Crossover
    assert Crossover(order=4).slope_db_oct() == 24
    assert Crossover(order=8).slope_db_oct() == 48


def test_a_butterworth_odd_order_crossover_reaches_a_valid_config():
    """The reason per-type validation matters: LR4 was the only thing the old model allowed,
    so a legitimate 3rd-order Butterworth would have been refused."""
    cfg = HardwareConfig.stereo()
    cfg.strips[0].highpass = Crossover(freq=100.0, order=3, type="Butterworth")
    assert cfg.problems() == [], cfg.problems()
    c = _compile(cfg)
    hp = c["filters"]["hp_0"]["parameters"]
    assert hp["type"] == "ButterworthHighpass" and hp["order"] == 3


# ---- reaching playback ------------------------------------------------------


def _pb(cfg, **kw):
    from corrector.runtime import Playback
    return Playback(mode="corrected", fs=cfg.fs, n_channels=cfg.outputs,
                    capture="cap", output="out", firs={},
                    hw=cfg.as_dict(), in_channels=cfg.inputs, **kw)


def test_enabled_defaults_off():
    """Nothing changes for an existing setup until the user asks. Inferring "this routing
    looks non-default" has no honest definition, and guessing wrong means either ignoring
    what someone configured or overriding a correction that works."""
    assert HardwareConfig.stereo().enabled is False
    assert HardwareConfig().enabled is False


def test_playback_carries_the_routing_across_the_wire():
    from corrector.runtime import Playback
    cfg = HardwareConfig.stereo_with_sub(crossover=70.0)
    cfg.enabled = True
    back = Playback.from_dict(json.loads(json.dumps(_pb(cfg).as_dict())))
    assert back.in_channels == 2
    assert back.hw is not None
    # `enabled` is derived on load (a routing is used when it CAN play), so compare everything else.
    got, want = HardwareConfig.from_dict(back.hw).as_dict(), cfg.as_dict()
    got.pop("enabled"), want.pop("enabled")
    assert got == want


def test_a_started_config_compiles_from_the_strips():
    """The end the whole feature exists for: a manual setup with no correction at all."""
    cfg = HardwareConfig.stereo()
    cfg.enabled = True
    for st in cfg.strips:
        st.source = "manual"
        st.peq = [PEQ("Peaking", 120.0, 2.0, -4.0)]
        st.highpass = Crossover(freq=35.0)
    c = _compile(cfg)
    names = next(s["names"] for s in c["pipeline"]
                 if s.get("type") == "Filter" and s["channels"] == [1])
    assert names[:3] == ["peq_1_0", "hp_1", "volume"], names
    assert "corr_1" not in c["filters"], "a manual strip must not get a correction filter"


def test_routing_suppresses_bass_management_but_carries_lf_mode_through():
    """Strips own crossovers and levels, so the measured path's BASS management must be
    suppressed when routing is enabled -- an 80 Hz corner on an already 80 Hz-corner'd channel
    is a 4th-order slope where the user asked for 2nd. LF mode-nulling is the opposite: it is
    NOT suppressed, because the strips compiler folds it into the front pair, so the selected
    routing and the mode control coexist (that is the whole point of the port)."""
    import ast
    import inspect
    import textwrap
    from corrector.runtime import LocalRuntime
    src = textwrap.dedent(inspect.getsource(LocalRuntime.start))
    body = ast.unparse(ast.parse(src))
    assert "pb.bass = None" in body, body        # bass management IS dropped
    assert "lf, pb.bass = None, None" not in body, "LF must no longer be nulled with bass"
    assert "lf_modes=lf" in body, "LF drive must still be threaded to the engine"
    assert "cfg.enabled" in body, "the suppression must be conditional on the opt-in"


def test_disabled_routing_leaves_the_legacy_path_alone():
    """With the toggle off, a config travelling with the request must change nothing."""
    from corrector.export import build_config
    cfg = HardwareConfig.stereo_with_sub()
    cfg.enabled = False
    kw = dict(fs=48000, out_channels=2, corr_files={}, capture_device="cap",
              playback_device="out", backend="CoreAudio", capture_format="F32",
              playback_format="F32")
    # LocalRuntime.start passes strips=None when the config is not enabled, which is the
    # same call the app made before any of this existed.
    assert build_config(**kw, strips=None) == build_config(**kw)


def test_the_gui_can_start_without_a_correction_when_routing_is_on():
    """The no-microphone case must be reachable. The playback worker refuses to start
    'corrected' with no filters, which is right in general and would make the entire manual
    path unreachable if it had no exception."""
    import ast
    from _gui_ast import find_fn          # _camilla_worker lives in gui_workers now
    fn = find_fn("_camilla_worker")
    body = ast.dump(fn)
    assert "corrected_outputs" in body, (
        "nothing checks whether any output actually follows the correction")
    code = ast.unparse(fn)
    assert "hw" in code and "enabled" in code


def test_routing_applies_in_passthrough_too():
    """A crossover and a delay are properties of the system, not of the correction. Bypassing
    them in passthrough would send full-range signal to a tweeter."""
    import inspect
    from corrector.camilla import Camilla
    src = inspect.getsource(Camilla._config)
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "strips=strips" in code
    # The measured-path extras are gated on mode; the routing deliberately is not.
    assert 'strips=strips if mode' not in code, "routing must not be dropped in passthrough"


# ---- persistence and the runtime boundary -----------------------------------


def test_saved_config_survives_a_round_trip_to_disk():
    import tempfile
    from corrector import hardware
    with tempfile.TemporaryDirectory() as home:
        old = os.environ.get("CORRECTOR_HOME")
        os.environ["CORRECTOR_HOME"] = home
        try:
            assert hardware.load().as_dict() == HardwareConfig.stereo().as_dict()
            cfg = HardwareConfig.stereo_with_sub(crossover=65.0)
            assert hardware.save(cfg) == ""
            assert hardware.load().as_dict() == cfg.as_dict()
        finally:
            if old is None:
                del os.environ["CORRECTOR_HOME"]
            else:
                os.environ["CORRECTOR_HOME"] = old


def test_the_runtime_refuses_an_invalid_config():
    """Validated at the boundary, not in the UI: a bad routing table arriving over HTTP from
    an older client must not be storable, or it is discovered at the next Play."""
    from corrector.runtime import LocalRuntime
    bad = HardwareConfig.stereo()
    bad.strips[0].sends = [Send(input=9)]        # only 2 inputs exist -> a real, blocking error
    err = LocalRuntime().put_config(bad)
    assert err and "input" in err


def test_only_cards_marked_for_output_are_offered():
    """The picker must not list the loopback the program arrives ON -- offering it as an output is
    an invitation to a feedback loop -- so virtual cards default to off while real sound cards
    default to on. An explicit tick overrides the default either way, and persists."""
    from corrector.hardware import default_use_output
    assert default_use_output("Audio", "Feixiang USB HIFI Audio") is True
    assert default_use_output("Loopback", "Loopback 1") is False
    assert default_use_output("Dummy", "Dummy") is False
    # HDMI is real hardware (a TV or AVR is a legitimate output), so it stays available.
    assert default_use_output("vc4hdmi0", "vc4-hdmi-0") is True

    cfg = HardwareConfig(inputs=2, outputs=2, enabled=True)
    assert cfg.use_output("Loopback", "Loopback 1") is False, "default applies when unset"
    cfg.device_use["Loopback"] = True
    assert cfg.use_output("Loopback", "Loopback 1") is True, "an explicit tick wins"
    cfg.device_use["Audio"] = False
    assert cfg.use_output("Audio", "Feixiang") is False, "an explicit untick wins too"
    # and it survives the round-trip to disk / over the wire
    back = HardwareConfig.from_dict(json.loads(json.dumps(cfg.as_dict())))
    assert back.device_use == {"Loopback": True, "Audio": False}


def test_the_playback_device_is_derived_from_the_channels_never_chosen():
    """Two controls for one fact will disagree, and this pair did: the Pi carried a stale
    playback_device naming a merged device that no longer existed ('antinode_out'), so playback
    failed with "Unknown PCM" while the channel assignments were perfectly fine. Once every logical
    channel names the hardware channel it plays, "which device" is not a separate question -- it is
    the first card the strips point at."""
    cfg = HardwareConfig(
        inputs=2, outputs=3, enabled=True, playback_device="antinode_out",   # stale, device is gone
        strips=[Strip(out=0, name="FL", sends=[Send(input=0)],
                      device="hw:Audio", device_channel=0),
                Strip(out=1, name="FR", sends=[Send(input=1)],
                      device="hw:Audio", device_channel=1),
                Strip(out=2, name="Sub", sends=[Send(input=0)],
                      device="hw:Audio_1", device_channel=1)])
    cfg.normalise()
    assert cfg.playback_device == "hw:Audio", "the stale value must not survive"
    assert cfg.output_devices() == ["hw:Audio", "hw:Audio_1"]
    # Reassigning channels moves it; there is no second control left to forget.
    for st, ch in zip(cfg.strips[:2], (0, 1)):
        st.device, st.device_channel = "hw:Audio_1", ch
    cfg.normalise()
    assert cfg.playback_device == "hw:Audio_1"
    # A config with no per-channel assignment keeps whatever it had, so older setups still play.
    old = HardwareConfig(inputs=2, outputs=2, enabled=True, playback_device="hw:Audio",
                         strips=[Strip(out=0, sends=[Send(input=0)]),
                                 Strip(out=1, sends=[Send(input=1)])])
    old.normalise()
    assert old.playback_device == "hw:Audio" and old.output_devices() == ["hw:Audio"]


def test_nothing_plays_through_an_unconfigured_routing():
    """There is no longer any other way to say where sound should go, so "use this routing" stopped
    being a choice: switching it off could only mean "play through something you cannot see or
    choose", which is worse than not playing. A routing is used as soon as it CAN play -- when at
    least one output is assigned to a hardware channel -- and until then the appliance stays silent
    and says what is missing."""
    unassigned = HardwareConfig(inputs=2, outputs=2,
                                strips=[Strip(out=0, sends=[Send(input=0)])]).normalise()
    assert unassigned.configured is False and unassigned.enabled is False
    assert "no output channel has been assigned" in unassigned.why_not_configured()

    ready = HardwareConfig(inputs=2, outputs=1,
                           strips=[Strip(out=0, sends=[Send(input=0)],
                                         device="hw:Audio", device_channel=0)]).normalise()
    assert ready.configured is True and ready.enabled is True
    assert ready.why_not_configured() == ""

    empty = HardwareConfig().normalise()
    assert "pick a speaker setup" in empty.why_not_configured()


def test_the_use_for_output_tick_survives_either_id_form():
    """Callers hold "hw:Audio" (what the engine opens) or "Audio" (the /proc id). A lookup that knew
    only one silently lost the user's choice -- the same mismatch that made a renamed card show its
    factory name again in the picker."""
    cfg = HardwareConfig()
    cfg.device_use["Audio"] = False
    assert cfg.use_output("hw:Audio", "Feixiang") is False, "set as 'Audio', read as 'hw:Audio'"
    cfg.device_use = {"hw:Audio_1": True}
    assert cfg.use_output("Audio_1", "C-Media") is True, "and the other way round"


# ---------------------------------------------------------------------------------------------
# The LFE replay gain. AC-3 stores the LFE channel 10 dB below its intended reproduction level and
# expects the replay chain to add +10 dB; nothing in this appliance was adding it.
#
# The default used to be 0 dB, for a stated and good reason -- an external decoder feeding a line
# input has usually already applied it, and doubling it is worse than missing it. That reasoning
# does not reach this appliance any more, because it decodes AC-3 itself in `spdif-ac3`, and ffmpeg
# applies no LFE gain at all: six channels at identical amplitude through an AC-3 encode/decode
# round trip came back with LFE at +0.00 dB relative to FL, and the decoder exposes no option that
# would change that. See docs/changes/2026-09-13-lfe-replay-gain.md.

def _five_one():
    """A 5.1 config with a sub, built the way `test_sync` builds it."""
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 8
    cfg.input_roles = {"0": "FL", "1": "FR", "4": "C", "5": "LFE", "6": "RL", "7": "RR"}
    return cfg


def test_the_discrete_lfe_gets_the_standards_replay_gain():
    """A discrete LFE input reaches the sub at +10 dB. The whole point of the change."""
    from corrector.hardware import lfe_trim_db

    assert lfe_trim_db() == 10.0
    cfg = _five_one()
    cfg.bass_manage_sub(crossover=80.0)
    sub = next(st for st in cfg.strips if st.role == "sub")
    got = {x.input: x.gain_db for x in sub.sends}
    assert got[5] == 10.0, f"LFE reaches the sub at {got[5]:+.1f} dB, not +10"


def test_an_explicit_lfe_trim_still_wins():
    """An owner whose decoder already applied the gain must be able to set it back to 0.

    This is the FAIL-SILENT escape: doubling the gain is a real risk on a line input from an
    external decoder, and the default moving must not take the override away with it.
    """
    cfg = _five_one()
    cfg.bass_manage_sub(lfe_gain_db=0.0, crossover=80.0)
    sub = next(st for st in cfg.strips if st.role == "sub")
    assert {x.input: x.gain_db for x in sub.sends}[5] == 0.0


def test_the_mains_bass_sum_is_untouched_by_the_lfe_trim():
    """Only the LFE send moves. The mains sum at `bass_sum_gain_db` as they always did."""
    cfg = _five_one()
    cfg.bass_manage_sub(crossover=80.0)
    sub = next(st for st in cfg.strips if st.role == "sub")
    got = {x.input: x.gain_db for x in sub.sends}
    assert all(got[i] == -14.0 for i in (0, 1, 4, 6, 7)), got


def test_both_paths_that_build_a_sub_agree_about_the_lfe_trim():
    """The registry and bass-managing a config must produce the same LFE gain.

    This is the assertion that `bass_sum_gain_db` earned the hard way: that rule existed in these
    same two places, the copies drifted, and a routing built from the registry disagreed with one
    built by bass-managing a config. The LFE trim was the same rule with the same two homes and no
    such guard, so moving its default would have moved exactly one of them.
    """
    from corrector import layouts
    from corrector.hardware import lfe_trim_db

    cfg = layouts.to_hardware("5.1", 48000)
    sub = next(st for st in cfg.strips if st.role == "sub")
    lfe = [s for s in sub.sends if s.input == sub.out]
    assert lfe, f"the registry's 5.1 sub has no discrete LFE send: {sub.sends}"
    assert lfe[0].gain_db == lfe_trim_db(), (
        f"the registry gives the LFE {lfe[0].gain_db:+.1f} dB and `lfe_trim_db` says "
        f"{lfe_trim_db():+.1f} -- the two paths have drifted")




# ---------------------------------------------------------------------------------------------
# The bass sum has ONE owner, and the guard is written against the owner rather than against a
# number. `bass_sum_gain_db` was created to end a duplication -- `layouts.to_hardware` carried a
# flat -6.0 dB whatever the main count, right for the stereo case it was written against and +6 dB
# out on a 4.1 -- and it then acquired a third copy in `for_active_inputs` that agreed with it, so
# nothing failed. A silent copy that happens to agree is the dangerous kind: it survives until
# somebody changes the rule in the one place they can find.
#
# The appliance's own stored routing is what made this concrete. It held -7.0 dB for five mains --
# `-10*log10(5)`, the power-preserving rule this project used before f50c430 -- while the running
# engine had recomputed -14.0. See docs/changes/2026-09-13-stored-bass-sum-migration.md.

def test_for_active_inputs_uses_the_one_bass_sum_rule():
    """Re-deriving the sum for a narrower programme must go through `bass_sum_gain_db`."""
    from corrector.hardware import bass_sum_gain_db

    cfg = _five_one()
    cfg.bass_manage_sub(crossover=80.0)
    # A 5.1 programme narrowing to 3.0: FL, FR and C survive; the rears drop out.
    narrowed = cfg.for_active_inputs({0, 1, 2, 5})
    sub = next(st for st in narrowed.strips if st.role == "sub")
    lfe = narrowed.input_channel_for("LFE")
    mains = [s for s in sub.sends if s.input != lfe]
    assert mains, "the narrowed sub kept no main sends"
    want = bass_sum_gain_db(len(mains))
    assert all(s.gain_db == want for s in mains), (
        f"{[s.gain_db for s in mains]} against the rule's {want} for {len(mains)} mains")


def test_for_active_inputs_does_not_recompute_the_bass_sum_itself():
    """It must CALL `bass_sum_gain_db`, not spell the formula out again.

    Structural on purpose, and the behavioural test above is why it has to be. That one compares
    `for_active_inputs`'s output against the owner -- and it passed for as long as the inline copy
    existed, because the copy computed the same number. A duplicate that currently agrees is
    invisible to every value-based assertion; it only shows up the day somebody changes the rule in
    the one place they can find. That is the history `bass_sum_gain_db` already has: a flat -6.0 dB
    in `layouts.to_hardware`, correct for the stereo case it was written against and +6 dB out on a
    4.1, which no numeric test caught either.

    Scoped to this one function rather than the codebase: `20*log10(x)` is the ordinary dB
    conversion and appears legitimately in about a hundred places.
    """
    import ast
    import os

    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "src", "corrector", "hardware.py")
    with open(src, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "for_active_inputs"), None)
    assert fn is not None, "for_active_inputs is gone -- this guard needs rewriting, not deleting"

    calls = {n.func.id for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    logs = [n.lineno for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "log10"]
    assert not logs, f"for_active_inputs computes the bass sum itself at line(s) {logs}"
    assert "bass_sum_gain_db" in calls, (
        "for_active_inputs re-derives the sub's main gains, so it must ask the owner for the rule")
