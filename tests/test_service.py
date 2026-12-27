"""The local audio service, and the bind that keeps it off the network by default.

The UI is a client even at home, so that the networked path is the one exercised every
session rather than the one nobody runs. These cover the parts that fail quietly: spawning
the right command from a frozen build, adopting a service that is already up instead of
starting a second, and — the one with consequences — not listening on the LAN unless asked.
"""
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import service   # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _listeners_on(port: int) -> int | None:
    """How many processes listen on the port, or None when uncountable here.

    lsof where it exists (macOS, most Linux); netstat otherwise (Windows ships no
    lsof, and the old `bash -c "lsof | grep -c"` printed 0 there — counting nothing
    and failing the ==1 assertion precisely once the service started working)."""
    import shutil
    if shutil.which("lsof"):
        out = subprocess.run(
            ["bash", "-c", f"lsof -nP -iTCP:{port} -sTCP:LISTEN 2>/dev/null | grep -c LISTEN"],
            capture_output=True, text=True).stdout.strip()
        return int(out) if out.isdigit() else None
    r = subprocess.run(["netstat", "-ano" if os.name == "nt" else "-an"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return sum(1 for line in r.stdout.splitlines()
               if len(line.split()) >= 2 and line.split()[1].endswith(f":{port}")
               and "LISTEN" in line.upper())


# ---- the bind, which is a security property ---------------------------------


def test_reset_endpoint_and_watchdog_recover_a_stuck_appliance():
    """An engine that fails to open its device leaves the process alive but silent -- invisible
    to systemd's Restart=always. /api/reset gives a one-call clean-slate recovery, and the
    watchdog wants to resume whenever the appliance should be playing but is not. A deliberate
    /api/stop must switch that intent off so neither fights the user."""
    import inspect
    from corrector import remote
    post = inspect.getsource(remote.Handler.do_POST)
    assert '"/api/reset"' in post, "no reset endpoint"
    # reset must clear a stale shared-capture ring and resume, not just stop
    assert "clear_stale_ring" in post and "_resume_playback()" in post
    # the deliberate-stop and play intents drive the watchdog flag
    assert 'path == "/api/stop"' in post and "STATE.want_playback = False" in post
    # _measuring guards the watchdog off while a sweep holds the devices
    src = inspect.getsource(remote._measuring)
    assert ".done" in src, "watchdog must skip while a measurement job is still running"
    # the watchdog runs from run() and its tick is gated on all three conditions. The tick is
    # module level so it can be DRIVEN -- tests/test_watchdog_backoff.py does that.
    assert "_watchdog_tick(" in inspect.getsource(remote.run)
    runsrc = inspect.getsource(remote._watchdog_tick)
    assert "STATE.want_playback" in runsrc and "_measuring()" in runsrc
    assert "PLAY.primary.running()" in runsrc, (
        "the watchdog must not resume an engine that is already up -- and it asks the PRIMARY, "
        "deliberately: the group's own running() is false while a secondary is down, which would "
        "stop the very reconcile that brings that secondary back")


def test_output_prefers_the_routing_choice_over_the_cli_default():
    """The appliance regression: `remote --playback hw:Audio` pinned the output to ONE USB
    DAC, silently overriding the merged 'antinode_out' the user had selected in Routing, so
    every path without an explicit output (passthrough, auto-resume) played out of one card
    of two. The stored Routing config must win over the CLI default; an explicit request
    still wins over both; and with no Routing choice the CLI default is honoured."""
    from corrector import remote, remote_play, hardware
    # Patched on `remote_play`, not on the `remote` facade: `_output` lives there and reads its own
    # module-level `_outputs`, so a stub on the facade would sit unused while the real enumeration
    # ran. This test passed that way for one commit.
    saved_pb, saved_load, saved_outs = remote.STATE.playback, hardware.load, remote_play._outputs
    try:
        remote.STATE.playback = "hw:Audio"
        remote_play._outputs = lambda: ["hw:Audio", "antinode_out"]
        hardware.load = lambda: type("C", (), {"playback_device": "antinode_out"})()
        assert remote_play._output() == "antinode_out", "Routing choice must beat the CLI default"
        assert remote_play._output("hw:Audio") == "hw:Audio", "explicit request still wins"
        hardware.load = lambda: type("C", (), {"playback_device": ""})()
        assert remote_play._output() == "hw:Audio", "no Routing choice -> the CLI default is used"
    finally:
        remote.STATE.playback, hardware.load, remote_play._outputs = (
            saved_pb, saved_load, saved_outs)


def test_resume_follows_current_routing_not_the_stale_baked_devices():
    """The Pi bug: last_playback.json had output baked to the loopback's WRITE side
    ('Loopback: PCM (hw:2,0)') with no routing, so resume replayed it forever and no audio
    reached a speaker. Resume must refresh the devices from the routing configured NOW (a
    merged 'antinode_out') while keeping the remembered correction, and leave things alone
    when Routing is not engaged."""
    from corrector import remote, hardware
    saved = hardware.load
    try:
        merged = hardware.HardwareConfig(
            inputs=2, outputs=4, enabled=True,
            capture_device="Loopback: PCM (hw:2,1)", playback_device="antinode_out")
        hardware.load = lambda: merged
        pb = {"output": "Loopback: PCM (hw:2,0)", "capture": "Loopback: PCM (hw:2,1)",
              "n_channels": 2, "in_channels": 2, "firs": {"0": [1.0]}}
        remote._overlay_current_routing(pb)
        assert pb["output"] == "antinode_out", "resume ignored the current Routing output"
        assert pb["n_channels"] == 4 and pb["in_channels"] == 2
        assert pb["hw"]["playback_device"] == "antinode_out"
        assert pb["firs"] == {"0": [1.0]}, "the correction filters must be kept"
        # Routing not engaged -> the remembered request is left untouched.
        hardware.load = lambda: hardware.HardwareConfig(enabled=False, playback_device="")
        pb2 = {"output": "hw:Audio", "n_channels": 2}
        remote._overlay_current_routing(pb2)
        assert pb2 == {"output": "hw:Audio", "n_channels": 2}, "should not touch it when off"
    finally:
        hardware.load = saved


def test_tap_reads_its_own_fanout_not_the_engine_capture():
    """With the loopback tee the engine and the live tap read DIFFERENT fanout subdevices, so a
    tap can no longer jitter the engine's capture ring. --tap-capture drives STATE.tap_capture, and the
    tap opens at the loopback's native rate (matching what arecord will find on that sub)."""
    from corrector import remote, sources, monitor
    saved = (remote.STATE.capture, remote.STATE.tap_capture, remote.STATE.tap, remote.STATE.tap_clients,
             sources.loopback_native, monitor.SpectrumMonitor)
    try:
        remote.STATE.capture = "hw:Loopback,1,1"
        remote.STATE.tap_capture = "hw:Loopback,1,2"
        remote.STATE.tap, remote.STATE.tap_clients = None, 0
        sources.loopback_native = lambda dev: (44100, "S32_LE")
        seen = {}

        class FakeMon:
            def __init__(self, dev, fs):
                seen["dev"], seen["fs"] = dev, fs

            def start(self):
                return True
        monitor.SpectrumMonitor = FakeMon
        remote._tap_acquire()
        assert seen["dev"] == "hw:Loopback,1,2", "tap must read its own fanout, not the engine's"
        assert seen["fs"] == 44100, "tap must open at the loopback's native rate, not a nominal 48k"
    finally:
        (remote.STATE.capture, remote.STATE.tap_capture, remote.STATE.tap, remote.STATE.tap_clients,
         sources.loopback_native, monitor.SpectrumMonitor) = saved


def test_one_engine_per_card_not_per_channel():
    """A card is a clock domain, so the group spawns an extra engine per EXTRA card -- never per
    channel. An 8-channel DAC driving a whole system is one card and therefore ONE engine; only a
    genuinely multi-card setup pays for more."""
    from corrector import remote, hardware
    from corrector.hardware import HardwareConfig, Strip, Send
    saved = hardware.load
    try:
        # One 8-channel card: no secondary engines at all.
        strips = [Strip(out=i, name=f"o{i}", sends=[Send(input=i % 2)],
                        device="hw:Audio8", device_channel=i) for i in range(8)]
        hardware.load = lambda: HardwareConfig(inputs=2, outputs=8, enabled=True, strips=strips)
        assert len(remote.PLAY.engines()) == 1, "a single card must stay a single engine"
        # Two cards: exactly one secondary, on its own tee fanout.
        two = [Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
               Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1),
               Strip(out=2, name="Sub", role="sub", sends=[Send(input=0), Send(input=1)],
                     device="hw:Audio_1", device_channel=0)]
        hardware.load = lambda: HardwareConfig(inputs=2, outputs=3, enabled=True, strips=two)
        engines = remote.PLAY.engines()
        assert [d for d, _e in engines] == ["hw:Audio", "hw:Audio_1"], "one engine per CARD"
        assert engines[0][1] is remote.PLAY.primary, "the first card is the primary"
        assert engines[1][1] is not remote.PLAY.primary, "a second card gets its own process"
        # Routing disengaged -> the primary alone, so no caller needs a special case.
        hardware.load = lambda: HardwareConfig(inputs=2, outputs=2, enabled=False, strips=two)
        assert remote.PLAY.engines() == [("", remote.PLAY.primary)]
    finally:
        hardware.load = saved


def test_group_reconcile_is_a_noop_for_a_single_card():
    """With one output card there are no secondary engines, so reconcile neither spawns anything
    nor errors -- the plain single-engine appliance is untouched by the group machinery."""
    from corrector import remote, hardware
    from corrector.hardware import HardwareConfig, Strip, Send
    saved = hardware.load
    try:
        hardware.load = lambda: HardwareConfig(
            inputs=2, outputs=2, enabled=True,
            strips=[Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:A", device_channel=0),
                    Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:A", device_channel=1)])
        remote._group_reconcile(True, -10.0)
        remote._group_reconcile(False)
        assert len(remote.PLAY.engines()) == 1, "one card -> no secondary engine created"
    finally:
        hardware.load = saved


def test_run_binds_loopback_unless_asked():
    """The API has no authentication: whatever reaches it can start playback, upload a
    profile and rewrite the routing. It used to bind 0.0.0.0 unconditionally, which meant
    every device on the network. `lan` must exist and must default to off."""
    import inspect
    from corrector import remote
    sig = inspect.signature(remote.run)
    assert "lan" in sig.parameters, "there must be an explicit opt-in to share"
    assert sig.parameters["lan"].default is False, "sharing must not be the default"
    src = inspect.getsource(remote.run)
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert '"0.0.0.0" if lan else "127.0.0.1"' in code, code


def test_the_bind_is_really_loopback_only():
    """Asserted against a real socket, not the source: a listener on 127.0.0.1 must refuse a
    connection to this machine's LAN address."""
    from corrector.discover import local_addresses
    port = _free_port()
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    try:
        assert socket.create_connection(("127.0.0.1", port), timeout=2)
        for ip in local_addresses():
            try:
                socket.create_connection((ip, port), timeout=1).close()
                raise AssertionError(f"a loopback bind accepted a connection on {ip}")
            except (ConnectionRefusedError, TimeoutError, OSError):
                pass                                  # refused, which is the point
    finally:
        srv.close()


def test_discovery_stays_quiet_when_not_shared():
    """A service nobody else can reach must not answer "here I am" — it would appear in
    someone's Find results as a host they cannot connect to."""
    import inspect
    from corrector import remote
    src = inspect.getsource(remote.run)
    i = src.index("serve_probes")
    before = src[:i]
    assert "if lan:" in before, "probes must be started only when sharing"


def test_cli_exposes_the_share_flag():
    src = open(os.path.join(ROOT, "src", "corrector", "cli.py"), encoding="utf-8").read()
    assert '"--lan"' in src
    assert "no authentication" in src, "the flag must say what it exposes"


# ---- spawning ---------------------------------------------------------------


def test_spawn_argv_from_source_and_frozen():
    """A frozen build's sys.executable IS the app, not a Python. Its entry script forwards
    argv to the CLI, so the subcommand is the same — but the `-m` form would be nonsense."""
    argv = service._spawn_argv(9001, lan=False)
    assert argv[0] == sys.executable
    assert argv[1:] == ["-m", "corrector.cli", "remote", "--port", "9001"]

    real = getattr(sys, "frozen", None)
    sys.frozen = True
    try:
        argv = service._spawn_argv(9001, lan=True)
        assert argv == [sys.executable, "remote", "--port", "9001", "--lan"], argv
    finally:
        if real is None:
            del sys.frozen
        else:
            sys.frozen = real


def test_probe_returns_none_when_nothing_is_there():
    assert service.probe(_free_port(), timeout=0.6) is None


def test_ensure_can_be_told_not_to_spawn():
    addr, why = service.ensure(_free_port(), spawn=False)
    assert addr == "" and why


def test_ensure_starts_adopts_and_stops():
    """The whole lifecycle against a real process.

    Adoption is the part worth guarding: a second UI launch must attach to the running
    service rather than start a competing one, which would mean two engines fighting over
    the audio device — the exact bug the Runtime boundary removed one tier down.
    """
    port = _free_port()
    addr, why = service.ensure(port)
    if not addr:
        # No audio backend on this machine, or the spawn is not permitted here. Report it
        # rather than passing silently: this test is the only end-to-end cover of spawning.
        print(f"  (skipped: service would not start: {why})")
        return
    try:
        assert addr == f"127.0.0.1:{port}"
        hi = service.probe(port)
        assert hi and hi["app"] == "antinode"

        t0 = time.monotonic()
        again, _ = service.ensure(port)
        assert again == addr
        assert time.monotonic() - t0 < 3.0, "adoption should be a single probe, not a spawn"

        listeners = _listeners_on(port)
        if listeners is not None:
            assert listeners == 1, f"{listeners} services on port {port}"
    finally:
        service.stop(port)
    for _ in range(20):
        if service.probe(port, timeout=0.5) is None:
            break
        time.sleep(0.25)
    assert service.probe(port, timeout=0.5) is None, "the service ignored shutdown"


def test_stop_on_nothing_reports_rather_than_raises():
    assert service.stop(_free_port())


# ---- the UI's use of it -----------------------------------------------------


def test_gui_prefers_the_service_and_falls_back():
    """Playing music matters more than architectural consistency: if the service will not
    start, the UI drives the engine in-process and says why."""
    # The service/runtime plumbing moved to gui_core; span both files (it is still "the GUI").
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"), encoding="utf-8").read()
    src += open(os.path.join(ROOT, "src", "corrector", "gui_core.py"), encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "_local_service()" in code
    assert "LocalRuntime(cam=CAM)" in code, "the in-process fallback must remain"
    assert "ANTINODE_NO_SERVICE" in code, "there must be an escape hatch"
    assert "service_note" in code, "a fallback must be visible, not silent"


def test_service_start_is_tried_once_per_session():
    """A failed spawn takes seconds. Retrying it on every RT() would turn a broken service
    into a frozen interface."""
    import ast
    src = open(os.path.join(ROOT, "src", "corrector", "gui_core.py"), encoding="utf-8").read()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_local_service")
    body = ast.dump(fn)
    assert "tried" in body, "_local_service must remember that it already ran"


def test_the_ui_does_not_stop_the_service_at_exit():
    """The engine outliving the window is the feature. Stopping the service must be
    something the user asks for, never a side effect of closing a window."""
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"), encoding="utf-8").read()
    assert "service.stop" not in src, "the GUI must not shut the audio service down"
    assert "atexit.register(CAM.stop)" in src, "but it must still clean up ITS OWN engine"


def test_a_secondary_engine_takes_the_buss_parameters_from_the_tee_not_from_its_fanout():
    """The fault, as reported: "the Routing view shows the SUB is not outputting anything and indeed
    I think bass is thin".

    A fan-out reflects whoever opened it first. The secondary engine used to probe its own fan-out
    (`devices.running(cap)`) to learn what to capture, so an engine that beat the tee to the cable
    was handed its own stale guess, confirmed it, and pinned the subdevice where the tee could no
    longer open it. Neither side yields -- the tee retries once a second forever, the engine has no
    reason to exit -- so the sub played an empty cable for a whole session while its DAC stayed
    RUNNING and nothing anywhere reported an error.

    The bus's parameters have one owner, and it is the side that decides them.
    """
    from corrector import remote, hardware, devices, tee, export
    from corrector.hardware import HardwareConfig, Strip, Send
    saved = hardware.load, tee.bus_params, devices.running, export.build_device_config
    seen, probed = {}, []
    try:
        hardware.load = lambda: HardwareConfig(
            inputs=2, outputs=3, enabled=True,
            strips=[Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio",
                          device_channel=0),
                    Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio",
                          device_channel=1),
                    Strip(out=2, name="Sub", sends=[Send(input=0), Send(input=1)],
                          device="hw:Audio_1", device_channel=1)])
        tee.bus_params = lambda: devices.Params(44100, "S32_LE", 2)
        # What the cable would REFLECT: the engine's own stale parameters. Reading this is the bug.
        devices.running = lambda d, direction="": (probed.append(d)
                                                   or devices.Params(48000, "S24_3LE", 2))

        def spy(cfg, dev, corr, **kw):
            seen.update(kw)
            raise RuntimeError("stop here: the parameters are what this test is about")
        export.build_device_config = spy
        try:
            remote._group_reconcile(True)
        except Exception:
            pass
        assert seen.get("capture_samplerate") == 44100, (
            f"the secondary must capture at the bus's rate, got {seen.get('capture_samplerate')}")
        assert str(seen.get("capture_format")).startswith("S32"), seen.get("capture_format")
        assert not any("Loopback,1,2" in p for p in probed), (
            f"the fan-out must not be asked what it carries; probed {probed}")
    finally:
        (hardware.load, tee.bus_params, devices.running,
         export.build_device_config) = saved


def test_a_strips_meter_reads_its_own_channel_not_the_position_in_the_card_list():
    """The fault, as reported: "Routing dB meter still shows the sub as silent" -- on a system whose
    subwoofer was, at that moment, measurably playing.

    `playback_peak` is the CARDS' channels laid end to end. A 2.1 with the sub on hardware channel 1
    of its own card reports [mains 0, mains 1, sub 0, sub 1], so reading entry 2 for the third strip
    gives the sub card's unused channel -- silent for as long as the system exists, and silent in a
    way that looks exactly like a dead output.

    The mapping is published by the side that knows both halves: which engine drives which card, and
    where the routing puts each logical channel.
    """
    from corrector.playback import peaks_by_out
    from corrector.hardware import HardwareConfig, Strip, Send
    cfg = HardwareConfig(
        inputs=2, outputs=3, enabled=True,
        strips=[Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio",
                      device_channel=0),
                Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio",
                      device_channel=1),
                Strip(out=2, name="Sub", sends=[Send(input=0), Send(input=1)],
                      device="hw:Audio_1", device_channel=1)])
    per_device = {"hw:Audio": [-22.0, -24.0], "hw:Audio_1": [-1000.0, -38.0]}
    by_out = peaks_by_out(cfg, per_device)
    assert by_out == {0: -22.0, 1: -24.0, 2: -38.0}, by_out
    # The positional read is what was wrong, and this is the value it produced.
    flat = per_device["hw:Audio"] + per_device["hw:Audio_1"]
    assert flat[2] == -1000.0, "the old index landed on the card's unused channel"


def test_a_channel_whose_card_said_nothing_is_absent_rather_than_silent():
    """No reading and a reading of silence are different, and a meter should not invent the second
    from the first -- an engine that has not started yet would otherwise look like a dead speaker."""
    from corrector.playback import peaks_by_out
    from corrector.hardware import HardwareConfig, Strip, Send
    cfg = HardwareConfig(
        inputs=2, outputs=2, enabled=True,
        strips=[Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:A", device_channel=0),
                Strip(out=1, name="Sub", sends=[Send(input=0)], device="hw:B", device_channel=1)])
    assert peaks_by_out(cfg, {"hw:A": [-20.0]}) == {0: -20.0}


def test_every_designed_channel_gets_its_FIR_including_one_no_engine_mentions(tmp_path,
                                                                              monkeypatch):
    """The bug this guards had two victims and made no noise at all.

    `corrections()` looked for `corr_{ch}.wav` -- a filename nothing has ever written. The FIRs are
    saved as `fir_ch{n}_{hash}.wav`, and last_playback.json's `firs` key holds base64 COEFFICIENTS,
    not paths. So it returned {} every time, and two things silently depended on that: a secondary
    card's engine was built with no Conv filter, leaving the subwoofer in a 2.1 running UNCORRECTED
    while the mains were corrected; and a verification pass asked for the corrected chain and got
    the bare one.

    Note the channel that matters most is the one the primary's config cannot name: it drives a
    two-channel card, so it references channels 0 and 1 and never mentions the sub's channel 2.
    Reading the answer out of the running config -- the obvious fix -- reproduces the gap exactly
    where it hurts. The design is the source.
    """
    import base64
    import json as _json
    import numpy as np
    from corrector import camilla, playback, store

    monkeypatch.setattr(store, "home", lambda: str(tmp_path))
    monkeypatch.setattr(camilla, "_filters_dir", lambda: str(tmp_path / "filters"))

    def enc(a):
        return base64.b64encode(np.asarray(a, dtype="<f4").tobytes()).decode()

    fir = np.zeros(64, dtype="<f4"); fir[0] = 1.0
    (tmp_path / "last_playback.json").write_text(_json.dumps({
        "mode": "corrected", "fs": 48000, "makeup_db": 1.5,
        "firs": {str(ch): {"fir": enc(fir * (ch + 1)), "taps": 64, "latency_samples": 0}
                 for ch in (0, 1, 2)}}))

    svc = playback.PlaybackService(primary=None)
    files, makeup = svc.corrections()
    assert sorted(files) == [0, 1, 2], f"the sub's channel is the whole point; got {sorted(files)}"
    assert all(str(p).endswith(".wav") and __import__("os").path.isfile(p)
               for p in files.values()), files
    assert makeup == 1.5
    # Idempotent: content-hashed names, so asking twice does not disturb a running engine's files.
    assert svc.corrections()[0] == files


def test_a_passthrough_playback_offers_no_corrections(tmp_path, monkeypatch):
    """Only a corrected playback has FIRs to hand out; passthrough must not resurrect old ones."""
    import json as _json
    from corrector import playback, store
    monkeypatch.setattr(store, "home", lambda: str(tmp_path))
    (tmp_path / "last_playback.json").write_text(_json.dumps({"mode": "passthrough", "firs": {}}))
    assert playback.PlaybackService(primary=None).corrections() == ({}, 0.0)
