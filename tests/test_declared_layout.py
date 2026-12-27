"""F14: a source that DECLARES its layout must not have it inferred from levels.

An AC-3 stream carries its layout in `acmod`/`lfeon`, and `spdif-ac3` is the only thing in the
appliance that reads it. Everything downstream was guessing from channel levels, which is wrong in
exactly the case that matters -- a 5.1 mix whose surrounds are quiet reads as narrower, and the
routing is rebuilt underneath the listener.

Measured on the appliance 2026-09-19, and reported by ear as the audio flipping between front and
rear:

    22:09:43  engine starts, 8 channels
    22:09:46  programme is 5.0            <- decided 3 s in, from levels taken off a stream whose
    22:11:54  programme is 5.1               servo was stuck at 2026 against a target of 512
    22:11:58  watchdog: capture buffer stuck at 2026 ... restarting the engine
    22:12:01  watchdog: engine re-locked

Three audible reconfigurations, none of which needed to happen.
"""
import os
import tempfile

import pytest

from corrector import srcformat


def _hint(tmpdir, text):
    p = os.path.join(tmpdir, "layout")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)
    return p


def test_a_declared_count_becomes_the_active_input_set():
    with tempfile.TemporaryDirectory() as d:
        assert srcformat.declared_active(8, _hint(d, "6\n")) == {0, 1, 2, 3, 4, 5}
        assert srcformat.declared_active(8, _hint(d, "2\n")) == {0, 1}


def test_an_unreadable_or_absent_hint_falls_back_to_guessing_rather_than_inventing():
    """None means "go on inferring", which is never worse than where this started."""
    with tempfile.TemporaryDirectory() as d:
        assert srcformat.declared_active(8, os.path.join(d, "nope")) is None
        assert srcformat.declared_active(8, _hint(d, "")) is None
        assert srcformat.declared_active(8, _hint(d, "5.1")) is None
        assert srcformat.declared_active(8, _hint(d, "0\n")) is None
        # Wider than the routing has inputs: clamping would invent a layout neither side asked for.
        assert srcformat.declared_active(6, _hint(d, "8\n")) is None


def test_a_51_stream_with_silent_surrounds_stays_51():
    """THE bug. These are the measured levels from the 2026-09-06 dialogue scene.

    in3 LFE -84.3, in4 RL -80.8, in5 RR -84.3 -- all below SILENT_DBFS, so the level-based tracker
    narrows to {FL, FR, C} and the rear strips are dropped. With the stream's own declaration in
    hand there is nothing to narrow: the programme is 5.1 because the bitstream says so.
    """
    from corrector import remote_srcfmt as remote

    quiet_film = [-20.9, -21.3, -25.0, -84.3, -80.8, -84.3, -1000.0, -1000.0]

    # What the levels alone would conclude, so the assertion below is against a real alternative.
    tracker = srcformat.Tracker(8)
    tracker.update(quiet_film, 0.0)
    tracker.update(quiet_film, srcformat.NARROW_AFTER_S + 1.0)
    assert tracker.active == {0, 1, 2}, f"levels alone narrow to {tracker.active}"

    with tempfile.TemporaryDirectory() as d:
        seen = {}

        class _Cfg:
            enabled = True
            inputs = 8

            def input_role(self, i):
                return ["FL", "FR", "C", "LFE", "RL", "RR", None, None][i]

            def for_active_inputs(self, want):
                seen["want"] = set(want)
                return self

        class _Primary:
            def running(self):
                return True

        saved = {}
        mods = [(remote, "_input_levels", lambda: quiet_film),
                (remote, "_measuring", lambda: False)]
        for mod, name, fn in mods:
            saved[name] = getattr(mod, name)
            setattr(mod, name, fn)
        sv_want, sv_fmt, sv_act = (remote.STATE.want_playback, remote.STATE.format,
                                   remote.STATE.format_active)
        sv_primary, sv_reroute = remote.PLAY.primary, remote.PLAY.reroute
        from corrector import hardware as _hw, direct as _direct
        sv_load = _hw.load
        sv_path = srcformat.DECLARED_LAYOUT_PATH
        try:
            sv_owns_fn = _direct.owns_the_bus
            _direct.owns_the_bus = lambda: True
            remote.STATE.want_playback = True
            remote.STATE.format = None
            remote.STATE.format_active = None
            remote.PLAY.primary = _Primary()
            remote.PLAY.reroute = lambda cfg, *a, **k: ""
            _hw.load = lambda: _Cfg()
            srcformat.DECLARED_LAYOUT_PATH = _hint(d, "6\n")

            msg = remote._follow_programme_format()
            assert seen.get("want") == {0, 1, 2, 3, 4, 5}, (
                f"the declared 5.1 layout was not used: got {seen.get('want')}")
            assert "5.1" in msg, msg
        finally:
            _direct.owns_the_bus = sv_owns_fn
            srcformat.DECLARED_LAYOUT_PATH = sv_path
            _hw.load = sv_load
            remote.PLAY.primary, remote.PLAY.reroute = sv_primary, sv_reroute
            remote.STATE.want_playback, remote.STATE.format = sv_want, sv_fmt
            remote.STATE.format_active = sv_act
            for mod, name, _ in mods:
                setattr(mod, name, saved[name])


def test_the_hint_is_ignored_when_the_optical_input_is_not_what_is_playing():
    """AirPlay winning the bus does not inherit the television's channel layout."""
    import inspect
    from corrector import remote
    src = inspect.getsource(remote._follow_programme_format)
    assert "owns_the_bus()" in src, (
        "the declared layout must be gated on the optical input actually being the programme")
    assert src.index("declared_active") < src.index("_input_levels()"), (
        "the declaration must be checked BEFORE the levels: a declared layout must not be "
        "reachable only when the instrument it replaces is healthy")


def test_stereo_music_in_a_51_container_narrows_to_21_after_the_timer():
    """The declaration is a CEILING, not an answer.

    A television wrapping 2.0 music in a 5.1 AC-3 stream declares 5.1 HONESTLY -- the container
    really is six channels. Taking that as the answer meant the routing could never narrow, so the
    fronts kept a `C(-3 dB)` send for a programme with nothing in the centre, and the sub kept
    summing five silent inputs.

    Measured on the appliance 2026-09-20, playing 2.0 music, with the declared hint reading 6:

        FL -23.2   FR -22.0   C -94.6   LFE -1000.0   RL -95.3   RR -94.3

    25 dB below SILENT_DBFS on everything but the pair. The bitstream says how wide the container
    is; the levels say what is in it. Both are true, and they answer different questions.

    So the declaration seeds the tracker and caps it, and the levels narrow within it on the slow
    timer -- which also keeps the property the ceiling was introduced for: a quiet scene in a real
    5.1 film does not narrow, because NARROW_AFTER_S is ten minutes.
    """
    import time as _time
    from corrector import remote_srcfmt as remote, direct as _direct, hardware as _hw

    stereo_in_51 = [-23.2, -22.0, -94.6, -1000.0, -95.3, -94.3, -1000.0, -1000.0]
    seen = {}

    class _Cfg:
        enabled = True
        inputs = 8

        def input_role(self, i):
            return ["FL", "FR", "C", "LFE", "RL", "RR", None, None][i]

        def for_active_inputs(self, want):
            seen["want"] = set(want)
            return self

    class _Primary:
        def running(self):
            return True

    clock = {"t": 1000.0}
    sv = (remote._input_levels, remote._measuring, remote.STATE.want_playback,
          remote.STATE.format, remote.STATE.format_active, remote.STATE.format_declared,
          remote.PLAY.primary, remote.PLAY.reroute, _hw.load, _direct.owns_the_bus,
          srcformat.DECLARED_LAYOUT_PATH, _time.monotonic)
    with tempfile.TemporaryDirectory() as d:
        try:
            remote._input_levels = lambda: stereo_in_51
            remote._measuring = lambda: False
            remote.STATE.want_playback = True
            remote.STATE.format = None
            remote.STATE.format_active = None
            remote.STATE.format_declared = None
            remote.PLAY.primary = _Primary()
            remote.PLAY.reroute = lambda cfg, *a, **k: ""
            _hw.load = lambda: _Cfg()
            _direct.owns_the_bus = lambda: True
            srcformat.DECLARED_LAYOUT_PATH = _hint(d, "6\n")
            _time.monotonic = lambda: clock["t"]

            remote._follow_programme_format()
            assert seen.get("want") == {0, 1, 2, 3, 4, 5}, (
                f"a fresh 5.1 container must start at its declared width, not at what the levels "
                f"happen to show: {seen.get('want')}")

            # A quiet scene must NOT narrow: that is what the ten-minute timer is for.
            clock["t"] += srcformat.NARROW_AFTER_S - 60.0
            remote._follow_programme_format()
            assert seen["want"] == {0, 1, 2, 3, 4, 5}, (
                f"narrowed before the timer expired: {seen['want']}")

            # Past it, stereo music in a 5.1 container is a 2.1.
            clock["t"] += 120.0
            remote._follow_programme_format()
            assert seen["want"] == {0, 1}, (
                f"stereo music in a 5.1 container never narrowed: {seen['want']}")

            # And nothing may be routed that the container does not carry.
            srcformat.DECLARED_LAYOUT_PATH = _hint(d, "2\n")
            clock["t"] += 1.0
            remote._follow_programme_format()
            assert seen["want"] <= {0, 1}, f"widened past the declared ceiling: {seen['want']}"
        finally:
            (remote._input_levels, remote._measuring, remote.STATE.want_playback,
             remote.STATE.format, remote.STATE.format_active, remote.STATE.format_declared,
             remote.PLAY.primary, remote.PLAY.reroute, _hw.load, _direct.owns_the_bus,
             srcformat.DECLARED_LAYOUT_PATH, _time.monotonic) = sv


def test_a_programme_width_can_select_its_own_profile():
    """mode.json `width_profiles` maps a programme width to a profile, as the owner defines it.

    Asked for so film and music can have different realizations of the same Vocal clarity target:
    the 7-channel `parallel` design for 5.1, and a direct-FIR design once the routing has narrowed
    to the pair and the sub.

    Three properties, each of which has a bug behind it:

    * **The owner's selection is never overwritten.** `engaged.json` is their decision; this is a
      substitution for as long as the programme is this shape. Same rule `direct.profile_for`
      lives under, and the reason the appliance stopped fighting the desktop over profiles.
    * **A profile that is not in the store falls back LOUDLY.** Silent fallback here presents as
      "the music sounds different and nothing explains it".
    * **It is keyed on `srcformat.describe()`'s label**, the string the appliance already computes
      and logs, rather than a second vocabulary for the same fact.
    """
    from corrector import direct as _direct, store

    sv_load, sv_list = _direct.load, store.list_profiles
    try:
        store.list_profiles = lambda: ["7.1", "7.1 FIR for 2.1"]

        _direct.load = lambda: {}
        assert _direct.profile_for_width("2.0", "7.1") == "7.1", "no mapping must change nothing"

        _direct.load = lambda: {"width_profiles": {"2.0": "7.1 FIR for 2.1"}}
        assert _direct.profile_for_width("2.0", "7.1") == "7.1 FIR for 2.1"
        assert _direct.profile_for_width("5.1", "7.1") == "7.1", "an unmapped width is untouched"

        # A mapping naming a profile the store does not have falls back to the owner's choice.
        _direct.load = lambda: {"width_profiles": {"2.0": "not a real profile"}}
        assert _direct.profile_for_width("2.0", "7.1") == "7.1"
    finally:
        _direct.load, store.list_profiles = sv_load, sv_list


def test_the_width_rule_engages_before_the_mixer_is_narrowed():
    """Ordering, and it is the whole of the care in the wiring.

    `remote_play._play` rebuilds the chain from the STORED routing, so a profile engaged AFTER the
    narrowing would discard it -- the fronts would fold a centre back in for a stereo programme
    until `_FORMAT_REASSERT_S` noticed, thirty seconds later. Engaging first means the re-route
    lands on the new chain in the same tick, which is why `STATE.format_active` is cleared on a
    successful engage rather than left alone.
    """
    import inspect
    from corrector import remote_srcfmt
    src = inspect.getsource(remote_srcfmt._follow_programme_format)
    # The CALL, not a mention of it. This first matched bare "profile_for_width", which also
    # appears in the comment above the block -- so the guard passed with the code deliberately
    # reordered, because index() found the prose. CLAUDE.md's own warning, in the guard meant to
    # enforce it.
    # `wanted_profile(` since 2026-09-27: the width rule is one term of the composed answer now,
    # asked through the one owner (tests/test_profile_owner.py).
    assert src.index("wanted_profile(") < src.index("PLAY.reroute("), (
        "the profile must be engaged BEFORE the mixer re-route, or the narrowing is discarded")
    assert "STATE.format_active = None" in src, (
        "a successful engage must clear format_active so the narrowing is re-asserted at once")
    assert "_load_engaged" in src, (
        "the substitution must default to the OWNER's selection, not to whatever ran last")


def test_the_direct_target_level_cannot_be_set_below_one_chunk():
    """`target_level` is queued audio the DAC has not played -- 10.7 ms of the budget at chunk 256.

    It is overridable on the low-latency path because that is where the milliseconds are counted,
    but not below ONE CHUNK: CamillaDSP queues in chunks, so a servo aiming at less than a single
    write cannot help but underrun. The refusal is loud and falls back to the 2x convention.

    The three earlier attempts on this number (export._drift_stanza) all "changed nothing", and
    every one of them was chasing DROPS. This is a latency lever, which is why it is back.
    """
    from corrector import direct as _direct, feeder

    sv = _direct.load
    try:
        base = {"devices": {"chunksize": 1024, "target_level": 2048}}

        _direct.load = lambda: {"toslink_direct": True, "direct_chunksize": 512}
        assert _direct.overlay(dict(base, devices=dict(base["devices"])), feeder.TOSLINK_READ)["devices"]["target_level"] == 1024, \
            "without an override the 2x convention must stand"

        _direct.load = lambda: {"toslink_direct": True, "direct_chunksize": 512,
                                "direct_target_level": 768}
        assert _direct.overlay(dict(base, devices=dict(base["devices"])), feeder.TOSLINK_READ)["devices"]["target_level"] == 768

        # Below one chunk: refused, and the convention is used instead.
        _direct.load = lambda: {"toslink_direct": True, "direct_chunksize": 512,
                                "direct_target_level": 256}
        assert _direct.overlay(dict(base, devices=dict(base["devices"])), feeder.TOSLINK_READ)["devices"]["target_level"] == 1024, \
            "a target below one chunk must be refused, not applied"
    finally:
        _direct.load = sv


def test_a_width_substitution_is_never_remembered_across_a_restart():
    """An automatic action must not become the owner's setting through the back door.

    The width rule was careful not to write `engaged.json`. That was not enough: a reboot resumes
    from `last_playback.json`, and `_play` writes THAT on every call. Measured 2026-09-20 -- the
    rule swapped to '7.1 FIR for 2.1' on stereo music, the name was persisted, and after the next
    restart the appliance resumed the substitution while engaged.json still read '7.1' and the
    programme had widened back to 5.1. The engine was running a 2.1 correction on a 5.1 programme
    with nothing anywhere saying why.

    Two files hold "what to play" and only one of them is the owner's. Both have to be left alone.
    """
    import inspect
    from corrector import remote_play, remote_srcfmt

    assert "remember: bool = True" in inspect.signature(remote_play._play).__str__() or \
        "remember" in inspect.signature(remote_play._play).parameters, \
        "_play must be able to engage WITHOUT persisting"

    src = inspect.getsource(remote_srcfmt._follow_programme_format)
    assert "remember=False" in src, (
        "the width substitution must not be written to last_playback.json, or a restart resumes "
        "it as though the owner had chosen it")

    body = inspect.getsource(remote_play._play)
    assert "if remember:" in body, "_remember_playback must be conditional"
