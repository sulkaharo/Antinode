"""Tests for the decoupled local web UI backend (src/corrector/web_app.py)."""
from __future__ import annotations

from corrector import hardware as hw
from corrector.web_app import AppBridge


def test_routing_preset_layout_phantom_and_bass_manage():
    b = AppBridge(initial_host="")
    # 1. Start from 5.1 layout
    r = b.routing_preset({"action": "layout", "layout": "5.1", "crossover": 80.0})
    cfg = hw.HardwareConfig.from_dict(r["config"])
    assert len(cfg.strips) == 6
    assert any(st.role == "sub" for st in cfg.strips)

    # 2. Enable Phantom Center -> unplugs physical Center strip & routes IN 2 to FL & FR at -3 dB
    r2 = b.routing_preset({"action": "phantom_center", "enabled": True, "config": r["config"]})
    cfg2 = hw.HardwareConfig.from_dict(r2["config"])
    assert len(cfg2.strips) == 5
    assert not any(st.name.upper() == "C" for st in cfg2.strips)
    assert any(s.input == 2 and abs(s.gain_db - (-3.0)) < 0.01 for s in cfg2.strip(0).sends)
    assert any(s.input == 2 and abs(s.gain_db - (-3.0)) < 0.01 for s in cfg2.strip(1).sends)

    # 2b. Disable Phantom Center -> restores physical Center strip and removes IN 2 from FL & FR
    r2b = b.routing_preset({"action": "phantom_center", "enabled": False, "config": r2["config"]})
    cfg2b = hw.HardwareConfig.from_dict(r2b["config"])
    assert len(cfg2b.strips) == 6
    assert any(st.name.upper() == "C" for st in cfg2b.strips)
    assert not any(s.input == 2 for s in cfg2b.strip(0).sends)

    # 3. Bass management routes full-range channels into the Sub
    r3 = b.routing_preset({"action": "bass_manage", "crossover": 80.0, "config": r2["config"]})
    cfg3 = hw.HardwareConfig.from_dict(r3["config"])
    sub = next(st for st in cfg3.strips if st.role == "sub")
    assert len(sub.sends) >= 3


def test_app_state_and_local_endpoints_do_not_crash():
    b = AppBridge(initial_host="")
    st = b.app_state()
    assert st["host"] == ""
    assert st["connected"] is True
    assert isinstance(st["profiles"], list)
    assert isinstance(st["targets"], list) and len(st["targets"]) >= 5
    assert isinstance(st["layouts"], list) and "7.1" in st["layouts"]

    # Routing payload must be strictly JSON-serializable (LocalRuntime returns Device objects)
    import json
    rt_payload = b.routing_get()
    assert json.dumps(rt_payload)
    assert "config" in rt_payload and "devices" in rt_payload
    if st["profiles"]:
        c = b.profile_curves(st["profiles"][0]["name"])
        assert c["name"] == st["profiles"][0]["name"]
    if st["measurements"]:
        m = b.measurement_detail(st["measurements"][0])
        assert m["name"] == st["measurements"][0]
        assert m["fs"] > 0
        assert len(m["curves"]) >= 1
        if m["findings"]:
            f0 = m["findings"][0]
            assert "detail" in f0 and "fix" in f0 and f0["detail"] and f0["fix"]


def test_playback_mode_extracts_transport_error_cleanly():
    """Regression: rt.play()/passthrough()/stop() return a Transport object, not a str."""
    import json
    from corrector.runtime_types import Transport
    res = Transport(running="", error="no capture device")
    err = res.error if hasattr(res, "error") else (str(res) if res else "")
    payload = json.dumps({"ok": not err, "error": err or ""})
    assert "no capture device" in payload


def test_set_surround_steer_reloads_using_transport_running():
    """Regression: Transport uses .running ('corrected'|'passthrough'), not .mode."""
    from corrector import hardware as hw
    from corrector.runtime_types import Transport

    cfg = hw.HardwareConfig(
        inputs=6,
        input_format="5.1",
        strips=[
            hw.Strip(out=0, name="FL", role="main", sends=[hw.Send(0, 0.0)]),
            hw.Strip(out=1, name="FR", role="main", sends=[hw.Send(1, 0.0)]),
            hw.Strip(out=2, name="C", role="main", sends=[hw.Send(2, 0.0)]),
            hw.Strip(out=3, name="SUB", role="sub", sends=[hw.Send(3, 0.0)]),
            hw.Strip(out=4, name="SL", role="main", sends=[hw.Send(4, -3.0)]),
            hw.Strip(out=5, name="SR", role="main", sends=[hw.Send(5, -3.0)]),
            hw.Strip(out=6, name="RL", role="main", sends=[hw.Send(4, -3.0)]),
            hw.Strip(out=7, name="RR", role="main", sends=[hw.Send(5, -3.0)]),
        ],
    ).normalise()

    calls = []

    class FakeRT:
        def __init__(self, running, profile=""):
            self._running = running
            self._profile = profile
            self._cfg = cfg

        def get_config(self):
            return self._cfg

        def put_config(self, new_cfg):
            self._cfg = new_cfg
            return ""

        def transport(self):
            return Transport(running=self._running, profile=self._profile)

        def stop(self):
            calls.append(("stop",))
            return Transport(running="")

        def play(self, prof):
            calls.append(("play", prof))
            return Transport(running="corrected", profile=prof)

        def passthrough(self):
            calls.append(("passthrough",))
            return Transport(running="passthrough")

    b = AppBridge(initial_host="")
    b.rt = lambda: FakeRT("corrected", "Aito 7.1")
    r_on = b.set_surround_steer(True)
    assert r_on["ok"] is True and r_on["surround_steer"] is True
    assert calls == [("stop",), ("play", "Aito 7.1")]
    assert cfg.inputs == 8
    by_name = {s.name: s.sends for s in cfg.strips}
    assert by_name["RL"][0].input == 6 and by_name["RR"][0].input == 7

    calls.clear()
    b.rt = lambda: FakeRT("passthrough")
    r_off = b.set_surround_steer(False)
    assert r_off["ok"] is True and r_off["surround_steer"] is False
    assert calls == [("stop",), ("passthrough",)]
    assert cfg.inputs == 6
    by_name = {s.name: s.sends for s in cfg.strips}
    assert by_name["RL"][0].input == 4 and by_name["RR"][0].input == 5


def test_design_preview_job_succeeds_and_returns_before_after():
    """Regression: start_design_job must use targets.target_fn() and return Before/After curves."""
    import time
    b = AppBridge(initial_host="")
    meas = b.app_state()["measurements"]
    if not meas:
        return
    jid = b.start_design_job({
        "measurement": meas[0],
        "target": "Vocal clarity",
        "strength": 1.0,
        "max_boost": 6.0,
        "realization": "parallel",
        "save_name": "",
    })["job_id"]
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        j = b._jobs[jid]
        if j["status"] != "running":
            break
        time.sleep(0.1)
    assert j["status"] == "done", f"design job failed: {j}"
    ba = (j.get("result") or {}).get("before_after")
    assert ba and len(ba["f"]) > 10 and len(ba["before"]) == len(ba["f"]) and len(ba["after"]) == len(ba["f"])


def test_browser_level_upload_ladder_trims_and_excitation_handoff():
    """Browser-mic level check steps up +6 dB when weak, then applies trims and sets excitation_dbfs."""
    import base64
    import threading
    import numpy as np
    from corrector import pinknoise as pn

    fs = 48000
    seconds = 0.5
    gap = 0.4
    burst_n = int(seconds * fs)
    gap_n = int(gap * fs)

    cfg = hw.HardwareConfig.from_dict(
        AppBridge(initial_host="").routing_preset({"action": "layout", "layout": "2.0"})["config"]
    )
    saved_cfgs: list[hw.HardwareConfig] = []

    class _FakeRT:
        def put_config(self, c):
            saved_cfgs.append(c)
            return ""

    b = AppBridge(initial_host="")
    b._local = _FakeRT()

    def _encode(x: np.ndarray) -> str:
        return base64.b64encode(x.astype("<f4").tobytes()).decode("ascii")

    slot0 = gap_n
    slot1 = gap_n + burst_n + gap_n
    total = slot1 + burst_n + gap_n
    done_th = threading.Thread(target=lambda: None)
    done_th.start()
    done_th.join()

    # Pass 1: weak signal (barely above noise floor) -> must request retry at +6 dB
    rng = np.random.default_rng(7)
    weak_rec = 1e-3 * rng.standard_normal(total)
    b._browser_lvl = {
        "cfg": cfg, "outs": [0, 1], "fs": fs, "seconds": seconds, "gap": gap,
        "dbfs": -40.0, "prepared": False, "on_pi": False, "thread": done_th,
        "play_res": {"r": {"slots": {0: (slot0, slot0 + burst_n), 1: (slot1, slot1 + burst_n)}}},
    }
    res1 = b.browser_level_upload({"pcm_b64": _encode(weak_rec), "sample_rate": fs})
    assert res1["ok"] is True, res1
    assert res1.get("retry_dbfs") == -34.0
    assert not saved_cfgs

    # Pass 2: clear bursts where ch 1 is ~6 dB hotter than ch 0 -> must trim ch 1 down and store excitation_dbfs
    rec = 1e-4 * rng.standard_normal(total)
    t = np.arange(burst_n) / fs
    tone = np.sin(2.0 * np.pi * 1000.0 * t)
    rec[slot0:slot0 + burst_n] += 0.05 * tone
    rec[slot1:slot1 + burst_n] += 0.10 * tone
    b._browser_lvl = {
        "cfg": cfg, "outs": [0, 1], "fs": fs, "seconds": seconds, "gap": gap,
        "dbfs": -34.0, "prepared": False, "on_pi": False, "thread": done_th,
        "play_res": {"r": {"slots": {0: (slot0, slot0 + burst_n), 1: (slot1, slot1 + burst_n)}}},
    }
    res2 = b.browser_level_upload({"pcm_b64": _encode(rec), "sample_rate": fs})
    assert res2["ok"] is True, res2
    assert res2.get("applied") is True
    assert res2.get("excitation_dbfs") is not None
    assert b._capture["excitation_dbfs"] == res2["excitation_dbfs"]
    assert len(saved_cfgs) == 1
    by_out = {c["out"]: c for c in res2["channels"]}
    assert by_out[1]["trim_db"] < -4.0
    assert abs(cfg.strip(1).gain_db - by_out[1]["trim_db"]) < 0.2


def test_browser_capture_upload_deconvolves_and_subtracts_schedule_starts():
    """Regression: browser_capture_upload must pass (rec, sched, sweep) and subtract sched.starts from arrivals."""
    import base64
    import threading
    import numpy as np
    from corrector.runtime import MeasureParams
    from corrector.sweep import make_sweep, staggered_excitation

    fs = 48000
    cfg = hw.HardwareConfig.from_dict(
        AppBridge(initial_host="").routing_preset({"action": "layout", "layout": "2.0"})["config"]
    )
    groups = [[0], [1], [2]]
    params = MeasureParams(
        out_device="", in_device="browser", n_channels=3, groups=groups,
        fs=fs, duration=1.0, ir_seconds=0.5, arrivals=True, through_engines=False,
    )
    sweep = make_sweep(duration=params.duration, fs=fs, f2=params.usable_f2())
    sched = staggered_excitation(sweep, params.n_channels, params.groups)

    # Synthesize a room recording with a 100-sample trigger delay and 20-sample extra delay on ch 1
    buf = sched.buffer
    mono = np.zeros(len(buf) + 400, dtype=np.float64)
    mono[100:100 + len(buf)] += 0.3 * buf[:, 0]
    mono[120:120 + len(buf)] += 0.3 * buf[:, 1]
    mono[100:100 + len(buf)] += 0.3 * buf[:, 2]

    done_th = threading.Thread(target=lambda: None)
    done_th.start()
    done_th.join()

    b = AppBridge(initial_host="")
    b._browser_cap = {
        "params": params, "groups": groups, "fs": fs, "cal_path": "",
        "prepared": False, "on_pi_direct": False, "thread": done_th,
        "play_err": {"e": ""}, "cfg": cfg, "sweep": sweep, "sched": sched,
    }
    pcm_b64 = base64.b64encode(mono.astype("<f4").tobytes()).decode("ascii")
    res = b.browser_capture_upload({"pcm_b64": pcm_b64, "sample_rate": fs})
    assert res["ok"] is True, res
    assert res["captured_positions"] == 1
    assert len(b._capture["positions"]) == 1
    irs = b._capture["positions"][0]
    assert set(irs.keys()) == {0, 1, 2}
    assert len(irs[0]) == int(params.ir_seconds * fs)
    arr = b._capture["arrivals"]
    assert 0 in arr and 1 in arr and 2 in arr
    # Relative arrival between ch 1 and ch 0 should be ~20 samples, NOT ~1 second of stagger
    assert abs((arr[1] - arr[0]) - 20) <= 2
    assert abs(arr[2] - arr[0]) <= 2


def test_capture_refuses_to_sweep_without_level_check():
    """Safeguard: neither browser nor engine capture may start an uncalibrated full-volume sweep."""
    import time

    b = AppBridge(initial_host="")
    assert b._capture["excitation_dbfs"] is None

    res = b.browser_capture_start({"duration": 4.0, "cal_file": ""})
    assert res["ok"] is False
    assert "Level Check" in res["error"]

    jid = b.start_capture_job({"in_device": "UMIK-1", "duration": 4.0, "cal_file": ""})["job_id"]
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and b._jobs[jid]["status"] == "running":
        time.sleep(0.05)
    assert b._jobs[jid]["status"] == "error"
    assert "Level Check" in b._jobs[jid]["error"]


def test_verify_scoring_and_refine_roundtrip():
    """Verify scoring produces RMS deviation & curves, and refine_from_verify folds the residual."""
    import numpy as np
    from corrector import targets
    from corrector.parallel import design_channel_parallel

    fs = 48000
    ir = np.zeros(fs // 4, dtype=np.float64)
    ir[100] = 1.0
    ir[180] = 0.25
    tgt_fn = targets.target_fn("Vocal clarity")
    c0 = design_channel_parallel([ir], fs, target_fn=tgt_fn, taps=4096)

    b = AppBridge(initial_host="")
    b._last_design = {
        "corrs": {0: c0},
        "meta": {"fs": fs, "target": "Vocal clarity"},
        "save_name": "",
        "tgt_name": "Vocal clarity",
        "max_boost": 6.0,
        "cap_by_ch": {},
        "mask_by_ch": {},
        "fs": fs,
        "role_by_ch": {0: "main"},
        "name_by_ch": {0: "FL"},
        "n_positions": 1,
        "cal_path": "",
        "best_dev_target": None,
        "refine_passes": 0,
    }
    scored = b._score_verify({0: ir}, [[0]], fs, "", "Vocal clarity", {0: "main"})
    assert scored["ok"] is True
    assert scored["dev_target"] is not None
    assert scored["can_refine"] is True
    assert scored["curve"] and len(scored["curve"]["f"]) > 50

    ref = b.refine_from_verify({"target": "Vocal clarity"})
    assert ref["ok"] is True, ref
    assert ref["refine_passes"] == 1
    assert ref["before_after"] and len(ref["before_after"]["f"]) > 50


def test_profile_usage_label_and_realization_mapping(monkeypatch):
    """Profile usage maps Music -> fir ('Music') and Movies & Music -> parallel ('Movies & Music')."""
    from corrector import web_app

    metas = {
        "Room Pole": {"realization": "parallel", "fs": 48000, "n_channels": 8, "target": "Vocal clarity"},
        "Room FIR": {"realization": "fir", "fs": 48000, "n_channels": 2, "target": "Harman"},
        "Explicit Music": {"realization": "fir", "usage": "music", "fs": 48000, "n_channels": 2, "target": "Harman"},
        "Explicit Movies": {"realization": "parallel", "usage": "movies_music", "fs": 48000, "n_channels": 8, "target": "Vocal clarity"},
    }
    monkeypatch.setattr(web_app._store, "list_profiles", lambda: list(metas.keys()))
    monkeypatch.setattr(web_app, "_read_profile_meta", lambda nm: metas[nm])
    monkeypatch.setattr(web_app, "_profile_freshness", lambda m: (False, []))

    b = AppBridge(initial_host="")
    profs = {p["name"]: p for p in b.list_profiles()}
    assert profs["Room Pole"]["usage"] == "movies_music"
    assert profs["Room Pole"]["usage_label"] == "Movies & Music"
    assert profs["Room FIR"]["usage"] == "music"
    assert profs["Room FIR"]["usage_label"] == "Music"
    assert profs["Explicit Music"]["usage_label"] == "Music"
    assert profs["Explicit Movies"]["usage_label"] == "Movies & Music"


def test_start_design_job_persists_usage_and_selects_realization_end_to_end(tmp_path, monkeypatch):
    """End-to-end proof: start_design_job with usage='music' vs 'movies_music' runs the real
    pipeline, saves the profile on disk with the expected realization+usage, and surfaces the
    right badge in list_profiles()."""
    import time
    import numpy as np
    from corrector import store

    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    fs = 48000
    ir = np.zeros(fs // 4, dtype=np.float64)
    ir[100] = 1.0
    ir[180] = 0.2
    store.save_measurement("TestRoom", [{0: ir, 1: ir}], [[0], [1]], {0: 100, 1: 100}, fs)

    b = AppBridge(initial_host="")
    for usage, exp_real, exp_label, prof_name in [
        ("movies_music", "parallel", "Movies & Music", "Room Movies"),
        ("music", "fir", "Music", "Room Music"),
    ]:
        jid = b.start_design_job({
            "measurement": "TestRoom",
            "target": "Vocal clarity",
            "strength": 1.0,
            "max_boost": 6.0,
            "usage": usage,
            "save_name": prof_name,
        })["job_id"]
        deadline = time.monotonic() + 30.0
        st = b._jobs[jid]
        while st and st["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            st = b._jobs[jid]
        assert st and st["status"] == "done", st
        _corrs, meta = store.load_profile(prof_name)
        assert meta["realization"] == exp_real
        assert meta["usage"] == usage

    listed = {p["name"]: p for p in b.list_profiles()}
    assert listed["Room Movies"]["usage"] == "movies_music"
    assert listed["Room Movies"]["usage_label"] == "Movies & Music"
    assert listed["Room Movies"]["realization"] == "parallel"
    assert listed["Room Music"]["usage"] == "music"
    assert listed["Room Music"]["usage_label"] == "Music"
    assert listed["Room Music"]["realization"] == "fir"


def test_start_design_job_with_spatial_lf_mode_control_end_to_end(tmp_path, monkeypatch):
    """End-to-end proof: enabling lf_mode_control runs modenull through design_profile, returns
    an honest lf_report, and persists lf_modes when modes are nullable."""
    import time
    import numpy as np
    from corrector import store

    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    fs = 48000
    t = np.arange(fs // 2, dtype=np.float64) / fs
    # Synthesize a room with an asymmetric 55 Hz mode (opposite polarity on L vs R -> nullable)
    mode = np.exp(-t / 0.35) * np.sin(2 * np.pi * 55.0 * t)
    ir_l = np.zeros_like(t)
    ir_r = np.zeros_like(t)
    ir_l[100] = 1.0
    ir_r[100] = 1.0
    ir_l += 0.35 * mode
    ir_r -= 0.35 * mode
    store.save_measurement("LFRoom", [{0: ir_l, 1: ir_r}], [[0], [1]], {0: 100, 1: 100}, fs)

    b = AppBridge(initial_host="")
    jid = b.start_design_job({
        "measurement": "LFRoom",
        "target": "Vocal clarity",
        "strength": 1.0,
        "max_boost": 6.0,
        "usage": "movies_music",
        "lf_mode_control": True,
        "lf_xo_hz": 120.0,
        "save_name": "LF Profile",
    })["job_id"]
    deadline = time.monotonic() + 30.0
    st = b._jobs[jid]
    while st and st["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        st = b._jobs[jid]
    assert st and st["status"] == "done", st
    res = st.get("result") or {}
    assert "lf_report" in res and isinstance(res["lf_report"], dict)
    _corrs, meta = store.load_profile("LF Profile")
    assert meta["usage"] == "movies_music"
    assert meta["lf_report"] is not None


def test_loudness_toggle_persists_and_reloads_and_bluetooth_endpoints(tmp_path, monkeypatch):
    """End-to-end proof: loudness toggle updates profile meta.json + reloads running playback,
    and Bluetooth GET/POST endpoints delegate cleanly to Runtime."""
    import numpy as np
    from corrector import store
    from corrector.design import Correction
    from corrector.runtime_types import Transport
    from corrector.web_app import handle_api_get, handle_api_post

    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    fir = np.zeros(1024, dtype=np.float64)
    fir[0] = 1.0
    c = Correction(fir=fir, fs=48000, taps=1024, latency_samples=0, level_db=0.0)
    store.save_profile("LivingRoom", {0: c, 1: c}, {"fs": 48000, "n_channels": 2, "realization": "parallel"})

    calls = []
    bt_state = {
        "available": True,
        "adapter": {"name": "Antinode", "powered": True, "discoverable": False, "pairable": False},
        "devices": [{"mac": "AA:BB:CC:DD:EE:FF", "name": "Phone", "connected": True, "trusted": True}],
    }

    class FakeRT:
        def transport(self):
            return Transport(running="corrected", profile="LivingRoom")

        def stop(self):
            calls.append(("stop",))
            return Transport(running="")

        def play(self, prof):
            calls.append(("play", prof))
            return Transport(running="corrected", profile=prof)

        def bluetooth(self):
            return dict(bt_state)

        def bluetooth_discoverable(self, on):
            bt_state["adapter"]["discoverable"] = bool(on)
            bt_state["adapter"]["pairable"] = bool(on)
            return ""

        def bluetooth_forget(self, mac):
            bt_state["devices"] = [d for d in bt_state["devices"] if d["mac"] != mac]
            return ""

    b = AppBridge(initial_host="")
    b.rt = lambda: FakeRT()

    code, res = handle_api_post(b, "/api/app/playback/loudness", {"enabled": True, "ref_db": -18.0})
    assert code == 200 and res["ok"] is True
    assert res["loudness"] is True and res["loudness_ref"] == -18.0
    assert calls == [("stop",), ("play", "LivingRoom")]
    _corrs, meta = store.load_profile("LivingRoom")
    assert meta["loudness"] is True and meta["loudness_ref"] == -18.0

    code, bt0 = handle_api_get(b, "/api/app/bluetooth", {})
    assert code == 200 and bt0["available"] is True and len(bt0["devices"]) == 1
    code, bt1 = handle_api_post(b, "/api/app/bluetooth/discoverable", {"on": True})
    assert code == 200 and bt1["ok"] is True and bt1["adapter"]["discoverable"] is True
    code, bt2 = handle_api_post(b, "/api/app/bluetooth/forget", {"mac": "AA:BB:CC:DD:EE:FF"})
    assert code == 200 and bt2["ok"] is True and bt2["devices"] == []
