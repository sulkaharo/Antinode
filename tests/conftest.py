"""Point the whole suite at a scratch config directory, before anything imports `corrector`.

**The tests were reading the developer's real `~/.corrector` and talking to the appliance.** There
was no conftest, so `store.home()` resolved to the actual config directory, `settings.json` there
carried `remote_host = "antinode.local"`, and any code path that asks the ENGINE for something --
`gui_core.engine_routing`, the transport poller, the device list -- made HTTP round trips to a
Raspberry Pi in the next room.

Measured on 2026-09-06: `test_every_tab_renders_a_frame` took 32 seconds, and the whole suite
took two minutes with a third of it in four tests that render frames or search the network.

Three separate problems, one cause:

* **Slow.** Network latency and timeouts, paid per frame, in tests that are about layout.
* **Not reproducible.** The result depended on which machine ran it, what that machine's settings
  file happened to say, and whether the Pi was switched on. A suite whose answer moves with the
  room is not a regression suite.
* **Not safe.** `test_no_write_on_render.py` exists because opening a view once rewrote the
  appliance's volume. Those tests were pointed at a REAL appliance, so the thing they guard
  against was the thing they risked doing.

`CORRECTOR_HOME` is read fresh on every `store.home()` call, so setting it here -- at import, before
pytest collects anything -- is enough. Each run gets an empty directory: no remembered host, no
remembered profile, no calibration path, nothing carried in from the machine.

Tests that WANT a store fixture can still make one; this only removes the accidental one.
"""
import os
import socket
import tempfile

#: Kept for the life of the process. Module scope rather than a fixture, because the environment
#: has to be right before the first `import corrector.*` that pytest's collection triggers, and a
#: fixture runs far too late for that.
_SCRATCH = tempfile.mkdtemp(prefix="corrector-tests-")
os.environ["CORRECTOR_HOME"] = _SCRATCH


import pytest


@pytest.fixture(autouse=True)
def _isolate_ui_state():
    """Give every test the UI singleton as it found it.

    `gui_core.U` is one mutable object shared by the whole desktop, and tests set fields on it
    directly because that is the only way to put a view in a particular state. Nothing put them
    back, so a test's setup leaked into every test that ran after it -- and which tests those were
    depended on collection order, so the suite's answer depended on which files were selected.

    Two of those landed within an hour on 2026-09-06, both passing alone and failing in the suite:

    * `test_routing_view_renders_a_default_config` counted nine strips where it had set two -- 4
      inputs and 5 outputs, which is this machine's own `hardware.json`, arriving through a
      periodic refresh;
    * `test_every_response_curve_shares_one_reference_level` looked up the subwoofer's curve and
      got a main's, because channel labels now come from the routing and a leaked `engine_hw`
      named that channel something else.

    Neither was a fault in the code under test. Both cost more time than the slow tests everyone
    complains about, because a failure that depends on ordering is not reproducible from its own
    message.

    A shallow copy is enough: tests assign whole objects to these fields rather than mutating them
    in place, and a deep copy of the design state would be slower than the tests it protects.
    """
    from corrector.gui_core import U
    before = dict(U.__dict__)
    try:
        yield
    finally:
        U.__dict__.clear()
        U.__dict__.update(before)


# -- no test waits on a name resolver ----------------------------------------------------------
#
# Tests name hosts that do not exist -- `pi.local`, `antinode.local` -- because that is what the
# code under test takes. Resolving one is not free: an mDNS lookup for an absent `.local` name
# blocks about five seconds before giving up, and the suite paid that repeatedly. Measured on
# 2026-09-06, inside ONE frame-render test about layout: 16.6 s of `gethostbyname` plus 10 s of
# `getaddrinfo`.
#
# Worse than slow, it made the result depend on the room. On a network where `pi.local` happens to
# exist the same test connects to a real appliance; on a laptop with no resolver it returns at
# once. A suite whose answer moves with the network is not a regression suite.
#
# So a name that is not a literal address or the loopback fails IMMEDIATELY here. Anything
# genuinely about resolution -- `tests/test_name_resolution_is_cached.py` -- patches these itself
# and is unaffected, and `test_discover`'s UDP broadcasts never come through this path at all.
_LOOPBACK = {"localhost", "localhost.localdomain", "127.0.0.1", "::1", "0.0.0.0", ""}
_real_gethostbyname = socket.gethostbyname
_real_getaddrinfo = socket.getaddrinfo


def _is_literal(host: str) -> bool:
    h = str(host or "")
    return h in _LOOPBACK or all(c in "0123456789." for c in h) or ":" in h


def _no_dns_gethostbyname(host):
    if _is_literal(host):
        return _real_gethostbyname(host)
    raise OSError(f"[test suite] refusing to resolve {host!r}; see tests/conftest.py")


def _no_dns_getaddrinfo(host, *a, **kw):
    if _is_literal(host):
        return _real_getaddrinfo(host, *a, **kw)
    raise socket.gaierror(f"[test suite] refusing to resolve {host!r}; see tests/conftest.py")


socket.gethostbyname = _no_dns_gethostbyname
socket.getaddrinfo = _no_dns_getaddrinfo
