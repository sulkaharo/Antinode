"""The Routing tab shows the appliance's routing, which keeps changing without this tab's help.

Reported: "Routing now still shows SL/SR as uncorrected" -- when the appliance had had those two
strips switched from `manual` to `corrected` several minutes earlier, and `conv_channels` on the
engine listed all seven. The tab had loaded the routing once and never looked again.

That is not a rare case. A measurement writes its level trims into the routing; another client can
edit it; a strip becomes `corrected` when it is finally measured. All of those happen while this
tab is open and none of them came from it.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector import gui_workers as W  # noqa: E402


class _Rec:
    def __init__(self):
        self.n = 0

    def __call__(self, fn):
        self.n += 1


def _reset(monkeypatch, *, hw, dirty=False, busy=False):
    import time
    rec = _Rec()
    monkeypatch.setattr(W, "_bg", rec)
    monkeypatch.setattr(W.U, "hw", hw, raising=False)
    monkeypatch.setattr(W.U, "hw_dirty", dirty, raising=False)
    monkeypatch.setattr(W.U, "busy", busy, raising=False)
    W._HW_SEEN.clear()
    if hw is not None:
        W._HW_SEEN["at"] = time.monotonic()   # as a real load would leave it
    return rec


def test_a_first_open_loads_it(monkeypatch):
    rec = _reset(monkeypatch, hw=None)
    W._hw_load()
    assert rec.n == 1


def test_it_does_not_refetch_on_every_frame(monkeypatch):
    """Three HTTP round trips against a Pi, sixty times a second, would be its own bug."""
    rec = _reset(monkeypatch, hw=object())
    for _ in range(200):
        W._hw_load()
    assert rec.n == 0, f"drawing 200 frames issued {rec.n} loads"


def test_it_re_reads_once_the_interval_has_passed(monkeypatch):
    """The fix: a change made on the appliance appears while you are still looking at the screen."""
    rec = _reset(monkeypatch, hw=object())
    W._hw_load()
    assert rec.n == 0, "it refetched immediately"
    W._HW_SEEN["at"] -= W.HW_REFRESH_S + 1.0        # pretend the interval elapsed
    W._hw_load()
    assert rec.n == 1, "the tab never re-read the appliance"


def test_unsaved_edits_are_never_overwritten(monkeypatch):
    """Re-reading under a dirty tab would throw the user's edits away."""
    rec = _reset(monkeypatch, hw=object(), dirty=True)
    W._HW_SEEN["at"] = 0.0                           # long overdue
    for _ in range(5):
        W._hw_load()
    assert rec.n == 0, "a refresh clobbered unsaved routing edits"


def test_nothing_is_issued_while_a_worker_is_already_running(monkeypatch):
    rec = _reset(monkeypatch, hw=None, busy=True)
    W._hw_load()
    W._hw_load(force=True)
    assert rec.n == 0


def test_a_seven_speaker_room_names_its_channels_from_the_routing():
    """"Correction UI didn't know how to name all the channels."

    It asked the named LAYOUT, and seven outputs plus a subwoofer is not one -- `layouts.infer`
    returns "custom", because the table goes from 5.1 straight to 7.1 and 7.1 means eight
    channels. The fallback then named only {0: L, 1: R, 2: Sub}, which is right for a 2.1 and on
    this room labelled output 2 "Sub" when 2 is the REAR LEFT and the subwoofer is output 4.
    """
    from corrector import gui_util
    from corrector.hardware import HardwareConfig, Send, Strip

    names = ["FL", "FR", "RL", "RR", "SUB", "SL", "SR"]
    cfg = HardwareConfig(
        inputs=6, outputs=7,
        strips=[Strip(out=i, name=n, role=("sub" if n == "SUB" else "main"),
                      sends=[Send(input=min(i, 5))])
                for i, n in enumerate(names)])
    import corrector.gui_core as core
    real = core.engine_routing
    try:
        core.engine_routing = lambda cached_ok=False: cfg
        got = [gui_util._channel_name(i) for i in range(7)]
        assert got == names, got
        assert gui_util._channel_name(2) != "Sub", (
            "the rear left was labelled as the subwoofer")
        assert gui_util._group_label([0, 1]) == "FL+FR"
    finally:
        core.engine_routing = real


def test_naming_still_works_with_no_routing_at_all():
    """A layout, then a last-resort number -- never a wrong name."""
    from corrector import gui_util
    import corrector.gui_core as core
    real = core.engine_routing
    try:
        core.engine_routing = lambda cached_ok=False: None
        assert gui_util._channel_name(9) == "9"
    finally:
        core.engine_routing = real


def test_a_routing_set_from_outside_the_loader_is_not_replaced_on_the_next_frame():
    """`U.hw` can be assigned directly -- by a test, or by any caller -- and a frame must not undo it.

    With no load timestamp recorded, "stale" was computed against 0.0, which reads as infinitely
    stale, so the very next frame fetched this machine's real routing over the top. It surfaced as
    `test_routing_view_renders_a_default_config` counting nine strips where it set two: 4 inputs
    and 5 outputs, which is the Mac's own `hardware.json`. Passed alone, failed in the suite --
    the signature of a frame mutating state somebody else owns.
    """
    import time
    rec = _Rec()
    monkey = None
    from corrector import gui_workers as W
    real_bg, real_hw, real_dirty, real_busy = W._bg, W.U.hw, W.U.hw_dirty, W.U.busy
    try:
        W._bg = rec
        W.U.hw, W.U.hw_dirty, W.U.busy = object(), False, False
        W._HW_SEEN.clear()                      # as a direct assignment leaves it
        for _ in range(30):
            W._hw_load()
        assert rec.n == 0, "a frame replaced a routing this tab did not load"
        # ...and it still refreshes once the interval genuinely elapses.
        W._HW_SEEN["at"] = time.monotonic() - (W.HW_REFRESH_S + 1.0)
        W._hw_load()
        assert rec.n == 1
    finally:
        W._bg, W.U.hw, W.U.hw_dirty, W.U.busy = real_bg, real_hw, real_dirty, real_busy
        W._HW_SEEN.clear()
