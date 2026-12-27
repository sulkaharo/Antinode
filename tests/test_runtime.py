"""Conformance suite for the Runtime boundary: every test runs against BOTH implementations.

This is the point of the exercise. Local and remote were previously two separate designs —
fourteen `if U.remote_host:` forks in the GUI, two `Camilla` instances, two views of the
profile library — and the remote half, being the one nobody runs daily, was the half that
rotted. A narrow interface is cheap to test twice, and testing it twice is the only thing
that keeps them honest.

`RemoteRuntime` here talks to a real `remote.py` server over a real socket on localhost. Not
a mock: the bugs this boundary exists to prevent are serialisation and error-path bugs, and
a mock reproduces neither.

⚠️ Deliberately NOT exercised: anything that opens an audio device. `measure()` and the
transport start paths would grab the machine's hardware, and a test suite that hijacks the
speakers is a test suite people stop running. Their *error* paths are covered, which is where
the local/remote contract actually differs.
"""
import json
import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import runtime as rt   # noqa: E402

_SERVER = []


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _remote() -> rt.RemoteRuntime:
    """A RemoteRuntime pointed at a real server in this process, started once."""
    if not _SERVER:
        from http.server import ThreadingHTTPServer
        from corrector import remote
        port = _free_port()
        remote.STATE.port = port
        srv = ThreadingHTTPServer(("127.0.0.1", port), remote.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        _SERVER.append((srv, port))
        time.sleep(0.2)
    return rt.RemoteRuntime(f"127.0.0.1:{_SERVER[0][1]}")


def _both() -> list:
    """The implementations under test. Every conformance test iterates this."""
    return [rt.LocalRuntime(), _remote()]


# ---- the contract, checked on both ------------------------------------------


def test_both_satisfy_the_protocol():
    """Structural conformance. Catches a method renamed on one side only — which is exactly
    how the two drifted apart before there was an interface to drift from."""
    for r in _both():
        assert isinstance(r, rt.Runtime), f"{type(r).__name__} does not satisfy Runtime"
        for m in ("hello", "devices", "test_tone", "measure", "play", "passthrough",
                  "stop", "transport", "set_volume", "profiles", "get_profile",
                  "put_profile"):
            assert callable(getattr(r, m, None)), f"{type(r).__name__} lacks {m}()"


def test_hello_identifies_and_advertises():
    for r in _both():
        info = r.hello()
        assert isinstance(info, rt.RuntimeInfo)
        assert info.kind == r.kind
        assert info.reachable, f"{r.kind} unreachable: {info.error}"
        assert info.protocol == rt.PROTOCOL, f"{r.kind} protocol {info.protocol}"
        # The UI asks rather than assumes, so the answer must be non-empty and usable.
        assert info.features, f"{r.kind} advertised no features"
        assert info.has("profiles") and info.has("transport")


def test_devices_returns_typed_objects_on_both():
    """The shapes must match. `query_devices` uses in/out; the wire uses the same short keys;
    the UI must see neither."""
    for r in _both():
        for d in r.devices():
            assert isinstance(d, rt.Device)
            assert isinstance(d.name, str)
            assert isinstance(d.inputs, int) and isinstance(d.outputs, int)


def test_transport_shape_matches_on_both():
    for r in _both():
        t = r.transport()
        assert isinstance(t, rt.Transport)
        assert isinstance(t.running, str), "running must be a string, never None"
        assert isinstance(t.error, str), "error must be a string, never None"
        assert t.playing == bool(t.running)


def test_profiles_are_typed_and_agree():
    """Both read the same library on this machine, so they must report the same names."""
    local, remote = rt.LocalRuntime(), _remote()
    ln = sorted(p.name for p in local.profiles())
    rn = sorted(p.name for p in remote.profiles())
    assert ln == rn, f"local {ln} != remote {rn}"
    for p in local.profiles() + remote.profiles():
        assert isinstance(p, rt.ProfileRef)
        assert p.name


def test_both_publish_content_hashes():
    """The hash is what makes comparison possible without building a sync engine, and BOTH
    sides need it -- one side without is indistinguishable from a genuine mismatch."""
    for r in _both():
        profs = r.profiles()
        if not profs:
            continue                # nothing saved on this machine
        assert all(p.content_hash for p in profs), (
            f"{r.kind} published a profile with no content hash")


def test_get_profile_returns_identical_bytes_from_both():
    """The strongest conformance check available without touching hardware: the same profile
    fetched two entirely different ways must be byte-identical."""
    local, remote = rt.LocalRuntime(), _remote()
    names = [p.name for p in local.profiles()]
    if not names:
        return
    name = names[0]
    a, b = local.get_profile(name), remote.get_profile(name)
    assert a, "local returned no bytes"
    assert b, "remote returned no bytes"
    # Zip metadata (mtime) is written fresh each export, so compare the payload rather than
    # the container: same members, same contents.
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(a)) as za, zipfile.ZipFile(io.BytesIO(b)) as zb:
        assert sorted(za.namelist()) == sorted(zb.namelist())
        for n in za.namelist():
            assert za.read(n) == zb.read(n), f"{n} differs between local and remote"


def test_errors_are_returned_not_raised():
    """The rule the whole boundary rests on.

    Every remote call can fail in ways a local one cannot. If failure were an exception, the
    local implementation could quietly hold a contract the remote one cannot, and every call
    site would need two error styles.
    """
    for r in _both():
        assert r.get_profile("no-such-profile-zzz") == b""
        msg = r.put_profile("no-such-profile-zzz", b"not a zip at all")
        assert isinstance(msg, str) and msg, "a bad upload must report why"
        assert isinstance(r.set_volume(-20.0), str)


def test_measure_reports_a_bad_device_without_raising():
    """The error path only — a real measurement would seize the audio hardware."""
    params = rt.MeasureParams(out_device="no-such-output-device-zzz",
                              in_device="no-such-input-device-zzz", duration=0.2)
    for r in _both():
        res = r.measure(params)
        assert isinstance(res, rt.MeasureResult)
        assert not res.ok
        assert res.error, f"{r.kind} failed silently"


def test_unreachable_remote_degrades_instead_of_exploding():
    """The Pi is switched off. Everything must still return, and say so."""
    dead = rt.RemoteRuntime(f"127.0.0.1:{_free_port()}", timeout=1.0)
    info = dead.hello()
    assert not info.reachable and info.error
    assert dead.devices() == []
    assert dead.profiles() == []
    assert dead.get_profile("anything") == b""
    t = dead.transport()
    assert isinstance(t, rt.Transport) and t.error
    assert dead.measure(rt.MeasureParams("a", "b")).error


# ---- the factory and the wire types -----------------------------------------


def test_make_picks_the_implementation():
    """The single place that decides local vs remote. Everywhere else holds a Runtime."""
    assert isinstance(rt.make(""), rt.LocalRuntime)
    assert isinstance(rt.make("   "), rt.LocalRuntime)
    r = rt.make("192.168.1.5:8080")
    assert isinstance(r, rt.RemoteRuntime) and r.address == "192.168.1.5:8080"


def test_remote_url_building():
    # .invalid never resolves (RFC 2606), so this tests port/scheme building without DNS -- the
    # host is left as-is when it cannot be resolved to an IPv4 address (see the ipv4 test).
    r = rt.RemoteRuntime("nosuchhost.invalid")
    assert r._url("/x") == "http://nosuchhost.invalid:8080/x", "a bare host needs the port"
    assert rt.RemoteRuntime("h.invalid:9000")._url("/x") == "http://h.invalid:9000/x"
    assert rt.RemoteRuntime("http://h.invalid:1/")._url("/x").startswith("http://h.invalid:1/")


def test_remote_connects_over_ipv4_to_dodge_the_ipv6_hang():
    """A .local name resolves to an IPv6 record too, and the HTTP client tries IPv6 first -- a
    ~5 s hang per call on a v4-only LAN, which made opening the Pi in Routing take 10+ seconds
    (three such calls). The runtime rewrites the host to its IPv4 address (the A record only) so
    it connects straight there. Cache pre-seeded so the test does no real DNS.

    The cache is SHARED across runtimes now, not per instance: what a name resolves to is a
    property of the network, and the desktop makes one runtime per host plus another for the
    instance being configured, so per-instance meant paying the lookup several times for one
    frame. It also remembers FAILURES -- an absent `.local` host blocks about four seconds on
    mDNS and `_ipv4` sits on the render path. See tests/test_name_resolution_is_cached.py."""
    import time

    from corrector import runtime_remote as _rr
    _rr._IP_CACHE["antinode.local"] = ("10.1.2.3", time.monotonic())
    r = rt.RemoteRuntime("antinode.local:8080")
    assert r._url("/agent/hello") == "http://10.1.2.3:8080/agent/hello"
    # An address that is already an IP passes through untouched (no needless lookup).
    assert rt.RemoteRuntime("192.168.1.5:8080")._url("/x") == "http://192.168.1.5:8080/x"


def test_measure_params_roundtrip_as_json():
    """It crosses a network, so it has to serialise — the reason it is a dataclass and not
    another pile of keyword arguments."""
    p = rt.MeasureParams(out_device="DAC", in_device="UMIK", n_channels=4,
                         groups=[[0], [1], [0, 1]], arrivals=True)
    d = json.loads(json.dumps(p.as_dict()))
    assert d["groups"] == [[0], [1], [0, 1]]
    assert d["n_channels"] == 4 and d["arrivals"] is True


def test_device_adapts_the_query_shape():
    d = rt.Device.from_query({"index": 3, "name": "UMIK-1", "in": 1, "out": 0})
    assert (d.name, d.inputs, d.outputs, d.index) == ("UMIK-1", 1, 0, 3)
    assert rt.Device.from_query({}).name == ""          # must not raise on a sparse dict
    assert d.as_dict()["in"] == 1                        # round-trips to the wire shape


def test_device_roundtrip_preserves_every_key_the_gui_uses():
    """The GUI builds out_map/in_map from `index`, so losing it in the dataclass breaks
    device selection outright. It did, on the first real run -- no unit test called
    refresh(), so only running the thing caught it."""
    original = {"index": 7, "name": "USB DAC", "in": 0, "out": 8}
    back = rt.Device.from_query(original).as_dict()
    for k, v in original.items():
        assert back[k] == v, f"{k} lost in the round trip: {back}"
    for r in _both():
        for dev in r.devices():
            d = dev.as_dict()
            assert "index" in d and "name" in d and "in" in d and "out" in d


def test_protocol_version_is_advertised_by_the_agent():
    """A desktop and a Pi are separate installs and will drift. Without this the failure is
    an unexplained 500 instead of "this host is too old"."""
    from corrector import remote
    h = remote.hello()
    assert h["protocol"] == rt.PROTOCOL
    assert "features" in h and h["features"]


def test_local_runtime_owns_its_engine():
    """The GUI and remote.py each built their own Camilla, which is how "local" and "remote"
    became two designs. A runtime owns one, and callers reach it through the runtime."""
    r = rt.LocalRuntime()
    assert r.cam is not None
    import inspect
    src = inspect.getsource(rt.LocalRuntime)
    assert "self.cam" in src
    # An injected engine must be used as-is, so tests and the GUI can share one.
    sentinel = object()
    assert rt.LocalRuntime(cam=sentinel).cam is sentinel


# ---- the measurement job API ------------------------------------------------


def test_job_api_present_on_both():
    for r in _both():
        for m in ("start_measure", "job", "cancel"):
            assert callable(getattr(r, m, None)), f"{type(r).__name__} lacks {m}()"


def test_a_job_for_a_bad_device_ends_as_error_on_both():
    """The full job lifecycle without touching real hardware: start, poll, terminal state.

    A bad device name fails inside the worker, which is the interesting path — it proves the
    error crosses the job boundary rather than escaping as an exception on the thread, where
    it would leave the job 'running' forever and hang the UI's poll loop.
    """
    params = rt.MeasureParams(out_device="no-such-output-zzz",
                              in_device="no-such-input-zzz", duration=0.2)
    for r in _both():
        jid = r.start_measure(params)
        assert jid, f"{r.kind} would not start a job"
        st = None
        for _ in range(200):                      # 10 s ceiling
            st = r.job(jid)
            assert isinstance(st, rt.JobState)
            if st.finished:
                break
            time.sleep(0.05)
        assert st is not None and st.finished, f"{r.kind} job never finished: {st}"
        assert st.state == "error", f"{r.kind} ended {st.state}, expected error"
        assert st.error, f"{r.kind} failed with no reason"


def test_unknown_job_id_reports_rather_than_raises():
    for r in _both():
        st = r.job("no-such-job-zzz")
        assert isinstance(st, rt.JobState)
        assert st.state == "error" and st.error
        assert isinstance(r.cancel("no-such-job-zzz"), str)


def test_run_measurement_drives_a_job_to_completion_on_both():
    """The shared polling loop is written once and must work against either side."""
    params = rt.MeasureParams(out_device="no-such-output-zzz",
                              in_device="no-such-input-zzz", duration=0.2)
    for r in _both():
        seen = []
        res = rt.run_measurement(r, params, on_progress=lambda st: seen.append(st.state),
                                 poll=0.02)
        assert isinstance(res, rt.MeasureResult)
        assert not res.ok and res.error, f"{r.kind}: {res}"
        assert seen, f"{r.kind}: progress callback never fired"


def test_jobstate_survives_the_wire():
    """It is JSON in the remote case, so a result must round-trip exactly — a silently
    mangled impulse response would produce a plausible, wrong correction."""
    import numpy as np
    ir = np.linspace(-1.0, 1.0, 512)
    st = rt.JobState(id="j1", state="done", progress=1.0, peak_db=-6.0,
                     result=rt.MeasureResult(irs={0: ir, 1: ir * 0.5},
                                             arrivals={0: 120, 1: 121},
                                             fs=48000, latency_s=0.012))
    back = rt.JobState.from_dict(json.loads(json.dumps(st.as_dict())))
    assert back.state == "done" and back.id == "j1"
    assert back.result is not None and back.result.fs == 48000
    assert back.result.arrivals == {0: 120, 1: 121}
    assert abs(back.result.latency_s - 0.012) < 1e-9
    for k in (0, 1):
        # float32 on the wire, so exact equality is wrong; this is well inside its precision.
        assert np.allclose(back.result.irs[k], st.result.irs[k], atol=1e-6)


def test_a_failed_poll_is_not_a_failed_measurement():
    """Wifi drops; the sweep keeps running.

    Treating an unanswered poll as failure would discard a run that is minutes deep and
    perfectly healthy — the exact loss the job API exists to prevent.
    """
    dead = rt.RemoteRuntime(f"127.0.0.1:{_free_port()}", timeout=0.5)
    st = dead.job("some-job")
    assert st.state == "running", f"a dropped poll reported {st.state}"
    assert st.error, "it should still say what went wrong"


def test_cancel_flag_reaches_the_audio_callback():
    """Cancellation rides the monitor dict, because a PortAudio callback cannot be
    interrupted any other way. If the callbacks stop reading it, Cancel silently does
    nothing and the button becomes a lie."""
    import ast
    src = open(os.path.join(ROOT, "src", "corrector", "measure.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "record_sweep")
    cbs = [n for n in ast.walk(fn)
           if isinstance(n, ast.FunctionDef) and n.name in ("in_cb", "out_cb")]
    assert len(cbs) == 2, "record_sweep no longer has both callbacks"
    for cb in cbs:
        body = ast.dump(cb)
        assert "'cancel'" in body, f"{cb.name} does not check for cancellation"
    assert any(isinstance(n, ast.Raise) for n in ast.walk(fn)), (
        "a cancelled sweep must raise, not return a half-recorded buffer")


def test_cancelled_is_distinct_from_failed():
    """A deliberate stop is not an error, and must not be shown to the user as one.

    Behavioural, not a grep: the first version of this shipped with `Cancelled` flattened
    into a generic error by the broad `except Exception` one line below it, so a cancelled
    sweep reported state 'error' with red text. Only running a real sweep found it, because
    the source check passed the whole time.
    """
    from corrector.measure import Cancelled
    assert issubclass(Cancelled, Exception)

    class Stub:
        """A runtime whose job cancels on the second poll."""
        kind = "stub"

        def __init__(self):
            self.polls = 0
            self.cancelled = False

        def start_measure(self, params):
            return "j"

        def job(self, jid):
            self.polls += 1
            if self.polls < 2:
                return rt.JobState(id=jid, state="running", progress=0.3)
            return rt.JobState(id=jid, state="cancelled")

        def cancel(self, jid):
            self.cancelled = True
            return ""

    st = Stub()
    res = rt.run_measurement(st, rt.MeasureParams("a", "b"),
                             should_cancel=lambda: True, poll=0.01)
    assert st.cancelled, "run_measurement never asked the runtime to cancel"
    assert res.cancelled is True, "a cancelled run must be flagged as cancelled"
    assert not res.ok
    # Distinguishable from a genuine failure, which is the entire point.
    assert not rt.MeasureResult(error="device is on fire").cancelled


def test_run_measurement_asks_to_cancel_only_once():
    """Cancelling is not idempotent on the wire — it is an HTTP round trip per poll. Asking
    on every one of a hundred polls would hammer a Pi that is already winding down."""
    calls = []

    class Stub:
        kind = "stub"

        def __init__(self):
            self.n = 0

        def start_measure(self, params):
            return "j"

        def job(self, jid):
            self.n += 1
            return rt.JobState(id=jid, state="running" if self.n < 5 else "cancelled")

        def cancel(self, jid):
            calls.append(jid)
            return ""

    rt.run_measurement(Stub(), rt.MeasureParams("a", "b"),
                       should_cancel=lambda: True, poll=0.01)
    assert len(calls) == 1, f"cancel sent {len(calls)} times"


# ---- live telemetry ---------------------------------------------------------


def test_spectrum_returns_a_tap_on_both():
    """Both must hand back something with the two reads the Play panels use."""
    for r in _both():
        tap = r.spectrum("BlackHole 2ch", 48000)
        assert tap is not None, f"{r.kind} returned no tap"
        for m in ("start", "bands", "stereo", "stop"):
            assert callable(getattr(tap, m, None)), f"{r.kind} tap lacks {m}()"
        assert isinstance(tap, rt.Tap)


def test_remote_tap_reports_silence_as_no_data_not_a_flat_line():
    """None means "nothing to show". A tap that invents a flat spectrum from silence gets
    normalised to its own noise floor and pins the plot's expand-only axis for the session --
    that is a bug monitor.py already carries a long comment about."""
    tap = rt.RemoteTap("http://127.0.0.1:1/agent/live")
    assert tap.bands() is None
    assert tap.stereo(512) is None


def test_remote_tap_start_on_a_dead_host_does_not_raise():
    tap = rt.RemoteTap(f"http://127.0.0.1:{_free_port()}/agent/live")
    assert tap.start() is True          # the reader thread starts; the connection fails there
    # Poll rather than one fixed sleep: a refused connection lands in milliseconds on macOS
    # but took over 0.6 s on the Windows CI runner, which failed this for pure timing.
    for _ in range(100):
        if tap.error:
            break
        time.sleep(0.1)
    assert tap.bands() is None
    assert tap.error, "a failed connection must be recorded"
    tap.stop()


def test_wire_grid_is_log_spaced_and_bounded():
    import numpy as np
    g = rt.log_grid(48000)
    assert len(g) == rt.WIRE_BANDS
    assert g[0] >= 10.0 and g[-1] <= 24000.0
    assert np.all(np.diff(g) > 0), "the grid must ascend or np.interp silently misbehaves"
    # Log spacing: equal ratios, not equal differences.
    r = g[1:] / g[:-1]
    assert np.allclose(r, r[0], rtol=1e-4), "grid is not geometric"


def test_live_frames_encode_and_decode_losslessly_enough():
    """One frame through the real encoder and the real decoder.

    The stereo payload is int16, so this checks the quantisation is actually harmless for a
    goniometer rather than assuming it.
    """
    import numpy as np
    from corrector.remote import live_frames

    class FakeTap:
        def bands(self):
            f = np.geomspace(20, 20000, 300).astype(np.float32)
            return f, (np.linspace(-30, 10, 300)).astype(np.float32)

        def stereo(self, n=512):
            t = np.linspace(0, 1, 512)
            return (0.5 * np.sin(t * 50)).astype(np.float32), \
                   (0.4 * np.cos(t * 50)).astype(np.float32)

    gen = live_frames(FakeTap(), 48000, hz=1000.0)
    first = json.loads(next(gen).decode())
    assert first["f"], "the grid must be sent on the first frame"
    assert first["db"] and first["st"]

    tap = rt.RemoteTap("http://unused")
    for line in (json.dumps(first).encode(),):
        d = json.loads(line)
        import base64 as b64
        tap._f = np.frombuffer(b64.b64decode(d["f"]), dtype="<f4")
        tap._db = np.frombuffer(b64.b64decode(d["db"]), dtype="<f4")
        raw = np.frombuffer(b64.b64decode(d["st"]), dtype="<i2")
        tap._stereo = (raw.astype(np.float32) / 32767.0).reshape(-1, 2)
    f, db = tap.bands()
    assert len(f) == len(db) == rt.WIRE_BANDS
    assert np.all(np.diff(f) > 0)
    assert -40 < float(db.mean()) < 20, db.mean()
    l, r = tap.stereo(512)
    assert len(l) == len(r) == 512
    # int16 is ~ 3e-5 per step; a goniometer cannot show anything near that.
    assert np.max(np.abs(l - 0.5 * np.sin(np.linspace(0, 1, 512) * 50))) < 1e-3

    # A silent tap must produce an explicit null, not an invented spectrum.
    class Silent(FakeTap):
        def bands(self):
            return None

        def stereo(self, n=512):
            return None

    frame = json.loads(next(live_frames(Silent(), 48000, hz=1000.0)).decode())
    assert frame["db"] is None and frame["st"] is None


def test_grid_is_sent_once_not_per_frame():
    """It is a fifth of the payload. Resending it every frame would be pure waste."""
    import numpy as np

    class FakeTap:
        def bands(self):
            f = np.geomspace(20, 20000, 64).astype(np.float32)
            return f, np.zeros(64, dtype=np.float32)

        def stereo(self, n=512):
            return None

    from corrector.remote import live_frames
    gen = live_frames(FakeTap(), 48000, hz=1000.0)
    assert json.loads(next(gen).decode()).get("f")
    for _ in range(3):
        assert not json.loads(next(gen).decode()).get("f"), "grid resent"


def test_telemetry_is_advertised():
    from corrector import remote
    assert "telemetry" in remote.hello()["features"]
    assert _remote().hello().has("telemetry")


def test_tap_and_transport_use_the_same_runtime():
    """The meters must read the engine that is making the sound.

    Both now go through RT(), so a Pi's panels show the Pi's audio. Before transport moved,
    this asserted the opposite -- the tap had to be pinned local, because reading RT() then
    would have metered the Pi while the laptop played. The invariant was always "same
    runtime for both"; only the answer changed.
    """
    import ast
    from _gui_ast import find_fn          # _camilla_worker moved to gui_workers
    fn = find_fn("_camilla_worker")
    attrs = [n.func.attr for n in ast.walk(fn) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)]
    assert attrs.count("spectrum") == 1, f"{attrs.count('spectrum')} taps in the worker"
    assert attrs.count("start") >= 1, "playback must go through the runtime"
    for name in ("spectrum", "start"):
        call = next(n for n in ast.walk(fn) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute) and n.func.attr == name)
        holder = call.func.value
        assert isinstance(holder, ast.Call) and getattr(holder.func, "id", "") == "RT", (
            f"{name}() is not called on RT(): {ast.dump(holder)}")


def test_playback_no_longer_reaches_past_the_runtime():
    """The engine is the runtime's business now. The only direct CAM uses left must be the
    ones that are local BY DEFINITION -- reaping this process's own orphans, and the atexit
    stop, which must never silence a Pi just because a laptop closed its window."""
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"), encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    import re
    uses = sorted(set(re.findall(r"CAM\.[a-z_]+", code)))
    assert uses == ["CAM._reap_others", "CAM.stop"], uses
    assert "atexit.register(CAM.stop)" in code, (
        "quitting must still stop OUR engine -- and only ours")


def test_playback_bundle_survives_the_wire():
    """Filters travel as data, not as paths: the LF-mode FIRs the caller writes live on the
    caller's disk and mean nothing on the Pi. This is what made transport unforwardable."""
    import numpy as np
    fir = np.hanning(256)
    pb = rt.Playback(mode="corrected", fs=48000, n_channels=3, capture="cap", output="out",
                     channel_gains={0: -1.5, 1: 0.0}, channel_delays={2: 3.25},
                     loudness={"reference_level": -20.0}, makeup_db=2.0,
                     firs={0: (fir, 256, 128), 1: (fir * 0.5, 256, 128)},
                     lf={"crossover_hz": 80.0, "delay_ms": 2.0, "invert": True,
                         "firs": {0: fir, 1: fir}})
    back = rt.Playback.from_dict(json.loads(json.dumps(pb.as_dict())))
    assert back.mode == "corrected" and back.n_channels == 3
    assert back.channel_gains == {0: -1.5, 1: 0.0}
    assert back.channel_delays == {2: 3.25}
    assert back.loudness == {"reference_level": -20.0} and back.makeup_db == 2.0
    for ch in (0, 1):
        assert np.allclose(back.firs[ch][0], pb.firs[ch][0], atol=1e-6)
        assert back.firs[ch][1:] == (256, 128)
    assert back.lf["invert"] is True and back.lf["crossover_hz"] == 80.0
    assert np.allclose(back.lf["firs"][0], fir, atol=1e-6)
    # And it must rebuild the objects the engine actually takes.
    corrs = back.corrections()
    assert set(corrs) == {0, 1}
    assert corrs[0].fs == 48000 and corrs[0].taps == 256


@pytest.mark.slow
def test_start_never_opens_a_device_the_caller_named_badly():
    """A bad device must never end up open -- but the two runtimes refuse it differently.

    A LOCAL start has nothing but the request, so it errors. An APPLIANCE owns its routing: since
    /api/start began persisting what it is sent and playing from what is persisted, the devices in
    the request are advisory and the appliance's own win. That is the point of the refactor -- the
    desktop changes the playback MODE, it does not re-point the appliance's hardware on every play
    -- and it also means a desktop with a stale routing can no longer take the appliance silent.

    What must hold either way: the named device is not what gets opened.
    """
    import numpy as np
    pb = rt.Playback(mode="corrected", capture="no-such-capture-zzz",
                     output="no-such-output-zzz",
                     firs={0: (np.zeros(64), 64, 0), 1: (np.zeros(64), 64, 0)})
    for r in _both():
        t = r.start(pb)
        assert isinstance(t, rt.Transport)
        if t.error:
            assert not t.playing
            continue
        # Started -- so it must have substituted its own routing, not opened the named device.
        cur = r.transport()
        assert "no-such" not in (cur.error or ""), (
            f"{r.kind} reports the caller's nonexistent device: {cur.error}")


def test_transport_carries_what_the_meters_need():
    """headroom and capture level used to be read straight off the local Camilla object,
    which reports nothing useful when the engine is on another machine."""
    for r in _both():
        t = r.transport()
        assert hasattr(t, "headroom_db") and isinstance(t.headroom_db, float)
        assert hasattr(t, "capture_db")


# ---- split measurement: speakers there, microphone here ---------------------


def test_play_sweep_is_on_both_and_advertised():
    """The other half of a split measurement. Both runtimes must offer it, and the agent must
    say so in hello -- a desktop asks rather than assuming, since the Pi is a separate install."""
    for r in _both():
        assert callable(getattr(r, "play_sweep", None)), f"{type(r).__name__} lacks play_sweep"
    from corrector import remote
    assert "play-sweep" in remote.hello()["features"]


def test_play_sweep_reports_a_bad_device_without_raising():
    params = rt.MeasureParams(out_device="no-such-output-zzz", in_device="x", duration=0.2)
    for r in _both():
        err = r.play_sweep(params)
        assert isinstance(err, str) and err, f"{r.kind} played to a nonexistent device"


def test_measure_split_reports_silence_rather_than_inventing_numbers():
    """The check that matters most here, and it is not hypothetical: the first real run had
    the speakers unplugged, and without this the deconvolution locked onto the noise floor and
    returned four plausible impulse responses with arrival times that were pure chance."""
    class SilentPlayer:
        kind = "stub"

        def play_sweep(self, params):
            return ""              # "played" successfully, but nothing reaches the mic

    res = rt.measure_split(SilentPlayer(), rt.MeasureParams("out", "in", duration=0.2),
                           in_device="no-such-input-device-zzz")
    assert not res.ok
    assert res.error, "a silent or failed capture must say so"


def test_measure_split_surfaces_a_player_failure():
    class BrokenPlayer:
        kind = "stub"

        def play_sweep(self, params):
            return "aplay -D whatever failed: Channels count non available"

    res = rt.measure_split(BrokenPlayer(), rt.MeasureParams("out", "in", duration=0.2),
                           in_device="no-such-input-device-zzz")
    assert not res.ok and res.error


def test_split_measurement_keeps_one_output_stream():
    """Inter-channel timing survives two machines ONLY because every channel is played from
    one staggered buffer on the player's clock. A per-channel trigger over HTTP would destroy
    it, so the endpoint must play the whole schedule in one go."""
    import inspect
    from corrector import remote
    src = inspect.getsource(remote.play_sweep)
    assert "staggered_excitation" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "sched.buffer" in code, "the endpoint must play the whole schedule at once"
    # And it must go through ALSA on Linux, or it cannot address a merged plugin device.
    assert "aplay" in code and "IS_LINUX" in code


def test_appliance_remembers_and_resumes_the_last_playback():
    """The Pi should be playing the previous config at all times. The engaged playback is
    persisted whole (filters included) so a reboot resumes it without a profile lookup."""
    import tempfile
    import numpy as np
    from corrector import remote, remote_play
    from corrector.runtime import Playback
    with tempfile.TemporaryDirectory() as home:
        old = os.environ.get("CORRECTOR_HOME")
        os.environ["CORRECTOR_HOME"] = home
        try:
            # A routing with somewhere for sound to GO. Nothing plays through an unconfigured one
            # any more -- there is no hidden device to fall back to, so falling back would mean
            # choosing a card the user never picked.
            from corrector import hardware
            from corrector.hardware import HardwareConfig, Send, Strip
            hardware.save(HardwareConfig(
                inputs=2, outputs=2,
                strips=[Strip(out=0, name="FL", sends=[Send(input=0)],
                              device="hw:Audio", device_channel=0),
                        Strip(out=1, name="FR", sends=[Send(input=1)],
                              device="hw:Audio", device_channel=1)]).normalise())
            pb = Playback(mode="corrected", fs=48000, n_channels=2,
                          firs={0: (np.zeros(64), 64, 0), 1: (np.zeros(64), 64, 0)})
            remote._remember_playback(pb.as_dict())
            assert os.path.isfile(os.path.join(home, "last_playback.json"))
            # Resume reads it back and hands it to the engine. Stub start so no audio opens.
            got = {}
            real = remote_play._local
            class Stub:
                def start(self, p):
                    got["mode"] = p.mode
                    got["chans"] = sorted(p.firs)
                    from corrector.runtime import Transport
                    return Transport(running="corrected")
            remote_play._local = lambda: Stub()
            try:
                assert remote._resume_playback() == ""
            finally:
                remote_play._local = real
            assert got["mode"] == "corrected" and got["chans"] == [0, 1]
            # ...and with nowhere assigned, it refuses and says why instead of guessing a device.
            hardware.save(HardwareConfig(inputs=2, outputs=2,
                                         strips=[Strip(out=0, sends=[Send(input=0)])]).normalise())
            why = remote._resume_playback()
            assert "no output channel has been assigned" in why, why
        finally:
            if old is None:
                del os.environ["CORRECTOR_HOME"]
            else:
                os.environ["CORRECTOR_HOME"] = old


def test_resume_with_nothing_remembered_is_not_an_error_state():
    import tempfile
    from corrector import remote
    with tempfile.TemporaryDirectory() as home:
        old = os.environ.get("CORRECTOR_HOME")
        os.environ["CORRECTOR_HOME"] = home
        try:
            why = remote._resume_playback()
            assert "no previous playback" in why
        finally:
            if old is None:
                del os.environ["CORRECTOR_HOME"]
            else:
                os.environ["CORRECTOR_HOME"] = old


def test_a_sweep_pauses_and_resumes_the_appliance():
    """A measurement steps aside from continuous playback and comes back -- 'always playing
    unless doing something else'. Asserted structurally: play_sweep must stop CAM if it was
    running and resume in a finally."""
    import ast
    from tests.split_modules import service_source
    src = service_source()          # `play_sweep` lives in remote_measure since the split
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "play_sweep")
    body = ast.unparse(fn)
    assert "PLAY.stop()" in body, (
        "the sweep must free the output device from EVERY engine -- stopping only the primary left a "
        "second card still holding its device")
    assert "_resume_playback()" in body, "and hand it back afterwards"
    assert any(isinstance(n, ast.Try) and n.finalbody for n in ast.walk(fn)), (
        "resume must be in a finally, or a failed sweep leaves the appliance silent")


def test_the_gui_lets_the_user_say_which_machine_does_what():
    """Two roles, exposed. The app assumed the machine that plays also records, so a Pi wired
    to the speakers meant carrying the calibration mic to the Pi."""
    import ast
    import glob
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"),
               encoding="utf-8").read()
    core = open(os.path.join(ROOT, "src", "corrector", "gui_core.py"), encoding="utf-8").read()
    # These roles/labels are now spread across gui_imgui, gui_core and the feature modules; the
    # text checks span the whole gui package. `src`/`core` stay for the ASTs (_do_measure /
    # refresh, which live in gui_imgui / gui_core respectively).
    pkg = "\n".join(open(f, encoding="utf-8").read() for f in
                    sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py"))))
    code = "\n".join(l for l in pkg.splitlines() if not l.strip().startswith("#"))
    assert "mic_on_player" in code, "no way to say where the microphone is"
    assert "def REC(" in code, "there is no recorder-side runtime accessor"
    assert "_split_measurement()" in code
    # The roles are named in the Remote tab, which is the one place they are decided.
    assert "AUDIO ENGINE" in code and "MICROPHONE" in code, (
        "the two roles must be named in the UI, not implied")
    assert "def _tab_remote(" in code and "def _mic_host(" in code
    # The choice must be persisted, or it resets every launch.
    assert '"mic_on_player": U.mic_on_player' in code

    from _gui_ast import find_fn          # _do_measure moved to gui_workers
    fn = find_fn("_do_measure")
    body = ast.unparse(fn)
    assert "measure_split" in body and "run_measurement" in body, (
        "the measure path must dispatch on whether the two machines differ")

    # Input devices must come from the RECORDER: listing the player's inputs would offer
    # devices the recording will never open. UI.refresh lives in gui_core now.
    ref = next(n for n in ast.walk(ast.parse(core))
               if isinstance(n, ast.FunctionDef) and n.name == "refresh")
    assert "REC()" in ast.unparse(ref), "the input list does not follow the microphone"


def test_rec_falls_back_to_the_player_when_there_is_no_remote():
    """With no host configured both roles are this computer, and the question must not arise."""
    from corrector import gui_imgui as g
    old_host, old_mic = g.U.remote_host, g.U.mic_on_player
    try:
        g.U.remote_host, g.U.mic_on_player = "", False
        g._RT_CACHE.clear()
        assert g._split_measurement() is False
        g.U.remote_host, g.U.mic_on_player = "1.2.3.4:8080", False
        g._RT_CACHE.clear()
        assert g._split_measurement() is True
        g.U.mic_on_player = True
        assert g._split_measurement() is False, "mic on the player is the single-machine path"
    finally:
        g.U.remote_host, g.U.mic_on_player = old_host, old_mic
        g._RT_CACHE.clear()


# ---- transfer and library comparison ----------------------------------------


def test_upload_does_not_report_a_stale_engine_error_as_failure():
    """A failed playback attempt must not make later uploads look broken.

    The upload response carried the engine's `error` field, which callers read as "the
    upload failed" -- so after any playback error every subsequent send reported that old
    message while having worked perfectly. Found by test ordering, not by design.
    """
    import numpy as np
    remote = _remote()
    # Put the engine into an error state. NOT via a bad device in the request any more: the
    # appliance now overrides those from its own routing, which is exactly the fix that made this
    # precondition unreachable that way. Set the error directly -- what is under test here is that
    # a STALE error is not reported as an upload failure, not how the error got there.
    from corrector import remote as remote_mod
    remote_mod.PLAY.primary.error = "engine failed earlier: no such device"
    assert remote.transport().error, "precondition: the engine should be in an error state"
    local = rt.LocalRuntime()
    names = [p.name for p in local.profiles()]
    if not names:
        return
    assert rt.transfer(local, remote, names[0]) == "", (
        "a healthy upload reported the engine's stale error as its own failure")


def test_transfer_moves_a_profile_between_runtimes():
    """Push is dst.put_profile(src.get_profile(...)). Both runtimes here point at the same
    library, so a transfer is a no-op that must still report success rather than an error."""
    local, remote = rt.LocalRuntime(), _remote()
    names = [p.name for p in local.profiles()]
    if not names:
        return
    assert rt.transfer(local, remote, names[0]) == ""


def test_transfer_reports_a_missing_source_without_raising():
    local, remote = rt.LocalRuntime(), _remote()
    err = rt.transfer(local, remote, "no-such-profile-zzz")
    assert err and "could not be read" in err


def test_compare_libraries_classifies_every_profile():
    """Local and remote are the same library here, so everything must come back identical.
    A 'differ' would mean the two read paths disagree about the bytes."""
    local, remote = rt.LocalRuntime(), _remote()
    cmp = rt.compare_libraries(local, remote)
    for name, state in cmp.items():
        assert state in ("a", "b", "same", "differ"), (name, state)
    assert not [n for n, s in cmp.items() if s in ("a", "b")], cmp
    # Same files read two different ways, so they must compare EQUAL. Reporting "differ" for
    # identical libraries makes the feature worse than not having it.
    assert not [n for n, s in cmp.items() if s == "differ"], (
        f"identical profiles reported as differing: {cmp}")


def test_gui_goes_through_the_runtime():
    """The forks are gone. If one comes back, remote gains a bug local does not have."""
    from tests.split_modules import gui_source

    # The WHOLE GUI package. This named two files -- gui_imgui and gui_core -- and had already been
    # widened once when `RT` moved; `_set_engine_host` then moved to `gui_workers` and it went red
    # again. Naming files is the losing move: name the package and let the list live in one place.
    src = gui_source()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    for gone in ("agent_devices", "agent_measure", "agent_test"):
        assert gone not in code, f"gui still calls {gone} directly instead of the runtime"
    assert "def RT(" in code, "the GUI needs one place that resolves the runtime"
    assert "LocalRuntime(cam=CAM)" in code, (
        "the local runtime must wrap the GUI's existing engine, not build a second one")
    # Switching hosts must invalidate the cache or the GUI talks to the previous machine.
    # Cache invalidation is centralised in _set_engine_host now (the Remote tab is the one
    # place the host changes), so counting call sites is the wrong assertion -- assert the
    # single owner instead.
    assert "def _set_engine_host(" in code
    import ast as _ast
    _fn = next(n for n in _ast.walk(_ast.parse(src))
               if isinstance(n, _ast.FunctionDef) and n.name == "_set_engine_host")
    assert "_RT_CACHE.clear()" in _ast.unparse(_fn), (
        "changing the engine host must invalidate the runtime cache")


def test_gui_measures_with_one_ir_length():
    """ir_seconds was 1.0 locally and 0.5 remotely, so the same room measured through a Pi
    captured less decay and produced a different correction from identical inputs.

    Checked over the AST, not the text: the function's own docstring names `ir_seconds` while
    explaining this, and a substring count would have been fooled by the prose describing the
    very bug it is guarding.
    """
    import ast
    from _gui_ast import find_fn          # _do_measure moved to gui_workers
    fn = find_fn("_do_measure")
    vals = [kw.value for call in ast.walk(fn) if isinstance(call, ast.Call)
            for kw in call.keywords if kw.arg == "ir_seconds"]
    assert len(vals) == 1, f"{len(vals)} IR lengths in the measure path, expected one"
    assert isinstance(vals[0], ast.Constant) and vals[0].value == 1.0, ast.dump(vals[0])
