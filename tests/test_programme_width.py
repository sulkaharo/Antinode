"""A routing built for 5.1 must not keep playing 5.1 sends when the programme turns into 2.0.

Reported 2026-08-15: *"we need a mechanism to dynamically switch between 5.1 and 2.1 routing. The
audio is now great with 5.1 but when playing a 2.0 signal, the front speakers try to route in the
center, which I think is causing issues."* Most decoders DERIVE a centre from stereo material, so
a front strip that sums `L + C(-3 dB)` is being fed `L + (L+R)` and the image collapses toward mono.

`srcformat.Tracker` decides WHEN the programme has changed width and is thoroughly tested in
isolation (`test_sync.py`) -- immediate to widen, slow to narrow, asymmetric on purpose. What was
untested is the CONSEQUENCE: whether the routing that results actually stops folding the centre in,
and whether it is still a working system afterwards. A policy that decides correctly and a config
that ignores it sound exactly like a policy that decides wrongly.

Two shapes are exercised because only one of them can show the bug. A DISCRETE 5.1 (each speaker on
its own source channel) never folds a centre into the fronts, so it cannot reproduce the report. The
arrangement that can is the one the user actually configured -- *"I also don't have a way to say the
centre speaker should be mixed to the front speakers"*, 2026-08-14 -- where the fronts carry a
deliberate centre send. A fixture that only used `layouts.to_hardware("5.1")` would pass while the
reported fault was fully present.
"""
from __future__ import annotations

import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import export, layouts, srcformat

FS = 48000

#: SMPTE order, which is what a 5.1 stream and an eARC extractor deliver.
FL, FR, C, LFE, RL, RR = range(6)
STEREO = {FL, FR}
FULL_51 = {FL, FR, C, LFE, RL, RR}


def _five_one_with_centre_mixed_into_the_fronts():
    """The user's own arrangement: no centre speaker, so the centre channel is summed into L and R.

    -3 dB per side is the conventional downmix coefficient. This is the routing that makes the
    reported fault possible, and the reason the discrete fixture alone would not have caught it.
    """
    from corrector.hardware import Send

    cfg = layouts.to_hardware("5.1", fs=FS)
    cfg.enabled = True
    by_out = {int(s.out): s for s in cfg.strips}
    for out, own in ((FL, FL), (FR, FR)):
        by_out[out].sends = [Send(input=own), Send(input=C, gain_db=-3.0)]
    # No centre speaker of its own once it has been folded in.
    cfg.strips = [s for s in cfg.strips if int(s.out) != C]
    cfg.outputs = len(cfg.strips)
    return cfg.normalise()


def _place_on_one_card(cfg) -> int:
    for i, st in enumerate(sorted(cfg.strips, key=lambda s: s.out)):
        st.device, st.device_channel = "Audio", i
    return len(cfg.strips)


def _compile(monkeypatch, cfg):
    monkeypatch.setattr(export, "_capture_channels", lambda dev, want: int(want))
    n = _place_on_one_card(cfg)
    return export.build_device_config(cfg, "Audio", {}, capture_device="hw:Loopback,1,1",
                                      out_channels=n)


def _sources_for(conf, dest: int) -> list:
    for m in conf["mixers"]["route"]["mapping"]:
        if int(m["dest"]) == dest:
            return [int(s["channel"]) for s in m["sources"]]
    return []


def test_a_stereo_programme_stops_the_centre_being_folded_into_the_fronts(monkeypatch):
    """The reported fault, asserted on the compiled mixer.

    With the full 5.1 playing, the fronts legitimately carry their own channel plus the centre. The
    moment the programme is stereo, the centre send must be gone -- otherwise the fronts receive
    `L + (L+R)`, which is the mono collapse the user heard.
    """
    full = _five_one_with_centre_mixed_into_the_fronts()
    assert C in _sources_for(_compile(monkeypatch, full), 0), \
        "the fixture is wrong: with 5.1 playing, the fronts should carry the centre"

    narrowed = _five_one_with_centre_mixed_into_the_fronts().for_active_inputs(STEREO)
    conf = _compile(monkeypatch, narrowed)
    for dest, own in ((0, FL), (1, FR)):
        srcs = _sources_for(conf, dest)
        assert C not in srcs, (
            f"front output {dest} still takes the centre channel on a stereo programme, so it is "
            f"fed L+(L+R) and the image collapses toward mono: sources {srcs}")
        assert srcs == [own], f"front output {dest} should carry only its own channel: {srcs}"


def test_a_narrowed_programme_still_drives_every_speaker_the_layout_has(monkeypatch):
    """Narrowed means fewer speakers DRIVEN, not fewer strips -- and the sub must survive.

    A 2.0 source on a bass-managed layout still has bass: the sub is DERIVED from the mains, so it
    goes on playing. Losing it here would be the silent half of this change, and "the subwoofer
    stopped when I put a stereo album on" is not a fault anyone would connect to a routing variant.
    """
    cfg = layouts.to_hardware("4.1", fs=FS)
    cfg.enabled = True
    narrowed = cfg.for_active_inputs(STEREO)

    assert len(narrowed.strips) == len(cfg.strips), \
        "narrowing removed a strip; a speaker with nothing for it is silent, not absent"
    sub = next(s for s in narrowed.strips if s.role == "sub")
    assert sub.sends, "the subwoofer lost its feed on a stereo programme, so the bass went with it"

    conf = _compile(monkeypatch, narrowed)
    sub_dest = next(int(s.device_channel) for s in narrowed.strips if s.role == "sub")
    assert _sources_for(conf, sub_dest), "the compiled config leaves the subwoofer silent"


def test_the_bass_sum_is_re_gained_for_the_mains_that_remain(monkeypatch):
    """Dropping sends without re-deriving the sub's gain trades one wrong level for another.

    Bass management sums by voltage, so the matrix carries -20*log10(n). Built for four mains and
    then fed by two, it is 6 dB shy -- which is a thin-sounding stereo album on a system that was
    fine with a film, and is exactly the kind of level error that gets blamed on the correction.
    """
    cfg = layouts.to_hardware("4.1", fs=FS)
    cfg.enabled = True
    wide = next(s for s in cfg.strips if s.role == "sub")
    assert len(wide.sends) == 4

    # NOT asserted here: that `wide`'s own per-send gain is voltage-correct. It is not --
    # `layouts.to_hardware` hardcodes -6.0 dB per main whatever the count, which is right for two
    # mains and 6.0 dB hot for four. That is a separate defect with its own box (B5a) and its own
    # need for ears, and asserting it here would either fail on a fault this test did not come to
    # find, or freeze the wrong number into the suite.
    # Narrowing to THREE mains as well as two, and the three-main case is the one that does the
    # work. -20*log10(2) is -6.02 dB, which no sane tolerance can tell apart from a hardcoded
    # -6.0 -- so a version that skipped the re-gain entirely passed the two-main case. Only a
    # width where the voltage sum differs materially (-9.54 dB for three) can see it.
    for active, n in ((STEREO, 2), ({FL, FR, C}, 3)):
        narrowed = cfg.for_active_inputs(active)
        sub = next(s for s in narrowed.strips if s.role == "sub")
        assert len(sub.sends) == n, f"the sub should sum the {n} mains that remain: {sub.sends}"
        want = -20.0 * math.log10(n)
        for send in sub.sends:
            assert send.gain_db == pytest.approx(want, abs=0.1), (
                f"with {n} mains playing the bass sum applies {send.gain_db:+.2f} dB per send; "
                f"voltage summing wants {want:+.2f} dB, so the sub is "
                f"{send.gain_db - want:+.1f} dB out")


def test_the_full_programme_routing_is_left_exactly_as_it_was(monkeypatch):
    """A 5.1 programme on a 5.1 routing must compile to the routing the user configured.

    The control. Without it, a variant builder that dropped every send would pass every assertion
    above -- the centre would certainly not be folded in.
    """
    cfg = _five_one_with_centre_mixed_into_the_fronts()
    same = _five_one_with_centre_mixed_into_the_fronts().for_active_inputs(FULL_51)
    a = _compile(monkeypatch, cfg)["mixers"]["route"]["mapping"]
    b = _compile(monkeypatch, same)["mixers"]["route"]["mapping"]
    assert a == b, "narrowing to the full set changed the routing"


def test_narrowing_never_mutates_the_configured_routing():
    """The variant is what PLAYS; the routing is what the user configured, and it must survive.

    If narrowing edited the stored config, a stereo album would permanently delete the surround
    sends and the next film would play in 2.0 with no way to tell why. `for_active_inputs`
    deep-copies for this reason; the guard is here because "never mutates self" is a docstring
    promise and one `st.sends.remove(...)` away from being false.
    """
    cfg = _five_one_with_centre_mixed_into_the_fronts()
    before = [[int(x.input) for x in s.sends] for s in sorted(cfg.strips, key=lambda s: s.out)]
    cfg.for_active_inputs(STEREO)
    after = [[int(x.input) for x in s.sends] for s in sorted(cfg.strips, key=lambda s: s.out)]
    assert before == after, "narrowing edited the configured routing instead of copying it"


def test_the_tracker_and_the_routing_agree_about_what_active_means():
    """The seam: whatever `Tracker` returns must be usable as `for_active_inputs`' argument.

    Both sides are tested separately and nothing checked that they speak the same language -- a set
    of input-channel indices. A tracker that returned, say, role names would leave every send
    dropped and the system silent, which no test of either half alone would notice.
    """
    tracker = srcformat.Tracker(6)
    quiet, loud = -100.0, -20.0

    active = tracker.update([loud, loud, quiet, quiet, quiet, quiet], now=0.0)
    assert active is not None and active == STEREO, active

    cfg = _five_one_with_centre_mixed_into_the_fronts()
    narrowed = cfg.for_active_inputs(active)
    fronts = [s for s in narrowed.strips if int(s.out) in (FL, FR)]
    assert all(s.sends for s in fronts), \
        "the tracker's answer left the fronts with nothing, so the two do not agree on units"
    assert all(C not in [int(x.input) for x in s.sends] for s in fronts)
