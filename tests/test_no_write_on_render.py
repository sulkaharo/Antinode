"""Drawing a frame must not change what the room is doing. Every tab, every shared field.

Reported plainly on 2026-08-22: *"Another UI fuckup: when I open the mac app and go to the playback
tab, it applies local settings to the PI. I just opened the view and it changed the volume."*

That one was fixed, and `test_routing_view.py::test_opening_the_playback_tab_does_not_engage_the_engine`
guards it -- by inspecting the source of one function in one tab. This file is the general form,
and it is the general form because the specific one keeps coming back wearing different clothes:
an output that reverted to loopback, a 5.1 selection that came back as 2.1 after a restart, the Mac
and the web remote disagreeing about which profile was engaged. CLAUDE.md's rule says it outright --
"an action the user did not take is an argument, not an implication" -- and a rule that is only
enforced at the one place it was last broken is not enforced.

**Where the assertion is made.** `RemoteRuntime` is the desktop's whole channel to the appliance,
and it is split cleanly: reads go through `_get`, writes through `_post`. So a POST during a render
IS a write to the appliance, whatever tab issued it and whatever it thought it was doing. Asserting
on that seam rather than on any tab's source means a new tab, or a new helper, is covered the day
it is written.

**Why the appliance's state is made to DIFFER on every shared field.** A desktop that happens to
agree with the appliance cannot reveal this bug: pushing a value identical to the one already there
changes nothing observable. The fake below answers with a 5.1 routing at -12 dB playing a profile
this desktop has never heard of, while `U` holds a stereo layout at 0 dB and a different profile --
so any field that travels, travels visibly.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import gui_core, gui_imgui as g, gui_plots, gui_workers, layouts
from corrector.runtime import RemoteRuntime
from tests.test_routing_view import _frame, _isolated_home, _setup

#: What the APPLIANCE says it is doing. Chosen to disagree with the desktop on every shared field.
APPLIANCE_LAYOUT = "5.1"
APPLIANCE_VOLUME = -12.0
APPLIANCE_PROFILE = "5.1 UUSI KORJATTU"

#: What this DESKTOP has in its own settings.json. Deliberately different, and deliberately the
#: values a fresh install would carry -- which is how the bug reaches a user who never chose them.
DESKTOP_LAYOUT = "2.0"
DESKTOP_VOLUME = 0.0
DESKTOP_PROFILE = "a profile only this laptop has"


class _Appliance(RemoteRuntime):
    """A stand-in appliance that answers reads and RECORDS writes instead of performing them.

    Subclasses the real client rather than reimplementing the protocol, so the code under test is
    the code that ships -- only the socket is replaced.
    """

    def __init__(self) -> None:
        super().__init__("appliance.test:8080")
        self.writes: list = []

    @property
    def _reads(self) -> dict:
        cfg = layouts.to_hardware(APPLIANCE_LAYOUT).as_dict()
        return {
            "/agent/hello": {"app": "antinode", "version": "0.1.0", "protocol": 1,
                             "hostname": "antinode", "running": "corrected",
                             "capture": "hw:Loopback,1,1",
                             "features": ["devices", "transport", "profiles", "config",
                                          "telemetry", "start", "multi-device"]},
            "/api/state": {"running": "corrected", "error": "",
                           "profiles": [APPLIANCE_PROFILE], "outputs": ["hw:Audio"],
                           "volume_db": APPLIANCE_VOLUME, "profile": APPLIANCE_PROFILE,
                           "engaged": {"profile": APPLIANCE_PROFILE, "mode": "corrected"}},
            "/agent/config": cfg,
            "/agent/profiles": {"profiles": [{"name": APPLIANCE_PROFILE, "hash": "abc"}]},
            "/agent/cards": {"multi_device": True,
                             "cards": [{"id": "Audio", "index": 0, "name": "DAC", "out": 8,
                                        "in": 8}]},
            "/agent/sources": {"playing": "AirPlay", "device": "hw:Loopback,1,1",
                               "why": "streaming", "sources": []},
            "/agent/bluetooth": {"available": False, "devices": []},
            "/agent/devices": {"devices": []},
        }

    def _get(self, path, timeout=None):
        for key, val in self._reads.items():
            if path.startswith(key):
                return val, ""
        # An unknown read is reported as unreachable, exactly as a real appliance that does not
        # implement it would be. Tabs must render through that -- the Pi is often simply away.
        return None, f"no canned response for {path}"

    def _post(self, path, body, timeout=None):
        self.writes.append((path, body))
        return {}, ""


#: Every module that binds `_bg`. They import it by name, so patching `gui_core._bg` alone leaves
#: nine already-bound copies untouched -- and each of those is a path a render could write through.
_BG_MODULES = ("gui_core", "gui_imgui", "gui_feat_playback", "gui_feat_routing",
               "gui_feat_correct", "gui_feat_measure", "gui_feat_diagnose",
               "gui_feat_profiles", "gui_feat_remote", "gui_feat_suite")


def _install(monkeypatch) -> _Appliance:
    """Point the GUI's runtime selector at the fake, and make background work happen INLINE.

    The inline part is not a convenience, it is what makes the assertion sound. `_bg` starts a
    daemon thread, so a write triggered by a render lands whenever that thread gets scheduled --
    which is very likely AFTER the assertion that was supposed to catch it. A guard that races the
    bug it is guarding against is worse than none, because it reports success.

    Running the worker inline also means a worker that raises fails the test loudly instead of
    dying silently in a thread nobody joins, which is how a Remote-tab worker with no `finally`
    once jammed every other button on the appliance's boot.
    """
    import importlib

    fake = _Appliance()
    monkeypatch.setattr(gui_core, "_RT_CACHE", {"": fake, "appliance.test:8080": fake})

    def _inline(fn, *args):
        fn(*args)

    for name in _BG_MODULES:
        mod = importlib.import_module(f"corrector.{name}")
        if hasattr(mod, "_bg"):
            monkeypatch.setattr(mod, "_bg", _inline)
    return fake


def _stub_apply_profile(name: str) -> dict:
    """Stand in for loading a profile off disk, publishing corrections exactly as the real one does.

    Two channels of trivial FIR: enough for `_camilla_worker` to build a `Playback` and try to
    send it, which is the write this file is watching for.
    """
    import numpy as np

    from corrector.design import Correction

    # The real dataclass, not a stand-in: `_camilla_worker` runs `inter_channel_align` over these,
    # which reads `level_db`, and a hand-rolled namespace missing one field aborts the very path
    # this test exists to watch -- silently, because `_load_profile_worker` catches everything.
    corrs = {ch: Correction(fir=np.zeros(16, dtype=float), fs=48000, taps=16,
                            latency_samples=0, level_db=-20.0)
             for ch in (0, 1)}
    g._design_worker.corrections = corrs
    # The real one sets this too, and leaving it out made `active_profile` look as though it never
    # adopted -- a stub artefact that would have been reported as a bug in the code under test.
    g.U.active_profile = name
    return corrs


def _desktop_state(*, fresh: bool) -> None:
    """Seed `U` for one of the two states this bug actually reaches a user in.

    `fresh=True` is the one that matters and the one the first version of this test missed. The
    Playback tab only ADOPTS the playing profile when nothing is loaded locally and nothing is
    designed -- which is exactly a desktop just launched against an appliance that has been playing
    all along, and exactly the state the report came from. Seeding a desktop that already had a
    profile loaded made the adopt branch unreachable, so the guard passed without ever executing
    the code it was written for.

    `fresh=False` is the other half: a desktop carrying its own stale settings.json, which is where
    `layout`, `volume` and `active_profile` travel from.
    """
    from corrector.hardware import HardwareConfig
    from corrector.runtime import Transport
    _setup(HardwareConfig.stereo(), in_names=["Umik-1"], out_names=["Speakers"])
    g.U.remote_host = "appliance.test:8080"
    g.U.layout, g.U.layout_chosen = DESKTOP_LAYOUT, True
    g.U.volume, g.U.makeup = DESKTOP_VOLUME, 0.0
    g.U.play_mode = "corrected"
    # The appliance has been playing since before this app opened. The transport is polled off the
    # UI thread, so a render sees it already populated.
    tport = Transport(running="corrected", profile=APPLIANCE_PROFILE,
                      volume_db=APPLIANCE_VOLUME)
    # What layout the appliance is actually DRIVING, which is its answer and not a desktop
    # calculation: a 5.1 routing plays a stereo album as 2.1 with the rears deliberately silent.
    try:
        tport.programme = {"playing": "2.1", "full": "5.1", "narrowed": True, "name": "2.0"}
    except Exception:
        pass
    g.U.tport = tport
    g.U.store_profiles = [APPLIANCE_PROFILE]
    if fresh:
        g.U.active_profile, g.U.profile_autoloaded = "", False
        # `_design_worker.corrections` is module state that outlives a test, and the picker never
        # adopts "over an unsaved design" -- so corrections left behind by an earlier test in this
        # process silently make the adopt path unreachable. That is the same vacuum-by-unreachable-
        # branch failure as the others in this file, arriving through test pollution instead.
        g._design_worker.corrections = {}
    else:
        g.U.active_profile, g.U.profile_autoloaded = DESKTOP_PROFILE, True


def test_rendering_every_tab_writes_nothing_to_the_appliance(monkeypatch):
    """Two full passes over every tab, with the appliance disagreeing on every shared field.

    Twice, because the first frame of a tab is where "adopt what the engine is playing so this view
    has something to show" runs -- and that adopt is what fell through to a hot-swap. A single
    frame can miss a write that only happens once state has been adopted.
    """
    fake = _install(monkeypatch)
    # The adopt path loads a profile that lives on the APPLIANCE, so this desktop may well not
    # have its files. Stubbed so the worker reaches the branch under test instead of failing at
    # the disk -- the question here is whether rendering writes, not whether loading works.
    #
    # The stub must PUBLISH the corrections the way the real one does, not merely return them:
    # `_camilla_worker` reads `_design_worker.corrections`, so a stub that only returned a value
    # left the engage path bailing with "design a correction, or select a saved profile first" --
    # which made the guard pass with the bug reintroduced. A stub that stops short of the branch
    # under test is the same as no test.
    # Patched where they LIVE, not on the `gui_imgui` facade: `_apply_profile`'s callers are in
    # `gui_workers` and read its binding, and `_populate_graphs` is called from there too.
    monkeypatch.setattr(gui_workers, "_apply_profile", _stub_apply_profile)
    monkeypatch.setattr(gui_workers, "_populate_graphs", lambda *a, **k: None)
    monkeypatch.setattr(gui_plots, "_populate_graphs", lambda *a, **k: None)

    saved = (g.U.hw, g.U.hw_host, g.U.remote_host, g.U.layout, g.U.layout_chosen, g.U.engine_hw,
             g.U.volume, g.U.makeup, g.U.active_profile, g.U.play_mode, g.U.n_channels,
             g.U.in_names, g.U.out_names, g.U.tport, g.U.store_profiles, g.U.profile_autoloaded)
    try:
        tabs = [(name, fn) for name, _icon, fn, _t in g._tab_defs()]
        assert len(tabs) >= 5, tabs
        for fresh in (True, False):
            state = "fresh launch against a playing appliance" if fresh else "stale local settings"
            _desktop_state(fresh=fresh)
            # Twice, because the first frame is where the adopt runs and the second is where its
            # consequences show. A single frame can miss a write that only happens after adopting.
            for _pass in range(2):
                for name, fn in tabs:
                    with _isolated_home([APPLIANCE_PROFILE]):
                        try:
                            _frame(fn)
                        except Exception as e:                  # noqa: BLE001 - name the tab
                            raise AssertionError(
                                f"the {name} tab died rendering ({state}): "
                                f"{type(e).__name__}: {e}") from e
                    assert not fake.writes, (
                        f"the {name} tab wrote to the appliance while merely rendering "
                        f"({state}): "
                        + "; ".join(f"POST {p} {b!r}"[:200] for p, b in fake.writes))
    finally:
        (g.U.hw, g.U.hw_host, g.U.remote_host, g.U.layout, g.U.layout_chosen, g.U.engine_hw,
         g.U.volume, g.U.makeup, g.U.active_profile, g.U.play_mode, g.U.n_channels,
         g.U.in_names, g.U.out_names, g.U.tport, g.U.store_profiles,
         g.U.profile_autoloaded) = saved


def test_the_guard_can_actually_see_a_write(monkeypatch):
    """The instrument must be shown to work, or the test above passes for the wrong reason.

    A guard that watches a seam nothing goes through is the same as no guard, and this whole branch
    exists because 325 tests were passing without running. So: perform the write the bug performed
    and confirm the recorder catches it.
    """
    fake = _install(monkeypatch)
    saved = g.U.remote_host
    try:
        g.U.remote_host = "appliance.test:8080"
        assert gui_core.RT() is fake, "the fake is not the runtime the GUI would use"
        gui_core.RT().set_volume(DESKTOP_VOLUME)
        assert fake.writes, "a real write went unrecorded, so the guard above proves nothing"
        assert any("volume" in p for p, _b in fake.writes), fake.writes
    finally:
        g.U.remote_host = saved


def test_a_fresh_desktop_ends_up_agreeing_with_the_appliance(monkeypatch):
    """After rendering, this desktop must hold the APPLIANCE's state -- and persist it.

    The other half of the ownership bug, and the one the user reported as *"I switch to the 5.1
    correction, then restart and the profile reverts to the 2.1 profile"* (2026-08-15). Not writing
    to the appliance is necessary and not sufficient: a desktop that keeps its own stale values in
    `settings.json` re-imposes them at the next launch, so the fault comes back on a timer.

    What is asserted here is what the design actually says, measured rather than assumed:

    * **The master fader ADOPTS.** The appliance persists it and has a physical knob on it, so its
      number is the truth and the slider is a view of it.
    * **The engaged profile ADOPTS.** The appliance is playing something; this desktop has loaded
      nothing. The engine's answer outranks an empty local selection.
    * **The speaker layout does NOT adopt, and must not.** `U.layout` is a DESIGN preference -- the
      layout the next correction will be designed for -- while what the appliance is *playing* is
      its own `programme` state, shown in the Transport heading. Conflating the two is exactly the
      "a field that is both is the bug" case in AGENTS.md, and an earlier draft of this test
      asserted the wrong thing here until the design was checked.
    * **The adopted values are what gets PERSISTED.** This is the anti-revert assertion: the next
      launch must start from the appliance's state, not fight it.
    """
    fake = _install(monkeypatch)
    # Patched where they LIVE, not on the `gui_imgui` facade: `_apply_profile`'s callers are in
    # `gui_workers` and read its binding, and `_populate_graphs` is called from there too.
    monkeypatch.setattr(gui_workers, "_apply_profile", _stub_apply_profile)
    monkeypatch.setattr(gui_workers, "_populate_graphs", lambda *a, **k: None)
    monkeypatch.setattr(gui_plots, "_populate_graphs", lambda *a, **k: None)

    saved = (g.U.hw, g.U.remote_host, g.U.layout, g.U.layout_chosen, g.U.volume, g.U.makeup,
             g.U.active_profile, g.U.play_mode, g.U.tport, g.U.store_profiles,
             g.U.profile_autoloaded)
    try:
        _desktop_state(fresh=True)
        tabs = [fn for _n, _i, fn, _t in g._tab_defs()]
        with _isolated_home([APPLIANCE_PROFILE]) as home:
            for _pass in range(2):
                for fn in tabs:
                    _frame(fn)

            assert g.U.volume == pytest.approx(APPLIANCE_VOLUME), (
                f"the fader shows {g.U.volume} dB while the appliance is at {APPLIANCE_VOLUME} dB")
            assert g.U.active_profile == APPLIANCE_PROFILE, (
                f"the desktop shows {g.U.active_profile!r} while the appliance plays "
                f"{APPLIANCE_PROFILE!r}")
            assert g.U.layout == DESKTOP_LAYOUT, (
                "the speaker layout is a design preference and must not be overwritten by what "
                "the appliance happens to be playing; the playing layout is reported separately")
            assert (g.U.tport.programme or {}).get("playing") == "2.1", \
                "the layout being PLAYED must come from the appliance's own programme state"

            # ...and the next launch must start from these, not from what this desktop arrived with.
            g._save_settings()
            with open(os.path.join(home, "settings.json"), encoding="utf-8") as fh:
                persisted = json.load(fh)
        assert persisted["volume"] == pytest.approx(APPLIANCE_VOLUME), (
            "the desktop persisted its own stale fader, so the next launch re-imposes it: "
            f"{persisted['volume']}")
        assert persisted["active_profile"] == APPLIANCE_PROFILE, (
            "the desktop persisted a profile the appliance is not playing, which is how "
            f"'restart and it reverts' happens: {persisted['active_profile']!r}")
    finally:
        (g.U.hw, g.U.remote_host, g.U.layout, g.U.layout_chosen, g.U.volume, g.U.makeup,
         g.U.active_profile, g.U.play_mode, g.U.tport, g.U.store_profiles,
         g.U.profile_autoloaded) = saved


def test_the_appliance_overlays_every_routing_derived_field_including_the_rate():
    """A playback request's routing-derived fields must all become the APPLIANCE's.

    `_overlay_current_routing` replaces the request's routing with the one configured on the
    appliance, and takes the devices, capture and channel counts from it. It did not take the
    RATE -- so `pb["hw"]` was the appliance's while `pb["fs"]` stayed the desktop's, and
    `LocalRuntime.start` uses `pb.fs` for the engine and for writing the LF drives.

    They agree at 48000 today, which is why nothing had noticed. A field that is both machines' is
    the bug whether or not the two currently differ (AGENTS.md, "Where state lives") -- it diverges
    silently the first time somebody changes one of them.
    """
    from corrector import hardware, remote
    from corrector.hardware import HardwareConfig, Send, Strip

    cfg = HardwareConfig(inputs=4, outputs=2, enabled=True, fs=96000, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1)])
    cfg.playback_device = "hw:Audio"

    with _isolated_home():
        assert hardware.save(cfg) == ""
        # A request carrying a DIFFERENT desktop's idea of every one of these.
        pb = {"fs": 44100, "n_channels": 6, "in_channels": 8, "hw": None,
              "output": "hw:SomeoneElses", "capture": "hw:Wrong"}
        remote._overlay_current_routing(pb)

    assert pb["n_channels"] == 2 and pb["in_channels"] == 4, pb
    assert pb["output"] == "hw:Audio", pb
    assert pb["fs"] == 96000, (
        f"the request still carries the desktop's rate ({pb['fs']}) while its routing is the "
        f"appliance's at {cfg.fs} -- the engine would be started at one and compiled for the other")
    assert (pb["hw"] or {}).get("fs") == 96000, "the overlaid routing is not the appliance's"
