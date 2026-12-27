"""Guards for the GUI's core: the runtime selectors (RT / HW_RT / REC), the split/mic-host
logic, and the _bg background dispatcher.

Written BEFORE splitting this cluster out of gui_imgui into its own module, precisely so the
move is safe -- these pin the behaviour that must stay identical whether the functions live in
gui_imgui or are re-exported from an extracted core module. They are logic-only (no window),
so they run in the normal suite.
"""
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_ROOT, os.path.join(_ROOT, "src")]


def _reset(g):
    """Clear the per-session caches so each assertion starts clean."""
    g._RT_CACHE.clear()
    if hasattr(g._local_service, "tried"):
        g._local_service.tried = False


def test_rt_picks_in_process_or_remote_by_remote_host():
    from corrector import gui_imgui as g
    from corrector.runtime import LocalRuntime, RemoteRuntime
    saved = g.U.remote_host
    os.environ["ANTINODE_NO_SERVICE"] = "1"          # no service -> in-process fallback
    try:
        _reset(g)
        g.U.remote_host = ""
        assert isinstance(g.RT(), LocalRuntime), "no host + no service -> in-process"
        _reset(g)
        g.U.remote_host = "pi.local:8080"
        r = g.RT()
        assert isinstance(r, RemoteRuntime) and r.address == "pi.local:8080"
        assert g.RT() is r, "RT must cache per host, not reconnect every call"
    finally:
        g.U.remote_host = saved
        os.environ.pop("ANTINODE_NO_SERVICE", None)
        _reset(g)


def test_hw_rt_follows_the_configured_instance_not_the_engine():
    """The whole reason HW_RT exists: you can edit a Pi's routing while the engine is local,
    or vice versa. It keys on U.hw_host, independently of U.remote_host."""
    from corrector import gui_imgui as g
    from corrector.runtime import LocalRuntime, RemoteRuntime
    saved = (g.U.hw_host, g.U.remote_host)
    try:
        _reset(g)
        g.U.hw_host, g.U.remote_host = "", "pi.local:8080"   # engine remote, routing local
        assert isinstance(g.HW_RT(), LocalRuntime)
        g.U.hw_host = "other.local:8080"
        r = g.HW_RT()
        assert isinstance(r, RemoteRuntime) and r.address == "other.local:8080"
        assert g.HW_RT() is r, "HW_RT must cache per configured host"
    finally:
        g.U.hw_host, g.U.remote_host = saved
        _reset(g)


def test_rec_split_and_mic_host_track_where_the_mic_is():
    from corrector import gui_imgui as g
    from corrector.runtime import LocalRuntime
    saved = (g.U.remote_host, g.U.mic_on_player)
    os.environ["ANTINODE_NO_SERVICE"] = "1"
    try:
        _reset(g)
        # Pi plays, mic on THIS computer -> a split measurement: record locally, mic host "".
        g.U.remote_host, g.U.mic_on_player = "pi.local:8080", False
        assert g._split_measurement() is True
        assert g._mic_host() == ""
        assert isinstance(g.REC(), LocalRuntime), "the sweep is captured locally in a split"
        # Mic on the player -> not split; record and play on the same machine.
        g.U.mic_on_player = True
        assert g._split_measurement() is False
        assert g._mic_host() == "pi.local:8080"
        assert g.REC() is g.RT(), "no split -> one machine records and plays"
        # No remote at all -> never a split.
        _reset(g)
        g.U.remote_host, g.U.mic_on_player = "", False
        assert g._split_measurement() is False
    finally:
        g.U.remote_host, g.U.mic_on_player = saved
        os.environ.pop("ANTINODE_NO_SERVICE", None)
        _reset(g)


def test_bg_runs_the_worker_sets_busy_and_refuses_re_entry():
    from corrector import gui_imgui as g
    saved = g.U.busy
    try:
        g.U.busy = ""
        seen = {}

        def work():
            seen["busy_during"] = g.U.busy
            seen["ran"] = True
        g._bg(work)
        for _ in range(200):                          # wait for the daemon thread
            if seen.get("ran"):
                break
            time.sleep(0.01)
        assert seen.get("ran"), "the worker never ran"
        assert seen["busy_during"] == "working", "busy must be set while a worker runs"
        for _ in range(100):
            if not g.U.busy:
                break
            time.sleep(0.01)
        assert g.U.busy == "", "_bg must clear busy in a finally, even so buttons do not jam"
        # A second _bg while busy must be refused (the single-slot contract).
        g.U.busy = "working"
        again = {"n": 0}
        g._bg(lambda: again.__setitem__("n", 1))
        time.sleep(0.05)
        assert again["n"] == 0, "_bg must refuse to run a worker while one is in flight"
    finally:
        g.U.busy = saved


def test_the_engine_address_is_committed_when_the_edit_is_finished():
    """Typing "antinode.local" froze the app between every letter.

    input_text fires on each keystroke, and the handler pointed the engine at whatever was in the
    field and then asked THAT host for its device list -- on the render thread. Fourteen letters
    meant fourteen hosts that do not exist, each paying a full mDNS timeout, and each half-typed
    fragment was saved as the appliance's address. Two things must hold: the field commits only
    when the edit is finished, and the commit itself does no blocking work on the render thread.
    """
    import ast
    import inspect

    from corrector import gui_feat_remote, gui_imgui

    panel = inspect.getsource(gui_feat_remote)
    i = panel.index('input_text("address##rh"')
    window = panel[i:i + 400]
    assert "enter_returns_true" in window, "Enter must be what commits it"
    assert "is_item_deactivated_after_edit" in window, "so must clicking away"
    # ...and NOT the per-keystroke `changed` flag on its own.
    head = panel[:i].rsplit("\n", 3)[-1]
    assert "if ch:" not in panel[i:i + 200].split("\n")[0], head

    fn = next(n for n in ast.walk(ast.parse(__import__('tests.split_modules', fromlist=['x']).gui_source()))
              if isinstance(n, ast.FunctionDef) and n.name == "_set_engine_host")
    body = ast.unparse(fn)
    assert "U.refresh()" not in body, "asking the new host for its devices must not block a frame"
    assert "_bg(" in body, "it belongs on a worker"


def test_a_deleted_profile_is_forgotten_on_disk_too(monkeypatch):
    """The bug this guards, as reported: Routing showed "the profile Second could not be loaded" for
    a profile deleted some time ago. Deleting cleared the in-memory pointer but never saved it, so
    settings.json still named it and the next launch loaded, failed on, and complained about a
    profile the user could no longer see anywhere."""
    import inspect

    from corrector import gui_imgui as g
    src = inspect.getsource(g._delete_profile_worker)
    assert "_save_settings()" in src, "clearing the active profile must be persisted"

    # ...and a pointer that goes stale some other way (deleted by hand, or on another machine) is
    # dropped when settings load, rather than surfacing as an error about a missing profile.
    from corrector import store
    monkeypatch.setattr(store, "list_profiles", lambda: ["Clarity FIR"])
    saved = g.U.active_profile
    try:
        monkeypatch.setattr(store, "load_settings", lambda: {"active_profile": "Second"})
        g._apply_settings()
        assert g.U.active_profile == "", "a profile that is not there must not stay selected"
        monkeypatch.setattr(store, "load_settings", lambda: {"active_profile": "Clarity FIR"})
        g._apply_settings()
        assert g.U.active_profile == "Clarity FIR", "one that IS there must survive"
    finally:
        g.U.active_profile = saved
