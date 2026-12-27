"""Tests for LAN discovery of the playback host, and the agent-side fixes it needed.

These run a real agent on a real socket rather than mocking one. Discovery is almost entirely
about how the operating system's network stack actually behaves, and every bug found while
building it was of exactly that kind — a mocked socket would have passed while the feature
did not work at all:

* limited broadcast to 255.255.255.255 fails outright on macOS (EADDRNOTAVAIL) unless the
  sending socket is bound to an interface address first;
* the subnet broadcast address draws no reply on macOS even so;
* the "which address is mine" trick returns the *VPN's* address on any machine running
  Tailscale or similar, so binding to it broadcasts into the tunnel and finds nothing.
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

from corrector import discover   # noqa: E402

#: A port unlikely to collide with anything, including a real agent on the developer's LAN.
PORT = 8477


#: A second port for the impostor test, which must bind the port itself.
PORT_IMPOSTOR = PORT + 1

_INFO = {"app": "antinode", "version": "9.9.9", "port": PORT,
         "hostname": "test-pi", "running": "", "profiles": 3}
_STARTED = []


def _agent():
    """The shared probe responder, started once. Returns its (mutable) info dict.

    One per process, not one per test: `serve_probes` owns its socket for the life of the
    program (it is a daemon with no shutdown, which is right for the app and awkward here),
    and a second bind on the same UDP port fails — SO_REUSEADDR alone does not permit it on
    macOS.
    """
    if not _STARTED:
        t = discover.serve_probes(lambda: _INFO, PORT)
        assert t is not None, f"could not bind udp/{PORT} — is something else on it?"
        _STARTED.append(t)
        time.sleep(0.15)                  # let the socket reach recvfrom
    return _INFO


def test_probe_roundtrip_over_a_real_socket():
    """The wire protocol, end to end. Unicast, so no broadcast quirks are involved."""
    _agent()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(2.0)
    try:
        s.sendto(discover.PROBE, ("127.0.0.1", PORT))
        data, _addr = s.recvfrom(4096)
    finally:
        s.close()
    assert data.startswith(b"ANTINODE ")
    d = json.loads(data[len(b"ANTINODE "):])
    assert d["app"] == "antinode" and d["hostname"] == "test-pi"


def test_broadcast_probe_finds_a_local_agent():
    """`broadcast_probe` must find an agent on this machine.

    The loopback target exists precisely for this: macOS loops back neither a limited nor a
    subnet broadcast to a local socket, so without it a desktop that also plays would be
    undiscoverable — and this test would have been the thing that noticed.
    """
    _agent()
    found = discover.broadcast_probe(PORT, timeout=1.0)
    assert found, "no agent found by broadcast_probe"
    assert any(d["hostname"] == "test-pi" for d in found), found
    for d in found:
        assert d["port"] == PORT
        assert d["address"].endswith(f":{PORT}")


def test_probe_targets_cover_the_three_cases():
    """Unbound broadcast, per-address bound broadcast, and loopback.

    The bound variants are what make this work on macOS at all, and there must be one per
    local address — binding to a VPN address broadcasts into the tunnel, so if only one
    address were tried a Tailscale machine would find nothing.
    """
    targets = discover._probe_targets(PORT)
    assert (None, "255.255.255.255") in targets, "the Linux/Windows case is missing"
    assert (None, "127.0.0.1") in targets, "an agent on this machine would be invisible"
    bound = [t for t in targets if t[0] is not None]
    assert len(bound) == len(discover.local_addresses()), (
        "there must be one bound broadcast per local address")
    for bind, dest in bound:
        assert dest == "255.255.255.255"
        assert not bind.startswith("127.")


def test_local_addresses_are_plausible():
    """Whatever this returns must be usable as a bind address, or the bound broadcast — the
    only strategy that works on macOS — silently does nothing."""
    for ip in discover.local_addresses():
        assert not ip.startswith("127."), ip
        assert ip != "0.0.0.0"
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind((ip, 0))            # raises if it is not a real local address
        finally:
            s.close()


def test_route_probes_include_link_local():
    """169.254.0.0/16 must stay in the probe list.

    It is the only one a VPN does not capture. On this project's own Mac, Tailscale owns the
    default route *and* the RFC1918 ranges, so every other probe returns the tunnel address
    and the LAN interface — the one a Pi is actually on — is invisible without it.
    """
    assert any(p.startswith("169.254.") for p in discover._ROUTE_PROBES)


def test_replies_that_are_not_ours_are_ignored():
    """Something else answering on the port must not become a phantom Pi."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", PORT_IMPOSTOR))
    stop = threading.Event()

    def impostor():
        s.settimeout(0.2)
        while not stop.is_set():
            try:
                _d, addr = s.recvfrom(2048)
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                return
            try:
                s.sendto(b"ANTINODE " + json.dumps({"app": "something-else"}).encode(), addr)
            except OSError:
                return

    t = threading.Thread(target=impostor, daemon=True)
    t.start()
    time.sleep(0.15)
    try:
        assert discover.broadcast_probe(PORT_IMPOSTOR, timeout=0.8) == []
    finally:
        stop.set()
        s.close()


def test_resolve_gives_up_rather_than_blocking():
    """An unresolvable `.local` name must not hang the GUI thread.

    getaddrinfo blocks in C and cannot be cancelled, so it runs on an abandoned thread. If
    that regressed, this call would sit for however long the resolver takes.
    """
    t0 = time.monotonic()
    got = discover.resolve("antinode-does-not-exist-9f3a.local", timeout=0.6)
    dt = time.monotonic() - t0
    assert got is None
    assert dt < 3.0, f"resolve() blocked for {dt:.1f}s despite a 0.6s timeout"


def test_describe_rejects_a_non_agent():
    """Something answering HTTP on the port is not an Antinode host. This is what makes a
    remembered address trustworthy instead of merely reachable."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b'{"app": "some-other-appliance"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert discover.describe("127.0.0.1", srv.server_address[1], timeout=2.0) is None
    finally:
        srv.shutdown()


def test_find_agents_dedups_one_host_reached_several_ways():
    """One machine answering on several addresses is one entry, not a quiz.

    A Pi is routinely reachable as `antinode.local`, as its LAN address, and — when it is
    this same computer — as 127.0.0.1. Listing three is what the first version did, and it
    made `push` refuse to choose.
    """
    real = discover.broadcast_probe
    base = {"app": "antinode", "version": "1", "port": PORT, "hostname": "one-pi"}
    # Loopback FIRST on purpose: the real prober sorts it last, and find_agents must not
    # depend on that to keep the routable address.
    discover.broadcast_probe = lambda port=PORT, timeout=1.0: [
        {**base, "host": "127.0.0.1", "address": f"127.0.0.1:{PORT}"},
        {**base, "host": "192.168.1.9", "address": f"192.168.1.9:{PORT}"},
    ]
    realres = discover.resolve
    discover.resolve = lambda host, timeout=1.5: None      # no .local on this network
    try:
        out = discover.find_agents(port=PORT, timeout=0.2)
    finally:
        discover.broadcast_probe = real
        discover.resolve = realres
    assert len(out) == 1, [d["address"] for d in out]
    # The routable address must be the survivor — 127.0.0.1 is useless to anyone else.
    assert out[0]["host"] == "192.168.1.9", out[0]


def test_find_agents_puts_loopback_last():
    """Two genuinely different hosts: the remote one is the interesting answer."""
    real = discover.broadcast_probe
    discover.broadcast_probe = lambda port=PORT, timeout=1.0: [
        {"app": "antinode", "host": "127.0.0.1", "port": PORT, "hostname": "this-mac",
         "address": f"127.0.0.1:{PORT}"},
        {"app": "antinode", "host": "192.168.1.9", "port": PORT, "hostname": "the-pi",
         "address": f"192.168.1.9:{PORT}"},
    ]
    realres = discover.resolve
    discover.resolve = lambda host, timeout=1.5: None
    try:
        out = discover.find_agents(port=PORT, timeout=0.2)
    finally:
        discover.broadcast_probe = real
        discover.resolve = realres
    assert [d["hostname"] for d in out] == ["the-pi", "this-mac"], out


# ---- the agent-side fixes discovery depended on -----------------------------


def test_capture_device_is_not_hardcoded_to_a_mac_device():
    """`remote.py` hardcoded "BlackHole 2ch", which exists only on macOS.

    That made /api/play and /api/passthrough fail on the headless Pi this server exists for.
    It must come from the platform default and be overridable.
    """
    from corrector import plat, remote
    assert remote.STATE.capture == plat.default_loopback_capture()
    src = open(os.path.join(ROOT, "src", "corrector", "remote.py"), encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert 'STATE.capture = "BlackHole 2ch"' not in code
    import inspect
    assert "capture" in inspect.signature(remote.run).parameters
    assert "playback" in inspect.signature(remote.run).parameters


def test_hello_identifies_the_agent():
    """The payload discovery keys on. Must carry app, port and hostname, and fit a datagram."""
    from corrector import remote
    h = remote.hello()
    assert h["app"] == "antinode"
    assert h["hostname"] and isinstance(h["port"], int)
    assert "version" in h and "capture" in h
    assert len(json.dumps(h).encode()) < 1400, "must fit in one UDP datagram"


def test_output_selection_prefers_the_configured_device():
    """A Pi has HDMI, a headphone jack and probably a USB DAC. Picking whichever enumerates
    first is a coin toss, so a configured playback device must win."""
    from corrector import remote, remote_play
    real_outs, real_routed = remote_play._outputs, remote_play._routing_output
    remote_play._outputs = lambda: ["HDMI", "USB DAC"]
    old = remote.STATE.playback
    try:
        # Stub the routing rather than read the machine's own: this asserts the ORDER of the
        # preferences, and letting the developer's real config supply one of them made the test
        # pass or fail on what happened to be plugged in.
        remote_play._routing_output = lambda: ""
        remote.STATE.playback = ""
        # No fallback to "whatever enumerated first" any more: that is a coin toss, not a default,
        # and it is how audio used to appear from an unexpected card. With nothing configured and no
        # CLI default, the answer is "nowhere" -- and the playback paths refuse rather than guess.
        assert remote_play._output() == ""
        assert remote_play._output("USB DAC") == "USB DAC"   # an explicit request always wins
        remote.STATE.playback = "USB DAC"
        assert remote_play._output() == "USB DAC"
        # Configured but missing: return it anyway so CamillaDSP reports the real problem,
        # rather than silently playing out of the wrong device.
        remote.STATE.playback = "Unplugged DAC"
        assert remote_play._output() == "Unplugged DAC"
        # ...and the routing beats the CLI default, which is only a first-boot guess.
        remote_play._routing_output = lambda: "hw:Audio"
        assert remote_play._output() == "hw:Audio"
        assert remote_play._output("USB DAC") == "USB DAC"
    finally:
        remote_play._outputs, remote_play._routing_output = real_outs, real_routed
        remote.STATE.playback = old


def test_push_profile_is_shared_by_cli_and_gui():
    """The upload lived in cli.py, so the GUI could not use it and the split setup needed a
    terminal. It must be importable from remote, and cli must delegate rather than duplicate."""
    from corrector import remote
    assert callable(remote.push_profile)
    cli = open(os.path.join(ROOT, "src", "corrector", "cli.py"), encoding="utf-8").read()
    assert "from .remote import push_profile" in cli
    assert "upload_profile?name=" not in cli, "cli.py still builds the upload URL itself"


def test_push_profile_reports_a_missing_profile_without_raising():
    from corrector import remote
    msg = remote.push_profile("no-such-profile-xyz", "127.0.0.1", port=PORT)
    assert "failed" in msg and "no such profile" in msg


@pytest.mark.slow
def test_a_successful_search_always_reports_something():
    """The bug this guards: the found-list drew only when there was MORE than one hit and the
    status line only when there were NONE, so the commonest outcome -- exactly one host found
    -- rendered nothing at all and a successful search was indistinguishable from a failed
    one. The user reported it as "find on network says nothing is found" while discovery was
    in fact working perfectly.
    """
    from corrector import gui_imgui as g
    real = g.__dict__.get("_RT_CACHE")
    import corrector.discover as disc
    realfind = disc.find_agents
    one = [{"app": "antinode", "host": "pi.local", "port": 8080,
            "address": "pi.local:8080", "hostname": "pi", "profiles": 3}]
    disc.find_agents = lambda **kw: list(one)
    saved = (g.U.remote_host, g.U.hosts_found, g.U.hosts_msg)
    try:
        for pre in ("", "pi.local:8080", "10.0.0.9:8080"):
            g.U.remote_host, g.U.hosts_found, g.U.hosts_msg = pre, [], ""
            if real is not None:
                real.clear()
            g._discover_worker()
            assert g.U.hosts_found, f"a hit was dropped (was {pre!r})"
            assert g.U.hosts_msg, f"a successful search said nothing (was {pre!r})"
        # An unambiguous hit with nothing configured is selected for the user, and says so.
        g.U.remote_host, g.U.hosts_msg = "", ""
        if real is not None:
            real.clear()
        g._discover_worker()
        assert g.U.remote_host == "pi.local:8080"
        assert "selected" in g.U.hosts_msg
    finally:
        disc.find_agents = realfind
        g.U.remote_host, g.U.hosts_found, g.U.hosts_msg = saved
        if real is not None:
            real.clear()


def test_the_found_list_renders_for_a_single_hit_too():
    """Guards the specific condition that was wrong: `> 1` instead of a truth test."""
    import glob
    src = "\n".join(open(f, encoding="utf-8").read() for f in
                    sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py"))))
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "if len(U.hosts_found) > 1:" not in code, (
        "the found list is gated on more than one hit again")
    assert "if U.hosts_msg and not U.hosts_found:" not in code, (
        "the status line is gated on having found NOTHING again")
    # The Remote tab lists every instance including this computer, so the list is drawn
    # unconditionally and the status line always renders.
    assert "Antinode instances on this network" in code


def test_gui_wires_discovery_and_push():
    """The GUI must expose both, or none of this is reachable without a terminal."""
    import glob
    src = "\n".join(open(f, encoding="utf-8").read() for f in
                    sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py"))))
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "_discover_worker" in code and "find_agents" in code
    # The GUI sends via runtime.transfer (a copy between two runtimes), not remote.push_profile
    # -- that stayed for the CLI, which has no runtime to hold.
    assert "_push_worker" in code and "transfer(" in code
    # The scan lives in the Remote tab now -- one place for every remote decision, rather
    # than the same controls repeated in Measure and Playback.
    assert "Scan the network" in code
    assert "def _tab_remote(" in code, "there must be a dedicated Remote tab"
    assert "Send to Pi" in code
    # Both must run off the UI thread: discovery waits a second, upload can take many.
    assert "_bg(_discover_worker)" in code
    assert "_bg(_push_worker, nm)" in code


def test_discover_shows_the_remembered_host_before_the_slow_broadcast():
    """A remembered Pi must appear INSTANTLY on boot, not after the ~1 s broadcast wait. The
    worker confirms it first with one quick HTTP call and shows it, THEN broadcasts for others.
    This checks what the UI would already be showing at the moment the (slow) broadcast runs."""
    from corrector import gui_imgui as g
    from corrector import discover
    saved = (discover.describe, discover.find_agents, g.U.remote_host, g.U.hosts_found,
             g.U.hosts_busy)
    seen = {}
    try:
        g.U.remote_host, g.U.hosts_found = "antinode.local:8080", []
        discover.describe = lambda host, port=8080, timeout=1.5: {
            "hostname": "antinode", "host": host, "port": port, "address": f"{host}:{port}"}

        def fake_find(remembered=""):
            seen["shown"] = [h.get("hostname") for h in g.U.hosts_found]   # phase 1 already ran
            return [{"hostname": "antinode", "host": "antinode.local", "port": 8080,
                     "address": "antinode.local:8080"}]
        discover.find_agents = fake_find
        g._discover_worker()
        assert seen["shown"] == ["antinode"], (
            "the remembered Pi was not shown before the broadcast; boot still waits ~1 s")
    finally:
        (discover.describe, discover.find_agents, g.U.remote_host, g.U.hosts_found,
         g.U.hosts_busy) = saved


def test_a_foreign_device_index_never_reaches_an_aplay_command_line():
    """The bug this guards, as reported: "aplay -D 1 failed: Unknown PCM 1".

    A desktop driving a split measurement sent its own PortAudio device INDEX as out_device. An index
    is a position in THAT machine's enumeration and nothing at all on this one, and it went straight
    into a shell argument. The appliance's output is the routing's -- there has been no other answer
    since the playback-device picker went away -- so anything that cannot be a device name here is
    discarded and _output() gives the real one.
    """
    from corrector import remote
    for foreign in (1, 0, 7, "1", "12", True, None, "", 2.0):
        assert remote._requested_output(foreign) == "", f"{foreign!r} must not be used as a device"
    # A real name, from a caller that genuinely means it, still wins.
    assert remote._requested_output("hw:Audio") == "hw:Audio"
    assert remote._requested_output("antinode_out") == "antinode_out"
    assert remote._requested_output(" hw:Audio,0 ") == "hw:Audio,0"

    # ...and play_sweep must resolve through _output(), not keep its own fallback chain. It had one,
    # which re-introduced the "whatever enumerated first" coin toss that _output deliberately dropped.
    import inspect
    src = inspect.getsource(remote.play_sweep)
    assert "_output(_requested_output(" in src, "the sweep must use the one output resolver"
    assert "_outputs()[0]" not in src, "no private fallback to the first enumerated device"


def test_the_desktop_does_not_send_its_own_device_index_to_another_machine():
    """Fixed at the source as well as the destination: in a split measurement the speakers are on the
    other machine, so which device they are is not this one's to name."""
    import inspect
    from corrector import gui_imgui
    src = inspect.getsource(gui_imgui._do_measure)
    assert "_split_measurement()" in src and 'out_dev = ""' in src, (
        "a split measurement must not pass this machine's out_map index")
