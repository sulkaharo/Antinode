"""The engine runs the profile the rules choose, and the rules do not fight over it.

Two rules pick the engine's profile. `direct.profile_for` substitutes a low-latency design while the
optical input owns the bus. `width_profiles` (mode.json) picks one per programme width. Each used to
keep its own belief about what the engine was running, and each restarted the engine when its belief
disagreed with its own half of the answer.

Measured on the appliance 2026-09-27, playing stereo music in analog direct:

    08:59:49  programme is 2.0 (inputs FL, FR); profile -> '7.1 FIR for 2.1'
    08:59:51  direct mode engaged -- the HDMI extractor on the ADC
              (engine capture hw:sndrpihifiberry -> hw:sndrpihifiberry)

The capture did not change. The direct-mode follower saw the width rule's profile, wanted the
owner's, and restarted the engine on it. The width rule's own memo still said it had engaged the FIR,
so it never tried again: fifteen minutes on the wrong correction, with a log saying the right one was
engaged.

Every existing guard around these two rules read the SOURCE (is the call before the re-route, does
the text say `remember=False`) and every one of them passed through that. This one ticks both
followers together, the way the arbiter does, and asserts two things about the RESULT:

* **the profile it settles on** is the one this table says, for each source and programme width;
* **once settled, nothing restarts the engine.** A fight between two owners shows up as plays that
  continue after the answer has stopped changing.

The expected column is written out here rather than computed by the code under test, so the table is
the specification. The precedence is the owner's standing priority, lip sync first: the latency
substitution beats the width rule, and the width rule beats the owner's selection.
"""
import json
import os

import pytest

OWNER = "7.1"
FIR = "7.1 FIR for 2.1"
LOWLAT = "7.1 low latency"

STEREO = [-23.2, -22.0, -94.6, -1000.0, -95.3, -94.3, -1000.0, -1000.0]
FILM = [-20.9, -21.3, -25.0, -30.0, -28.0, -29.0, -1000.0, -1000.0]

#: (case, mode.json, source on the bus, programme levels, profile the engine must settle on)
MATRIX = [
    ("analog direct, stereo music", dict(analog_direct=True, toslink_direct=True),
     "analog", STEREO, FIR),
    ("analog direct, 5.1 film", dict(analog_direct=True, toslink_direct=True),
     "analog", FILM, OWNER),
    ("AirPlay, stereo music", dict(toslink_direct=True, toslink_profile=LOWLAT),
     "airplay", STEREO, FIR),
    ("optical direct, 5.1 film", dict(toslink_direct=True, toslink_profile=LOWLAT),
     "toslink", FILM, LOWLAT),
    ("optical direct, stereo -- lip sync beats the width rule",
     dict(toslink_direct=True, toslink_profile=LOWLAT), "toslink", STEREO, LOWLAT),
]


@pytest.fixture
def appliance(tmp_path, monkeypatch):
    """Both followers wired to a fake engine that records what it was asked to play.

    The fake `_play` does exactly the bookkeeping the real one does on a successful start -- the
    profile it played becomes `direct_profile` and `running_profile`, and the format belief is
    forgotten because the mixer is rebuilt -- and nothing else. Everything the followers decide is
    real code.
    """
    import time as _time
    from corrector import (direct, feeder, hardware, remote_play, remote_profiles, remote_srcfmt,
                           srcformat, store)
    from corrector.service_state import STATE

    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    with open(os.path.join(str(tmp_path), "last_playback.json"), "w", encoding="utf-8") as fh:
        json.dump({"mode": "corrected", "profile": OWNER}, fh)
    monkeypatch.setattr(store, "list_profiles", lambda: [OWNER, FIR, LOWLAT])
    monkeypatch.setattr(remote_profiles, "_load_engaged", lambda: {"profile": OWNER})

    plays = []

    def _play(profile, output="", remember=True):
        plays.append(profile)
        STATE.direct_profile = profile
        STATE.running_profile = profile
        STATE.forget_format()
        return {"running": "yes", "error": ""}

    monkeypatch.setattr(remote_play, "_play", _play)
    monkeypatch.setattr(remote_play, "_routing_ready", lambda: "")
    monkeypatch.setattr(remote_play, "_output", lambda requested="": "hw:sndrpihifiberry")
    monkeypatch.setattr(remote_play, "_measuring", lambda: False)
    monkeypatch.setattr(remote_srcfmt, "_measuring", lambda: False)
    monkeypatch.setattr(remote_play.PLAY.primary, "running", lambda: True)
    monkeypatch.setattr(remote_srcfmt.PLAY, "reroute", lambda cfg, *a, **k: "")
    # No declaration: the levels decide, which is what analog direct does after this change and
    # what every non-optical source always did. The declared ceiling has its own tests.
    monkeypatch.setattr(srcformat, "DECLARED_LAYOUT_PATH", str(tmp_path / "no-such-layout"))

    class _Cfg:
        enabled = True
        inputs = 8
        playback_device = "hw:sndrpihifiberry"
        capture_device = "hw:Loopback,1,1"

        def input_role(self, i):
            return ["FL", "FR", "C", "LFE", "RL", "RR", None, None][i]

        def for_active_inputs(self, want):
            return self

    monkeypatch.setattr(hardware, "load", lambda: _Cfg())

    # The engine's capture never moves in these cases: what is under test is the profile.
    capture = "hw:sndrpihifiberry"
    monkeypatch.setattr(direct, "engine_capture", lambda cap: capture)
    monkeypatch.setattr(direct, "analog_device", lambda: "hw:sndrpihifiberry")
    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_READ)

    clock = {"t": 10_000.0}
    monkeypatch.setattr(_time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(remote_play, "_DIRECT_AT", 0.0)

    for k, v in dict(want_playback=True, capture="hw:Loopback,1,1", direct_capture=capture,
                     direct_profile=OWNER, direct_profile_base=OWNER, running_profile=OWNER,
                     programme_label="", format=None, format_active=None,
                     format_declared=None).items():
        monkeypatch.setattr(STATE, k, v)

    def configure(mode, source, levels):
        # The appliance's own mapping, as its mode.json has it.
        direct.save(width_profiles={"2.0": FIR, "2.1": FIR}, **mode)
        dev = {"analog": "hw:sndrpihifiberry", "toslink": feeder.TOSLINK_READ,
               "airplay": feeder.AIRPLAY_READ}[source]
        monkeypatch.setattr(direct, "_live_source_device", lambda: dev)
        monkeypatch.setattr(remote_srcfmt, "_input_levels", lambda: levels)

    def tick():
        # The arbiter's order (remote.py `run`): the direct-mode follower, then the format one.
        # Twenty seconds a tick, so the direct follower's five-second restart floor never hides a
        # restart it would otherwise make.
        clock["t"] += 20.0
        remote_play._follow_direct_mode()
        remote_srcfmt._follow_programme_format()

    return configure, tick, plays, STATE


@pytest.mark.parametrize("case,mode,source,levels,settled", MATRIX, ids=[m[0] for m in MATRIX])
def test_the_engine_settles_on_the_profile_the_rules_choose(appliance, case, mode, source, levels,
                                                            settled):
    configure, tick, plays, STATE = appliance
    configure(mode, source, levels)

    for _ in range(6):
        tick()
    assert STATE.running_profile == settled, (
        f"{case}: the engine runs {STATE.running_profile!r}, the rules choose {settled!r}. "
        f"Plays, in order: {plays}")

    before = list(plays)
    for _ in range(6):
        tick()
    assert plays == before, (
        f"{case}: the engine kept being restarted after the answer stopped changing -- two rules "
        f"are fighting over the profile. Plays after settling: {plays[len(before):]}")


def test_the_choice_follows_the_programme_back_to_the_owners_profile(appliance):
    """Narrowing is only half of it. When the film comes back, the owner's selection must too."""
    configure, tick, plays, STATE = appliance
    configure(dict(analog_direct=True, toslink_direct=True), "analog", STEREO)
    for _ in range(4):
        tick()
    assert STATE.running_profile == FIR, plays

    configure(dict(analog_direct=True, toslink_direct=True), "analog", FILM)
    for _ in range(4):
        tick()
    assert STATE.running_profile == OWNER, (
        f"the programme widened to 5.1 and the engine stayed on {STATE.running_profile!r}: {plays}")
