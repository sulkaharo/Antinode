"""Which correction is engaged belongs to the machine that PLAYS.

Reported: "the 7.1 profile appeared as being used in Playback immediately after it had been made,
but restarting antinode on the mac caused the setting to flip to previous".

The appliance persists it in `engaged.json` and reports it in `/api/state` -- measured live, the
appliance said "7.1" throughout. The desktop kept its own `active_profile` in `settings.json`,
restored it at launch and applied it, so a profile made and engaged on the appliance was replaced
by whatever that laptop last had.

Same field, same rule, same reason as the master volume, which this poller has synced from the
engine for exactly this reason since the day a connecting desktop dropped a room to near silence.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


def test_the_startup_restore_is_skipped_when_the_engine_is_remote():
    import inspect

    from corrector import gui_imgui
    src = inspect.getsource(gui_imgui)
    i = src.index('Load the highlighted profile\'s corrections')
    block = src[i:i + 900]
    assert "U.remote_host" in block, (
        "launch still applies this laptop's remembered profile to a remote appliance")
    assert 'U.active_profile = ""' in block


def test_the_poller_adopts_the_engines_profile():
    import inspect

    from corrector import gui_core
    src = inspect.getsource(gui_core._start_transport_poller)
    assert 'getattr(U.tport, "profile"' in src, (
        "the poller never reads the profile the engine reports")
    assert "synced_profile" in src, "the profile would be re-adopted on every poll"


def test_it_adopts_once_per_host_not_once_per_poll():
    """Syncing every poll would fight the user the instant they picked a different profile."""
    import inspect

    from corrector import gui_core
    src = inspect.getsource(gui_core._start_transport_poller)
    i = src.index("synced_profile = key")
    assert "if prof and key != synced_profile" in src[max(0, i - 400):i], src[i - 400:i]


def test_adopting_never_writes_to_the_engine():
    """The scar CLAUDE.md carries about this tab: an adopt that fell through to a hot-swap.

    `_apply_profile` must stay a pure local state update -- loading the profile's corrections into
    the design slot -- or reflecting what the appliance plays would restart it.
    """
    import inspect

    from corrector import gui_workers
    src = inspect.getsource(gui_workers._apply_profile)
    for forbidden in ("RT().start", "RT().play", "put_config", "_load_profile_worker", "eng.start"):
        assert forbidden not in src, f"_apply_profile calls {forbidden}, so adopting would write"


def test_the_appliance_reports_the_profile_at_all():
    """If /api/state stopped carrying it, the poller would silently adopt nothing."""
    import inspect

    from corrector import remote, runtime_remote
    assert '"profile": _load_engaged()["profile"]' in inspect.getsource(remote)
    assert 'profile=str(d.get("profile") or "")' in inspect.getsource(
        runtime_remote.RemoteRuntime._transport_from)
