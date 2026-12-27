"""A name that does not resolve must be looked up once, not on every call.

Only successes were remembered. An mDNS lookup for an absent `.local` host blocks about four
seconds before giving up, every remote read goes through `_ipv4`, and some of those are on the
RENDER path -- `engine_routing`, the device list. So an appliance switched off or off the network
froze the desktop for seconds per frame.

Measured in the suite first, which is how it was noticed at all: one deliberately absent host cost
16.6 seconds of `gethostbyname` inside a single frame test. That is the same four seconds a
listener would have waited, four times over.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector import runtime_remote as RR  # noqa: E402


def _counting(monkeypatch, answer=None):
    calls = {"n": 0}

    def fake(host):
        calls["n"] += 1
        if answer is None:
            raise OSError("no such host")
        return answer

    import socket
    monkeypatch.setattr(socket, "gethostbyname", fake)
    RR._IP_CACHE.clear()
    return calls


def test_an_unresolvable_host_is_looked_up_once(monkeypatch):
    calls = _counting(monkeypatch)
    rt = RR.RemoteRuntime("pi.local:8080")
    for _ in range(50):
        rt._url("/api/state")
    assert calls["n"] == 1, f"fifty calls resolved the name {calls['n']} times"


def test_it_still_returns_a_usable_url_when_resolution_fails():
    RR._IP_CACHE.clear()
    rt = RR.RemoteRuntime("does-not-exist.invalid:8080")
    url = rt._url("/api/state")
    assert url.startswith("http://") and url.endswith("/api/state")
    assert "does-not-exist.invalid" in url, "a slow call beats no call"


def test_the_cache_is_shared_between_runtimes(monkeypatch):
    """The desktop makes one runtime per host, plus another for the instance being configured."""
    calls = _counting(monkeypatch)
    RR.RemoteRuntime("pi.local:8080")._url("/x")
    RR.RemoteRuntime("pi.local:8080")._url("/x")
    RR.RemoteRuntime("pi.local:9090")._url("/x")
    assert calls["n"] == 1, "each runtime resolved the same name for itself"


def test_a_host_that_comes_back_is_picked_up(monkeypatch):
    """An appliance rejoining the network is the ordinary case; nobody restarts the app for it."""
    import time
    calls = _counting(monkeypatch)
    rt = RR.RemoteRuntime("pi.local:8080")
    rt._url("/x")
    assert calls["n"] == 1
    RR._IP_CACHE["pi.local"] = (None, time.monotonic() - (RR.UNRESOLVED_TTL_S + 1.0))
    rt._url("/x")
    assert calls["n"] == 2, "the negative answer was cached forever"


def test_a_success_is_cached_and_used(monkeypatch):
    calls = _counting(monkeypatch, answer="192.168.1.50")
    rt = RR.RemoteRuntime("pi.local:8080")
    first = rt._url("/api/state")
    assert "192.168.1.50:8080" in first, first
    for _ in range(20):
        rt._url("/api/state")
    assert calls["n"] == 1


def test_an_ip_literal_is_never_resolved(monkeypatch):
    calls = _counting(monkeypatch)
    RR.RemoteRuntime("192.168.1.50:8080")._url("/x")
    assert calls["n"] == 0


def test_the_ttl_is_short_enough_to_recover_quickly():
    assert 5.0 <= RR.UNRESOLVED_TTL_S <= 60.0, RR.UNRESOLVED_TTL_S
