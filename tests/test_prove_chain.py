"""The chain proof must fail on a broken chain, and must not fail on a quiet one.

`provechain.checks` is the paragraph in AGENTS.md section 4 turned into a command: source, tee,
every engine, every card, judged from one `/agent/snapshot`. The failures it exists for all share a
shape -- every component reports success and the system is broken between them -- so the judgement
is made by comparing the ROUTING's intent against the ENGINE's artefact, never by asking one of
them about itself.

The second half of the title is the harder half. Half the traps in this project are quiet
instruments read as evidence: `avail_max` is a high-water mark, `snd_pcm_recover`'s silent flag
heals an xrun and tells nobody, and an output reading -100 dBFS with nothing playing is correct.
A checker that called silence FAIL would cry wolf every time the user paused; one that called it
PASS would report a dead system as healthy. So "cannot tell" is a third verdict, and these tests
pin it down as firmly as the other two.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector.provechain import FAIL, PASS, UNKNOWN, checks


def _snapshot(*, conv=(0, 1), running=True, problems=(), plan_problems=(),
              capture_rms=(-20.0, -20.0), peaks=None, engine_problems=(),
              running_profile="2.0 room", wanted_profile="2.0 room"):
    """A healthy 2.0 on one card, with one aspect replaceable per test."""
    if peaks is None:
        peaks = {"0": -12.0, "1": -12.0}
    return {
        "playing": {"running_profile": running_profile, "wanted_profile": wanted_profile,
                    "running_why": ""},
        "programme": {"name": "2.0"},
        "routing": {"enabled": True, "inputs": 2, "outputs": 2, "strips": [
            {"out": 0, "name": "FL", "role": "main", "source": "corrected",
             "device": "hw:Audio", "device_channel": 0, "muted": False, "sends": [0]},
            {"out": 1, "name": "FR", "role": "main", "source": "corrected",
             "device": "hw:Audio", "device_channel": 1, "muted": False, "sends": [1]},
        ]},
        "plan": {"fs": 48000, "links": [], "problems": list(plan_problems), "notes": []},
        "engines": {"hw:Audio": {
            "running": running,
            "conv_channels": list(conv),
            "problems": list(engine_problems),
        }},
        "live": {"levels": {"capture_rms": list(capture_rms),
                            "playback_peak_by_out": dict(peaks)}},
    }


def _state(report, needle: str) -> str:
    for c in report.checks:
        if needle in c.name:
            return c.state
    raise AssertionError(f"no check matching {needle!r} in {[c.name for c in report.checks]}")


def test_a_healthy_chain_passes():
    """The baseline. Without it every FAIL below could be a checker that always fails."""
    r = checks(_snapshot())
    assert r.ok, r.lines()
    assert all(c.state == PASS for c in r.checks), r.lines()


def test_a_speaker_playing_uncorrected_is_a_failure():
    """The failure that has shipped three times and is silent every time.

    A secondary engine built with no Conv filters, so a subwoofer ran uncorrected for a session;
    a routing follow that dropped every Conv; a routing change carrying the measurement
    excitation's sends. Playback continued in all three and nothing anywhere said so.
    """
    r = checks(_snapshot(conv=(0,)))
    assert not r.ok
    assert _state(r, "every corrected speaker") == FAIL
    assert any("UNCORRECTED" in c.detail for c in r.checks), r.lines()


def test_the_intent_comes_from_the_routing_not_from_the_engine():
    """Asking the engine what it corrects and checking it corrects that proves nothing.

    Here the engine convolves a channel the routing does not ask for -- odd, but not a fault of
    the kind this checks. What matters is that nothing the ROUTING asked for is missing, so the
    comparison must be one-directional and anchored on the routing.
    """
    r = checks(_snapshot(conv=(0, 1, 7)))
    assert _state(r, "every corrected speaker") == PASS, r.lines()


def test_a_muted_or_manual_strip_is_not_expected_to_be_corrected():
    """Otherwise the proof fails on perfectly ordinary configurations.

    A muted speaker and a manual-EQ strip are both legitimate, and a tactile output must NEVER be
    corrected -- it was never measured and nothing about the room applies to it.
    """
    snap = _snapshot(conv=(0,))
    snap["routing"]["strips"][1]["muted"] = True
    assert checks(snap).ok, checks(snap).lines()

    snap = _snapshot(conv=(0,))
    snap["routing"]["strips"][1]["source"] = "manual"
    assert checks(snap).ok

    snap = _snapshot(conv=(0,))
    snap["routing"]["strips"][1]["role"] = "tactile"
    assert checks(snap).ok


def test_an_engine_that_is_not_running_is_a_failure():
    r = checks(_snapshot(running=False))
    assert not r.ok and _state(r, "engine running") == FAIL


def test_a_config_the_choke_point_would_refuse_is_a_failure():
    r = checks(_snapshot(engine_problems=["mixer 'route' maps output 4, but it declares 2"]))
    assert not r.ok and _state(r, "config would be accepted") == FAIL


def test_a_path_that_disagrees_with_the_plan_is_a_failure():
    """The subwoofer that played an empty cable for a session: every component reported success."""
    r = checks(_snapshot(plan_problems=["fan-out 1 is 44100 Hz, the engine expects 48000"]))
    assert not r.ok and _state(r, "signal path") == FAIL


def test_silence_is_not_a_failure_and_is_not_a_pass_either():
    """The verdict that keeps this usable.

    With nothing playing, an output at -100 dBFS is correct. Calling that FAIL would make the tool
    cry wolf every time the music is paused -- which is most of the time an agent runs it -- and
    calling it PASS would report a dead system as healthy.
    """
    r = checks(_snapshot(capture_rms=(-102.0, -103.0)))
    assert r.ok, "a paused system is not a broken system"
    assert _state(r, "programme present") == UNKNOWN
    assert not any(c.name.startswith("every driven output") for c in r.checks), \
        "the output checks must not be attempted when nothing can be concluded from them"


def test_a_silent_output_WITH_programme_playing_is_a_failure():
    """The other side of it: with signal on the input, a driven speaker must be making sound.

    This is the half that catches a dead second card -- the case where `CAM.running()` answered for
    the primary engine only and the API reported `corrected` while the sub was silent.
    """
    r = checks(_snapshot(peaks={"0": -12.0, "1": -140.0}))
    assert not r.ok
    assert _state(r, "every driven output") == FAIL
    assert any("1" in c.detail for c in r.checks if c.name.startswith("every driven"))


def test_an_output_the_routing_does_not_drive_may_be_silent():
    """A card is opened at ITS width, so unused channels are silent on purpose."""
    r = checks(_snapshot(peaks={"0": -12.0, "1": -12.0, "2": -140.0, "3": -140.0}))
    assert r.ok, r.lines()


def test_an_unreachable_appliance_fails_rather_than_passing_vacuously():
    """An empty or erroring snapshot must not read as a healthy system.

    The most dangerous outcome for a proof tool is a green light when it learned nothing, which is
    the same failure as a test file that runs no tests.
    """
    assert not checks({"engines": {"error": "connection refused"}}).ok
    assert not checks({"engines": {}}).ok
    assert not checks({}).ok


def _appliance_snapshot(*, route, peaks):
    """The reference appliance's real shape: 5 logical outputs, sub on logical 4 / hardware 3.

    The rears sit on hardware 4 and 5, so logical and hardware numbering DISAGREE for three of the
    five outputs. That disagreement is the whole point of this fixture -- a synthetic 2.0 where the
    two numberings happen to match cannot catch the bug below.
    """
    def strip(out, name, role, devch):
        return {"out": out, "name": name, "role": role, "source": "corrected",
                "device": "hw:Card", "device_channel": devch, "muted": False, "sends": [0]}
    return {
        "routing": {"enabled": True, "inputs": 2, "outputs": 5, "strips": [
            strip(0, "FL", "main", 0), strip(1, "FR", "main", 1),
            strip(2, "RL", "main", 4), strip(3, "RR", "main", 5),
            strip(4, "SUB", "sub", 3),
        ]},
        "plan": {"fs": 48000, "links": [], "problems": [], "notes": []},
        "engines": {"hw:Card": {"running": True, "conv_channels": [0, 1, 3, 4, 5],
                                "problems": [], "route": route}},
        "live": {"levels": {"capture_rms": [-20.0, -20.0],
                            "playback_peak_by_out": dict(peaks)}},
    }


def test_a_narrowed_programme_does_not_read_as_broken_speakers():
    """A stereo album on a 5.1 routing plays as 2.1, and its idle rears are not a fault.

    `for_active_inputs` drops the sends to the rears when the programme is 2.0, and the STORED
    routing still lists them because the user's routing has to survive the film ending. Judging
    against the stored routing therefore reported CHAIN BROKEN every time music played -- observed
    on the appliance, 2026-08-30 -- and **an instrument that cries wolf during normal operation is
    one people stop reading.**

    The question the prover asks now is the narrow one the engine can answer: does the RUNNING
    mixer feed this output? An empty source list means silent on purpose.
    """
    r = checks(_appliance_snapshot(
        route=[{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
               {"out": 3, "from": [[0, -6.0], [1, -6.0]]},     # the sub, on hardware 3
               {"out": 4, "from": []}, {"out": 5, "from": []}],  # rears: narrowed away
        peaks={"0": -12.0, "1": -12.0, "2": -1000.0, "3": -1000.0, "4": -30.0}))
    assert r.ok, r.lines()


def test_the_silent_output_check_compares_logical_outputs_not_device_channels():
    """`playback_peak_by_out` is keyed by LOGICAL output; the routing's channels are HARDWARE.

    Comparing them reported the right rear as a broken output because the SUB's hardware number (3)
    was in the driven set — while the sub itself, logical 4, was never checked at all. Both halves
    are wrong and the second is worse: the one output that genuinely can fail silently was the one
    exempt from the test.

    Same logical-versus-hardware confusion that put a modal decay filter on an unrouted rear
    earlier the same day. `HardwareConfig.remapped_for_device` owns that mapping precisely so this
    stops being rediscovered.
    """
    # Every output driven, and the SUB (logical 4) dead. That must fail, and name 4.
    r = checks(_appliance_snapshot(
        route=[{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
               {"out": 3, "from": [[0, -6.0]]},
               {"out": 4, "from": [[0, 0.0]]}, {"out": 5, "from": [[1, 0.0]]}],
        peaks={"0": -12.0, "1": -12.0, "2": -12.0, "3": -12.0, "4": -1000.0}))
    assert not r.ok, "a dead subwoofer with everything driven must fail"
    detail = next(c.detail for c in r.checks if c.name.startswith("every driven"))
    assert "4" in detail, f"the failure must name the SUB, logical output 4: {detail!r}"


def test_a_subwoofer_quiet_for_one_sample_is_not_a_dead_speaker():
    """A band-limited output judged by a full-range threshold reads as broken on quiet bass.

    Watched live on 2026-08-30 with music playing: mains at -44 dBFS while the sub swung between
    -105 and -69 as bass came and went. `OUTPUT_DBFS` is a flat -90, so `prove-chain` said CHAIN
    BROKEN during ordinary listening. **An instrument that fails during normal operation stops
    being read** -- the same reason the narrowed-programme false positive was worth fixing, and
    AGENTS.md already carries the principle: a band-limited output is never judged by a full-range
    measure.
    """
    quiet_sub = _appliance_snapshot(
        route=[{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
               {"out": 3, "from": [[0, -6.0]]},
               {"out": 4, "from": [[0, 0.0]]}, {"out": 5, "from": [[1, 0.0]]}],
        peaks={"0": -12.0, "1": -12.0, "2": -12.0, "3": -12.0, "4": -1000.0})
    loud_sub = _appliance_snapshot(
        route=quiet_sub["engines"]["hw:Card"]["route"],
        peaks={"0": -12.0, "1": -12.0, "2": -12.0, "3": -12.0, "4": -30.0})

    assert not checks(quiet_sub).ok, "precondition: one sample alone still fails"
    assert checks(quiet_sub, loud_sub).ok, (
        "a sub that is producing a second later was reported as a dead speaker")


def test_a_genuinely_dead_output_is_still_a_failure():
    """The other half, and the reason this is two samples rather than a looser threshold.

    A passage with no bass cannot be silent a second later. An unplugged speaker is. Loosening
    `OUTPUT_DBFS` would have let the second case through, which is the one the check exists for.
    """
    route = [{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
             {"out": 3, "from": [[0, -6.0]]},
             {"out": 4, "from": [[0, 0.0]]}, {"out": 5, "from": [[1, 0.0]]}]
    dead = {"0": -12.0, "1": -12.0, "2": -12.0, "3": -12.0, "4": -1000.0}
    r = checks(_appliance_snapshot(route=route, peaks=dead),
               _appliance_snapshot(route=route, peaks=dead))
    assert not r.ok, "an output silent in BOTH samples must still fail"
    assert "4" in next(c.detail for c in r.checks if c.name.startswith("every driven"))


def test_a_manual_strip_is_reported_even_though_it_is_not_a_failure():
    """"The chain is OK" must not quietly mean "and two of your speakers play flat".

    `manual` is a legitimate, deliberate state -- the strip's own crossover applies and no room
    correction does -- and it is the only honest setting for a speaker that has never been
    measured. The check above deliberately does not fail on it. But it counts only channels that
    PROMISED a correction, so a strip moved to `manual` vanishes from the report entirely.

    Found on 2026-09-06: a side-surround pair was added, the appliance rightly refused to start
    until they were marked `manual` (its own guard, doing its job), and from that moment nothing
    mentioned them again. `----`, not PASS or FAIL: a state to know about, not a verdict.
    """
    snap = _snapshot(conv=(0,))
    snap["routing"]["strips"][1]["source"] = "manual"
    report = checks(snap)
    assert report.ok, "a manual strip is not a fault"
    assert _state(report, "uncorrected speakers") == UNKNOWN
    line = next(c for c in report.checks if "uncorrected speakers" in c.name)
    assert "1" in line.detail, f"it must name the channel; got {line.detail!r}"


def test_nothing_is_said_about_uncorrected_speakers_when_there_are_none():
    """A line that always appears is a line nobody reads."""
    report = checks(_snapshot())
    assert not any("uncorrected speakers" in c.name for c in report.checks)


def test_a_muted_manual_strip_is_not_reported_as_playing_flat():
    """It is not playing at all, so saying it plays uncorrected would be false."""
    snap = _snapshot(conv=(0,))
    snap["routing"]["strips"][1]["source"] = "manual"
    snap["routing"]["strips"][1]["mute"] = True
    assert not any("uncorrected speakers" in c.name for c in checks(snap).checks)


def _with_capture(cap):
    """A healthy 2.0 whose engine also reports what is writing the cable it captures."""
    snap = _snapshot()
    snap["engines"]["hw:Audio"]["capture"] = cap
    return snap


def test_an_engine_reading_a_cable_nobody_writes_is_a_failure():
    """The hour of silence on 2026-09-06 that every other check called healthy.

    `tee.env` was pinned to 2 channels against the engine's 8, so antinode-tee failed to open that
    fan-out about twice a second and the engine read an empty cable -- while it was RUNNING, its
    config was valid, its filters were loaded and the tee reported matched cable clocks. Nothing on
    either side is shaped to notice a cable with a reader and no writer.
    """
    r = checks(_with_capture(
        {"device": "hw:Loopback,1,1", "channels": 8, "rate": 48000, "fed": False}))
    bad = [c for c in r.checks if c.state == FAIL]
    assert bad, "an engine reading a cable with no writer was not reported at all"
    assert any("hw:Loopback,1,1" in c.detail for c in bad), [c.detail for c in bad]
    assert not r.ok


def test_the_empty_cable_is_caught_while_the_appliance_is_IDLE():
    """Every other check here goes UNKNOWN with nothing playing. This one must not.

    The tee copies its fan-outs continuously, silence included, so a fan-out with no writer is a
    fault at any hour -- and the fault it catches is one that lasted an hour precisely because
    nobody was playing anything at the moment it started.
    """
    snap = _with_capture({"device": "hw:Loopback,1,1", "channels": 8, "rate": 48000, "fed": False})
    snap["live"]["levels"]["capture_rms"] = [-1000.0, -1000.0]
    r = checks(snap)
    assert _state(r, "writing the cable") == FAIL
    assert not r.ok


def test_a_fed_cable_raises_no_complaint():
    r = checks(_with_capture(
        {"device": "hw:Loopback,1,1", "channels": 8, "rate": 48000, "fed": True}))
    assert r.ok, r.lines()


def test_the_question_is_skipped_when_it_does_not_apply():
    """A hardware capture has no far end to ask about; `None` must not read as a fault."""
    r = checks(_with_capture(
        {"device": "hw:sndrpihifiberry,0", "channels": 8, "rate": 48000, "fed": None}))
    assert r.ok, r.lines()


def _sub_snapshot(*, sub_peak, capture, mains_peak=-12.0):
    """A 2.1: two mains and a SUB, with the sub's peak and the programme level set per test."""
    snap = _snapshot(conv=(0, 1, 2), peaks={"0": mains_peak, "1": mains_peak,
                                            "2": sub_peak})
    snap["routing"]["strips"].append(
        {"out": 2, "name": "SUB", "role": "sub", "source": "corrected",
         "device": "hw:Audio", "device_channel": 2, "muted": False, "sends": [0, 1]})
    snap["engines"]["hw:Audio"]["route"] = [
        {"out": 0, "from": [[0, 0.0, False]]},
        {"out": 1, "from": [[1, 0.0, False]]},
        {"out": 2, "from": [[0, -6.0, False], [1, -6.0, False]]}]
    snap["live"]["levels"]["capture_rms"] = [capture, capture]
    return snap


def test_a_quiet_passage_does_not_call_a_subwoofer_dead():
    """The false positive. Measured on the appliance: a healthy sub reading -96 dBFS.

    Its passband is a small fraction of the programme's bandwidth, so its peak sits far below a
    full-range channel's at all times. A -30 dBFS burst in its own 30-70 Hz band came out at -45,
    only 7 dB more loss than a main -- the speaker was fine and the instrument said CHAIN BROKEN.
    """
    quiet = _sub_snapshot(sub_peak=-96.0, capture=-60.0)
    r = checks(quiet, [quiet, quiet, quiet])
    assert _state(r, "every driven output") == PASS, r.lines()
    assert _state(r, "nothing to play") == UNKNOWN
    assert r.ok, "a bass-free passage was reported as a broken chain"


def test_a_dead_subwoofer_under_a_LOUD_programme_still_fails():
    """The thing this check exists for. Loosening the threshold would have lost it."""
    loud = _sub_snapshot(sub_peak=-120.0, capture=-20.0)
    r = checks(loud, [loud, loud, loud])
    assert _state(r, "every driven output") == FAIL, r.lines()
    assert not r.ok


def test_one_loud_sample_in_the_window_is_enough_to_pass():
    """Film bass is bursty: the sub only has to prove itself once across the window."""
    quiet = _sub_snapshot(sub_peak=-96.0, capture=-20.0)
    loud = _sub_snapshot(sub_peak=-40.0, capture=-20.0)
    r = checks(quiet, [quiet, loud, quiet])
    assert _state(r, "every driven output") == PASS, r.lines()
    assert r.ok


def test_a_full_range_output_silent_under_a_LOUD_input_still_fails():
    """The benefit of the doubt is about the SIGNAL, not about the kind of speaker.

    An output whose inputs are loud and which produces nothing is a fault at any content -- and
    that is what makes this safe to apply to every output rather than special-casing the sub.
    """
    snap = _sub_snapshot(sub_peak=-40.0, capture=-20.0, mains_peak=-120.0)
    r = checks(snap, [snap, snap])
    assert _state(r, "every driven output") == FAIL, r.lines()
    assert not r.ok


def test_every_output_is_excused_when_nothing_is_sent_to_it():
    """A dialogue scene sends the surrounds -70 dBFS; four outputs following it down is correct.

    Measured live: with the programme at -53 dBFS this reported outputs 2, 3, 5 and 6 -- both
    surround pairs -- as silent while a healthy 7.1 system played a quiet passage.
    """
    snap = _sub_snapshot(sub_peak=-120.0, capture=-70.0, mains_peak=-120.0)
    r = checks(snap, [snap, snap])
    assert _state(r, "every driven output") == PASS, r.lines()
    assert _state(r, "nothing to play") == UNKNOWN
    assert r.ok


def test_the_old_single_dict_form_still_works():
    """`checks(first, later)` took one dict for a long time; snapshots on disk are re-judged."""
    quiet = _sub_snapshot(sub_peak=-96.0, capture=-60.0)
    r = checks(quiet, quiet)
    assert _state(r, "every driven output") == PASS
    r2 = checks(quiet)
    assert _state(r2, "every driven output") == PASS


def test_the_window_is_long_enough_for_the_measured_burstiness():
    from corrector import provechain
    assert provechain.SAMPLES >= 4
    assert provechain.SAMPLES * provechain.SAMPLE_GAP_S >= 8.0, (
        "the window is shorter than the ~10 s in which the appliance's healthy sub was measured "
        "to cross the threshold")


def test_an_engine_running_a_profile_the_rules_did_not_choose_is_a_failure():
    """2026-09-27: every other check passed while the engine ran '7.1' for fifteen minutes of
    stereo music and the rules chose '7.1 FIR for 2.1'. A correct config for the wrong correction."""
    r = checks(_snapshot(running_profile="7.1", wanted_profile="7.1 FIR for 2.1"))
    assert _state(r, "profile the rules choose") == FAIL, r.lines()
    assert not r.ok


def test_a_profile_change_still_being_applied_is_judged_on_the_later_sample():
    """For one arbiter tick the two can honestly differ. A fault is one that is still there."""
    first = _snapshot(running_profile="7.1", wanted_profile="7.1 FIR for 2.1")
    later = _snapshot(running_profile="7.1 FIR for 2.1", wanted_profile="7.1 FIR for 2.1")
    assert _state(checks(first, later), "profile the rules choose") == PASS
    assert _state(checks(later, first), "profile the rules choose") == FAIL


def test_an_appliance_that_does_not_report_profiles_cannot_be_judged():
    snap = _snapshot()
    del snap["playing"]
    assert _state(checks(snap), "profile the rules choose") == UNKNOWN
