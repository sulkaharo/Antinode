"""Copying the desktop's profiles up to the appliance, without a way to lose any.

`compare_libraries` deliberately stopped at comparison -- "sync is distributed state with a
data-loss failure mode" -- and that reasoning is kept: this is one-way and additive, so the
dangerous half of sync does not exist rather than being guarded against.
"""
import pytest

from corrector.runtime import sync_profiles


def _spy():
    sent = []
    return sent, (lambda name: sent.append(name) or f"sent '{name}' (12 kB)")


def test_a_profile_the_appliance_lacks_is_sent():
    sent, push = _spy()
    out = sync_profiles("pi.local", {"New design": "a"}, send=push)
    assert sent == ["New design"] and out["sent"] == ["New design"]


def test_a_profile_that_differs_is_replaced_because_the_desktop_designs_them():
    sent, push = _spy()
    out = sync_profiles("pi.local", {"Clarity FIR": "differ"}, send=push)
    assert sent == ["Clarity FIR"] and out["sent"] == ["Clarity FIR"]


def test_a_profile_only_the_APPLIANCE_has_is_never_deleted():
    """The data-loss case, and the reason the original author declined to write sync at all. It is
    reported so the user can see it, and left exactly where it is."""
    sent, push = _spy()
    out = sync_profiles("pi.local", {"Someone elses": "b"}, send=push)
    assert sent == [], "nothing is sent for a profile we do not have"
    assert out["only_on_host"] == ["Someone elses"]
    assert out["sent"] == [] and not out["failed"]


def test_identical_profiles_are_not_resent():
    """A sync that re-uploads everything every time is a sync nobody presses twice."""
    sent, push = _spy()
    out = sync_profiles("pi.local", {"Clarity FIR": "same"}, send=push)
    assert sent == [] and out["unchanged"] == ["Clarity FIR"]


def test_one_failure_does_not_stop_the_rest_and_is_reported_by_name():
    def push(name):
        return "send failed: host reported: disk full" if name == "B" else f"sent '{name}'"
    out = sync_profiles("pi.local", {"A": "a", "B": "a", "C": "differ"}, send=push)
    assert out["sent"] == ["A", "C"], out
    assert list(out["failed"]) == ["B"] and "disk full" in out["failed"]["B"]


def test_a_dry_run_moves_nothing():
    """The library is the user's work. Being able to see what a sync WOULD do, before it does it,
    is the difference between a button people press and one they avoid."""
    sent, push = _spy()
    out = sync_profiles("pi.local", {"A": "a", "B": "differ", "C": "same", "D": "b"},
                        send=push, dry_run=True)
    assert sent == [], "a dry run sends nothing"
    assert out["sent"] == ["A", "B"] and out["unchanged"] == ["C"] and out["only_on_host"] == ["D"]


def test_internal_working_slots_are_not_pushed():
    """"~current" is the unsaved design the Correct tab keeps and "~session" the working capture
    set; both are overwritten by the next design. Copying them to an appliance would put a name on
    its picker that means something different an hour later."""
    sent, push = _spy()
    out = sync_profiles("pi.local", {"~current": "a", "~session": "a", "Real one": "a"}, send=push)
    assert sent == ["Real one"], sent
    assert sorted(out["skipped"]) == ["~current", "~session"]


def test_deleting_a_profile_removes_it_from_the_appliance_too(monkeypatch, tmp_path):
    """A library split across two machines that only deletes on one grows a second copy of
    everything you have thrown away -- and the appliance's picker, which is what a phone shows,
    keeps offering designs that no longer exist anywhere you can see them.

    Deleting what you are looking at, by name, is a different act from a sync that deletes on its
    own; the latter still does not exist.
    """
    from corrector import gui_imgui as G, gui_workers as W, store
    from corrector.gui_core import U
    gone = []

    class FakeRT:
        def delete_profile(self, name):
            gone.append(name)
            return ""

    saved = U.remote_host, W.RT, store.delete_profile, W._refresh_store, W._save_settings
    try:
        U.remote_host = "pi.local:8080"
        W.RT = lambda: FakeRT()
        store.delete_profile = lambda n: None
        W._refresh_store = lambda: None
        W._save_settings = lambda: None
        G._delete_profile_worker("Old design")
        assert gone == ["Old design"], "the appliance must lose it too"
        assert "appliance" in U.status, U.status

        # ...and with no appliance configured it is a purely local delete, with no error.
        gone.clear(); U.remote_host = ""
        G._delete_profile_worker("Another")
        assert gone == []
    finally:
        U.remote_host, W.RT, store.delete_profile, W._refresh_store, W._save_settings = saved


def test_a_sync_never_engages_what_it_sends(monkeypatch):
    """Copying a design up must not change what the room is playing. Not once, not for any of them.

    `push_profile`'s own default is `play=True` -- it was written for "send this to the Pi and play
    it", which is a deliberate act the user asks for. A sync is not that act. It is housekeeping,
    and if it engaged, the appliance would end every sync playing whatever sorted last, discarding
    what the listener had chosen. That is the same shape as the report *"the web remote shows the
    correct 5.1 correction profile as active, the Mac app keeps showing the 2.1 bass profile"*: a
    client's idea of the active profile overwriting the appliance's.

    `sync_profiles` pins `play=False` at its call site. **Every other test in this file injects
    `send=`, so that pin has never been executed by the suite** -- the default push is exactly the
    line nothing covered, and flipping it would have been silent. This exercises the real one.
    """
    from corrector import remote as _remote

    calls = []

    def _spy_push(name, host, port=8080, play=True):
        calls.append({"name": name, "host": host, "play": play})
        return f"sent '{name}' (12 kB)"

    monkeypatch.setattr(_remote, "push_profile", _spy_push)

    out = sync_profiles("pi.local", {"New design": "a", "Clarity FIR": "differ",
                                     "Someone elses": "b", "Unchanged": "same"})
    assert out["sent"] == ["Clarity FIR", "New design"]
    assert calls, "the real push was never reached, so this test proves nothing"
    assert all(c["play"] is False for c in calls), (
        "a sync engaged what it uploaded, so the appliance ends up playing the last profile "
        f"pushed rather than what the listener chose: {calls}")
    assert [c["name"] for c in calls] == ["Clarity FIR", "New design"], \
        "only the profiles the desktop owns are pushed"
    assert all(c["host"] == "pi.local" for c in calls)


def test_a_dry_run_reaches_the_appliance_not_at_all(monkeypatch):
    """The other half: a dry run must not touch the appliance even to upload, let alone engage."""
    from corrector import remote as _remote

    calls = []
    monkeypatch.setattr(_remote, "push_profile",
                        lambda *a, **k: calls.append(a) or "sent")
    out = sync_profiles("pi.local", {"New design": "a"}, dry_run=True)
    assert out["sent"] == ["New design"], "a dry run still reports what it would send"
    assert calls == [], "a dry run uploaded"
