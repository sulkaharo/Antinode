"""TOSLINK direct mode: the engine captures the optical cable instead of the tee's fan-out.

The point of the mode is to remove two snd-aloop hops, measured at **117 ms of a 270 ms end-to-end
budget**. The point of these tests is that it removes ONLY those hops: if the correction also
changes, an A/B between the two paths says nothing at all about the hops, and the appliance's owner
would be judging two different sets of filters by ear.

So the load-bearing assertion here is a whole-config diff against an allowed set. Not "the capture
device changed" -- everything that did NOT change, enumerated.
"""
import copy

import pytest

from corrector import direct


def _flat(d, prefix=""):
    """Every leaf of a config as `dotted.path -> value`, so a diff can name what moved."""
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(_flat(v, f"{prefix}{k}."))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            out.update(_flat(v, f"{prefix}{i}."))
    else:
        out[prefix.rstrip(".")] = d
    return out


def _strips():
    """The appliance's own 5.1-into-4.1 routing, in the canonical source order FL FR C LFE RL RR.

    Passed to BOTH builds, because production always passes it. Without it `build_config` invents a
    default routing from `in_channels`, so 8 and 6 produce genuinely different mixers and the diff
    is meaningless -- which is what the first version of this test measured.
    """
    from corrector.hardware import Send, Strip
    return [
        Strip(out=0, name="FL", role="main", sends=[Send(input=0), Send(input=2, gain_db=-3.0)]),
        Strip(out=1, name="FR", role="main", sends=[Send(input=1), Send(input=2, gain_db=-3.0)]),
        Strip(out=2, name="RL", role="main", sends=[Send(input=4)]),
        Strip(out=3, name="RR", role="main", sends=[Send(input=5)]),
        Strip(out=4, name="SUB", role="sub",
              sends=[Send(input=3), Send(input=0, gain_db=-7.0), Send(input=1, gain_db=-7.0)]),
    ]


def _build(capture, in_channels, chunksize):
    from corrector.export import build_config
    return build_config(
        fs=48000, out_channels=8, corr_files={}, capture_device=capture,
        playback_device="hw:sndrpihifiberry", backend="Alsa", capture_format="S32_LE",
        volume_db=-1.0, in_channels=in_channels, chunksize=chunksize,
        playback_format="S32_LE", strips=_strips(),
    )


@pytest.fixture
def mode_on(tmp_path, monkeypatch):
    """Direct mode on, with its state in a temp home so the appliance's own file is untouched."""
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    direct.save(toslink_direct=True, direct_chunksize=0)
    return tmp_path


def test_the_only_difference_is_the_devices_stanza_and_the_mixer_width(mode_on):
    """Everything that is NOT allowed to change, enumerated by a whole-config diff.

    This is what makes an A/B between the paths mean anything: the filters, the pipeline, the
    playback stanza, the volume and the resampler must be byte-identical, so any difference the
    owner hears is the hops and not the correction.

    It also catches the trap that `_reroute_mixer_only` documents -- rebuilding a config from a
    different starting point once stripped every FIR and left bare crossovers, and nothing but a
    diff would have noticed.
    """
    from corrector import feeder
    classic = _build("hw:Loopback,1,1", 8, 1024)
    direct_cfg = direct.overlay(_build(feeder.TOSLINK_READ, 6, 1024), feeder.TOSLINK_READ)

    a, b = _flat(classic), _flat(direct_cfg)
    changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    unexpected = changed - direct.ALLOWED_DIFF
    assert not unexpected, (
        "direct mode changed more than the devices stanza and the mixer width. "
        f"Unexpected: {sorted(unexpected)}"
    )


def test_the_overlay_is_a_no_op_when_the_mode_is_off(tmp_path, monkeypatch):
    """With the mode off, nothing in the classic path may observe that this code exists.

    The whole design rests on it: the classic path is the known-good one and the experiment must be
    incapable of touching it. A no-op asserted by identity, not by inspection.
    """
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    from corrector import feeder
    assert direct.wanted() is False
    cfg = _build("hw:Loopback,1,1", 8, 1024)
    before = copy.deepcopy(cfg)
    assert direct.overlay(cfg, "hw:Loopback,1,1") == before
    assert direct.overlay(cfg, feeder.TOSLINK_READ) == before
    assert direct.engine_capture("hw:Loopback,1,1") == "hw:Loopback,1,1"
    assert direct.feeder_source(feeder.TOSLINK_READ) == feeder.TOSLINK_READ
    assert direct.in_channels(feeder.TOSLINK_READ, 8) == 8


def test_direct_mode_applies_only_to_the_optical_source(mode_on):
    """A global flag would redirect AirPlay to a cable nothing writes, which is silence.

    The engine must go back to the tee's fan-out the moment anything else wins the bus: only the
    optical input has a cable of its own to be captured from.
    """
    from corrector import feeder
    assert direct.applies_to(feeder.TOSLINK_READ) is True
    for other in (feeder.AIRPLAY_READ, feeder.UPNP_READ, feeder.BLUETOOTH_READ,
                  "hw:sndrpihifiberry,0", "hw:Loopback,1,1"):
        assert direct.applies_to(other) is False, f"{other} must not be redirected"
        assert direct.in_channels(other, 8) == 8
        assert direct.feeder_source(other) == other


def test_the_feeder_takes_the_tap_so_the_meters_keep_working(mode_on):
    """Two readers on one `hw:` capture is EBUSY, so the feeder must move, not double up.

    And it must move to the tap rather than stop: the bus meter feeds `remote_srcfmt`'s format
    follower, which decides 2.0 versus 5.1. Reading the engine instead is circular -- CamillaDSP
    reports only on channels its pipeline consumes, so a channel the mixer narrowed away reads
    digital zero however loud it is, and the follower can never widen again. That stranded this
    appliance in 2.1 with a 5.1 film playing.
    """
    from corrector import feeder
    assert direct.feeder_source(feeder.TOSLINK_READ) == feeder.TOSLINK_TAP_READ
    assert feeder.TOSLINK_TAP_READ != feeder.TOSLINK_READ
    # Same card, different cable -- and cable 2 must not collide with anything else in the budget.
    assert feeder.TOSLINK_TAP_CABLE not in (feeder.TOSLINK_CABLE,)
    assert feeder.TOSLINK_TAP_READ.startswith(f"hw:{feeder.TOSLINK_CARD},1,")


def test_the_chunksize_overlay_moves_target_level_with_it(mode_on):
    """`target_level` is 2x chunk everywhere here, and it is the PLAYBACK device's fill.

    Changing the chunk without it would aim the servo at a depth the ring cannot hold. This is the
    same relationship `export._drift_stanza` maintains; the overlay must not break it.
    """
    from corrector import feeder
    direct.save(direct_chunksize=512)
    cfg = _build(feeder.TOSLINK_READ, 6, 1024)
    out = direct.overlay(cfg, feeder.TOSLINK_READ)
    assert out["devices"]["chunksize"] == 512
    assert out["devices"]["target_level"] == 1024, "target_level must follow the chunk at 2x"


# ---- the engine redirection -------------------------------------------------------------------
#
# The mode shipped able to describe itself, move the feeder to the tap and narrow the mixer, but
# `engine_capture` returned its argument in every case -- so enabling it left the engine on the
# fan-out and bought nothing. These two pin the half that was missing.
#
# They drive `feeder.source()` rather than passing a device, because that is the disagreement that
# caused the bug: `applies_to` asks about the SOURCE and the caller was handing it the ENGINE's
# device. Which source is live is a fact about the running feeder, not about what the engine
# happens to have open.
#
# Every value fed to `source()` below is taken from `feeder`'s own constants rather than written
# out. The first version of these guards patched it to return the string `"toslink"` -- a contract
# nothing in `feeder` has ever offered, since `_start` stores the DEVICE it opened -- so the guard
# and the code agreed with each other about a fiction and both were wrong. Naming the constants is
# what makes the test unable to drift from the thing it is testing.

def test_the_engine_is_redirected_to_the_optical_cable(mode_on, monkeypatch):
    """With the mode on and the optical input playing, the engine opens cable 1 itself."""
    from corrector import direct, feeder

    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_READ)
    # The argument is the engine's CURRENT device -- a fan-out. The answer must not be it.
    assert direct.engine_capture("hw:Loopback,1,1") == feeder.TOSLINK_READ
    assert direct.in_channels("hw:Loopback,1,1", 8) == 6


def test_the_mode_stays_engaged_once_the_feeder_moves_to_the_tap(mode_on, monkeypatch):
    """Engaging the mode must not un-engage it.

    The feeder moves to the tap the moment the engine takes cable 1, so a reading that recognised
    only cable 1 would see "not optical" one arbiter tick after the mode took effect and put the
    engine straight back on the fan-out -- a 2 Hz oscillation, with a CamillaDSP restart each way.
    """
    from corrector import direct, feeder

    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_TAP_READ)
    assert direct.engine_capture("hw:Loopback,1,1") == feeder.TOSLINK_READ
    assert direct.in_channels("hw:Loopback,1,1", 8) == 6


def test_any_other_source_leaves_the_engine_on_the_fan_out(mode_on, monkeypatch):
    """AirPlay, UPnP and Bluetooth are fed by the feeder and have no optical cable to capture.

    The mode being *asked for* must not redirect them -- it is a property of the optical source,
    not a global switch, and the engine has to go back the moment anything else wins the bus.
    """
    from corrector import direct, feeder

    for live in (feeder.AIRPLAY_READ, feeder.UPNP_READ, feeder.BLUETOOTH_READ, ""):
        monkeypatch.setattr(feeder, "source", lambda live=live: live)
        assert direct.engine_capture("hw:Loopback,1,1") == "hw:Loopback,1,1", live
        assert direct.in_channels("hw:Loopback,1,1", 8) == 8, live


# ---------------------------------------------------------------------------------------------
# The wiring. Everything above tests `direct.py`'s own answers; these two test that anything ASKS.
#
# That distinction is the whole reason they exist. `direct.py` was complete and correct-looking for
# days while half its functions had no caller at all: `feeder_source` was documented as "the feeder
# calls it with its own source device" and nothing called it, so enabling the mode would have put
# the engine and the feeder on the same `hw:` capture and one of them would have taken EBUSY. A
# module whose unit tests all pass and whose call sites do not exist reads exactly like a working
# feature.

def test_the_feeder_is_pointed_at_the_tap_not_the_cable(mode_on, monkeypatch):
    """The feeder must COPY the tap, because the engine holds cable 1 exclusively.

    This used to assert that the signal PROBE read the tap too. It no longer probes the optical
    input at all in direct mode -- the writer being open is the signal -- because probing it was a
    feedback loop that made the feeder flap (see
    `test_the_optical_input_is_not_level_gated_in_direct_mode`). What still has to hold, and is the
    reason this substitution exists, is that the DECISION names the tap: a `hw:` capture admits one
    reader, and both the engine and the feeder opening cable 1 means EBUSY for one of them.
    """
    from corrector import devices, feeder

    monkeypatch.setattr(devices, "stream_open", lambda dev, direction=None: True)
    rows = feeder.sources("hw:Loopback,1,1", now=1.0)
    tos = [r for r in rows if getattr(r, "name", "") == "TOSLINK"]
    assert tos, f"the optical input is not among the sources: {rows}"
    assert feeder.TOSLINK_TAP_READ in repr(tos), (
        f"the feeder would open cable 1, which the engine holds: {tos}")
    assert feeder.TOSLINK_READ not in repr(tos).replace(feeder.TOSLINK_TAP_READ, ""), (
        "the decision still names cable 1")


def test_nothing_downstream_of_the_decision_translates_the_cable(mode_on, monkeypatch):
    """Once the decision names the tap, the tick must compare equal and disturb nothing.

    The substitution has to happen BEFORE the decision is formed. Done anywhere after it -- inside
    `_start` being the obvious temptation -- the device `_start` records and the device the
    decision names are permanently unequal, so every one of the arbiter's 2 Hz ticks looks like a
    change and tears the feeder down and rebuilds it forever.
    """
    from corrector import feeder

    calls = []
    monkeypatch.setattr(feeder, "_start", lambda src: calls.append(src) or "")
    monkeypatch.setattr(feeder, "_stop", lambda: calls.append("stop"))
    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_TAP_READ)

    class _D:
        device, why, name, source = feeder.TOSLINK_TAP_READ, "optical is playing", "TOSLINK", None
    monkeypatch.setattr(feeder, "pick_now", lambda cap, now=None: (_D(), 0.0))

    for _ in range(4):
        assert feeder.tick("hw:Loopback,1,1") == ""
    assert calls == [], f"the feeder was disturbed while nothing changed: {calls}"


def test_a_quiet_programme_does_not_reopen_the_engine(mode_on, monkeypatch):
    """Silence must not release direct mode. Measured as a real fault before this existed.

    `feeder.sources` is signal-gated on purpose -- a connected but silent Bluetooth laptop would
    otherwise hold the bus forever -- so a quiet passage makes `feeder.source()` go empty while the
    optical input is still very much the thing being watched. Keying the ENGINE's device on that
    reopened CamillaDSP every time a film went quiet and again when it came back: four engage /
    release pairs inside two minutes on the appliance, each one an audible gap.

    The engine moves on a positive reason only: another source actually took the bus.
    """
    from corrector import remote_play, feeder
    from corrector.service_state import STATE

    resumes = []
    monkeypatch.setattr(remote_play, "_resume_playback", lambda: resumes.append(1) or "")
    monkeypatch.setattr(remote_play, "_measuring", lambda: False)
    monkeypatch.setattr(remote_play.PLAY.primary, "running", lambda: True)
    monkeypatch.setattr(STATE, "want_playback", True)
    monkeypatch.setattr(STATE, "capture", "hw:Loopback,1,1")
    # The engine is ON the optical cable, and the programme has just gone quiet.
    monkeypatch.setattr(STATE, "direct_capture", feeder.TOSLINK_READ)
    monkeypatch.setattr(feeder, "source", lambda: "")
    monkeypatch.setattr(remote_play, "_DIRECT_AT", 0.0)

    for _ in range(6):
        assert remote_play._follow_direct_mode() == ""
    assert resumes == [], "a quiet programme reopened the engine"

    # ... and a source that genuinely takes the bus still moves it back.
    monkeypatch.setattr(feeder, "source", lambda: feeder.AIRPLAY_READ)
    assert remote_play._follow_direct_mode() != ""
    assert resumes == [1], "another source winning the bus must put the engine back on the fan-out"


# ---------------------------------------------------------------------------------------------
# The per-source correction. The optical path gets a magnitude-only design with no excess-phase
# pre-ring; music keeps the full FIR, where 22-85 ms of filter latency costs nothing anyone can
# hear and buys phase correction that they can.
#
# The realization is baked into the FIR at design time, so this is a whole profile rather than a
# flag -- but BOTH are designed from the same measured impulse responses, so it costs a second
# export and not a second calibration.

def test_the_optical_path_gets_the_low_latency_correction(mode_on, monkeypatch, tmp_path):
    """With the TV on the bus, the engine plays the profile named for it."""
    from corrector import direct, feeder, store

    direct.save(toslink_profile="tv-fast")
    monkeypatch.setattr(store, "list_profiles", lambda: ["room", "tv-fast"])
    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_READ)
    assert direct.profile_for("room") == "tv-fast"


def test_any_other_source_keeps_the_owners_correction(mode_on, monkeypatch):
    """Music must not be given the fast filter; it is the one that wants the phase correction."""
    from corrector import direct, feeder, store

    direct.save(toslink_profile="tv-fast")
    monkeypatch.setattr(store, "list_profiles", lambda: ["room", "tv-fast"])
    for live in (feeder.AIRPLAY_READ, feeder.UPNP_READ, feeder.BLUETOOTH_READ, ""):
        monkeypatch.setattr(feeder, "source", lambda live=live: live)
        assert direct.profile_for("room") == "room", live


def test_a_missing_low_latency_profile_is_loud(mode_on, monkeypatch):
    """Falling back silently would hand back the exact fault this substitution prevents.

    The engine would play the slow correction, lip sync would be bad again, and nothing in any log
    would say why -- so the fallback is reported through `swallowed` rather than just taken.
    """
    from corrector import direct, feeder, store

    said = []
    import corrector.swallowed as sw
    monkeypatch.setattr(sw, "swallowed", lambda where, e: said.append(f"{where}: {e}"))
    direct.save(toslink_profile="not-here")
    monkeypatch.setattr(store, "list_profiles", lambda: ["room"])
    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_READ)

    assert direct.profile_for("room") == "room", "it must still play something"
    assert said and "not-here" in said[0], f"the fallback was silent: {said}"


def test_a_slow_profile_cannot_pose_as_the_low_latency_one(mode_on, monkeypatch):
    """A profile is low-latency because its STORED latency says so, not because of its name.

    This is the guard that the optical path never silently gets the slow filter. The realizations
    it separates are 0 ms (magnitude-only) against 22.3 ms (`audibility`) and 85.3 ms (`cycles`),
    so the threshold is a rounding tolerance and not a budget.
    """
    from corrector import direct, store

    direct.save(toslink_profile="tv-fast")
    monkeypatch.setattr(store, "list_profiles", lambda: ["room", "tv-fast"])

    # 22.3 ms at 48 kHz -- an `audibility` FIR wearing the fast profile's name.
    monkeypatch.setattr(direct, "profile_latency_ms", lambda name: 22.3)
    why = direct.profile_warning()
    assert why and "22.3" in why, why
    assert "not a low-latency correction" in why

    # A magnitude-only design reports zero, and passes.
    monkeypatch.setattr(direct, "profile_latency_ms", lambda name: 0.0)
    assert direct.profile_warning() == ""


def test_the_profile_latency_is_read_from_what_was_designed(monkeypatch):
    """`profile_latency_ms` reports the WORST channel, from the profile's own meta."""
    from corrector import direct, store

    monkeypatch.setattr(store, "load_profile", lambda name: ({}, {"channels": {
        "0": {"latency_samples": 0, "fs": 48000},
        "1": {"latency_samples": 1070, "fs": 48000},      # 22.3 ms
    }}))
    ms = direct.profile_latency_ms("x")
    assert ms is not None and abs(ms - 22.29) < 0.1, ms


# ---------------------------------------------------------------------------------------------
# Stage 3: the engine captures a pipe and the loopback cable disappears. Its two ends measured
# 26.0 + 20.0 ms on the appliance and did no audio work at all -- they existed only to connect two
# processes. See docs/changes/2026-09-14-pipe-fed-engine.md.

def test_a_pipe_capture_is_never_told_to_rate_adjust(monkeypatch):
    """The hazard that says nothing when you get it wrong.

    `enforce_rate_adjust`'s fallback branch sets the flag TRUE for any non-Alsa capture, because it
    was written for CoreAudio and WASAPI where a virtual cable does have a clock. A pipe does not,
    so the servo would be chasing a rate it cannot measure -- and CamillaDSP accepts the flag on a
    RawFile capture and reports `Config is valid`, so nothing anywhere would complain.
    """
    from corrector.export import enforce_rate_adjust

    for t in ("RawFile", "Stdin", "WavFile"):
        cfg = {"devices": {"capture": {"type": t, "filename": "/dev/shm/x.fifo"},
                           "resampler": {"type": "AsyncSinc"}, "enable_rate_adjust": True}}
        out = enforce_rate_adjust(cfg)["devices"]
        assert out["enable_rate_adjust"] is False, f"{t} has no clock to track"
        assert "resampler" not in out, f"{t} kept a resampler with nothing to resample against"

    # An ALSA capture is untouched by any of this.
    cfg = {"devices": {"capture": {"type": "Alsa", "device": "hw:Loopback,1,1"},
                       "resampler": {"type": "AsyncSinc"}}}
    assert enforce_rate_adjust(cfg)["devices"]["enable_rate_adjust"] is True


def test_a_pipe_becomes_a_stdin_capture():
    """`Stdin`, because a FIFO does not work -- measured, not assumed.

    CamillaDSP 4.1.3's `RawFile` capture from a FIFO exits within a second of starting, whether or
    not a writer is already feeding, and the writer then takes EPIPE. Stdin streams byte-exactly.
    """
    from corrector.export import _capture_stanza

    st = _capture_stanza("Alsa", "-", 6, "S16_LE", False)
    assert st["type"] == "Stdin", st
    assert "device" not in st and "filename" not in st, "stdin names nothing"

    # A device name is still a device.
    st = _capture_stanza("Alsa", "hw:Loopback,1,1", 6, "S16_LE", False)
    assert st["type"] == "Alsa" and st["device"] == "hw:Loopback,1,1"


def test_the_pipe_is_off_unless_both_the_mode_and_the_source_say_so(mode_on, monkeypatch):
    """Asked for AND applicable, like every other per-source substitution here."""
    from corrector import direct, feeder

    monkeypatch.setattr(feeder, "source", lambda: feeder.TOSLINK_READ)
    assert direct.pipe_capture("") == "", "not asked for yet"

    direct.save(toslink_pipe=True)
    assert direct.pipe_capture("") == direct.PIPE_PATH

    # Another source on the bus keeps the cable: there is no pipe being written for it.
    monkeypatch.setattr(feeder, "source", lambda: feeder.AIRPLAY_READ)
    assert direct.pipe_capture("") == ""


def test_the_pipe_touches_no_filesystem_at_all():
    """stdin, so there is no file anywhere -- not on the SD card, not even in /dev/shm."""
    from corrector import direct
    assert direct.PIPE_PATH == "-", direct.PIPE_PATH


def test_the_optical_input_is_not_level_gated_in_direct_mode(mode_on, monkeypatch):
    """The writer being open IS the signal. Asking for a level here is a feedback loop.

    In direct mode the probe reads the TAP, which the feeder holds while it runs, so `_has_signal`
    falls through to the BUS level -- and the bus is what the feeder fills. One transient "silent"
    stops the feeder, the bus dies, the meter goes stale, and the format follower loses the levels
    it steers by and falls back to the engine's own, which is the circularity that strands this
    appliance. Measured 2026-09-19: repeated feeder stop/start with direct mode on, none with it
    off, and the owner heard the routing move each time.

    `spdif-out` writes the cable only while it has a locked S/PDIF signal, so an open writer
    already means the television is on. A quiet passage is not the TV going away.
    """
    from corrector import devices, feeder

    monkeypatch.setattr(devices, "stream_open", lambda dev, direction=None: True)
    asked = []
    monkeypatch.setattr(feeder, "_has_signal",
                        lambda name, read, now: asked.append(name) or False)

    feeder.sources("hw:Loopback,1,1", now=1.0)
    assert "TOSLINK" not in asked, (
        "the optical input was level-gated in direct mode, which is the loop that made the feeder "
        f"flap; probed: {asked}")
    # Every other source still has to prove it is making sound.
    assert "Bluetooth" in asked, "the level gate must stay for sources that idle while connected"


def test_the_optical_input_is_not_level_gated_in_analog_direct(analog_on, monkeypatch):
    """The TOSLINK-direct fix above, which analog direct had switched off.

    In analog direct the engine holds the ADC and the optical input's only job is to feed the bus
    -- the live spectrum, the bus meter, the format follower. The feeder copies the optical TAP
    onto the bus, so the probe that reads the tap finds it held and falls through to the bus level,
    which is what the feeder itself fills. That is the loop the test above exists for.

    The skip is keyed on `applies_to(TOSLINK_READ)`, and `direct.py` makes that False whenever
    analog direct is on. So the optical input fell back to the circular gate. Measured on the
    appliance 2026-09-26, `spdif-out` locked with AC-3 flowing the whole time:

        21:01:01  feeder: Loopback2,1,1 -> Loopback,0,0 -- TOSLINK is streaming
        21:01:38  feeder stopped -- nothing is streaming

    and the graphs stayed dark with the optical input healthy. The reason for the exception is the
    same in both modes -- `spdif-out` writes its cable only while locked -- so it covers both.

    It must NOT move the engine: TOSLINK is deliberately absent from `ANALOG_YIELDS_TO`, because it
    is the television's copy of what the extractor delivers 165 ms sooner. Lip sync first.
    """
    from corrector import devices, direct, feeder

    analog_tap = feeder.ANALOG_TAP_WRITE_PLUG.replace("plughw:", "hw:")
    monkeypatch.setattr(devices, "stream_open", lambda dev, direction=None: dev != analog_tap)
    asked = []
    monkeypatch.setattr(feeder, "_has_signal",
                        lambda name, read, now: asked.append(name) or False)

    srcs = feeder.sources("hw:Loopback,1,1", now=1.0)
    assert "TOSLINK" not in asked, (
        "the optical input was level-gated in analog direct -- the feeder copies the tap, the probe "
        f"finds it held and reads the bus it fills, and one quiet passage stops it; probed: {asked}")
    toslink = [x for x in srcs if x.kind == "toslink"]
    assert toslink and toslink[0].active, "a locked optical writer must count as streaming"
    assert "Bluetooth" in asked, "the level gate must stay for sources that idle while connected"
    # And the reason it is safe for lip sync: the optical input never takes the engine off the ADC.
    assert "toslink" not in direct.ANALOG_YIELDS_TO


def test_analog_direct_does_not_let_the_tvs_declaration_steer_the_routing(analog_on, monkeypatch):
    """In analog direct the room hears the ADC, so the optical copy's DECLARED layout must not
    decide the routing -- even while that copy is on the bus feeding the graphs.

    `owns_the_bus()` gates the declared layout, and it answered "is the optical input on the bus".
    Keeping it on the bus in analog direct (so the spectrum stays up) therefore handed the TV's
    declaration authority over the routing. The TV declares 5.1 for EVERYTHING, stereo music
    included, so the follower started from 5.1 and needed NARROW_AFTER_S = 600 s of silence to reach
    the stereo it could plainly hear. Reported: "stereo music ... should get the 2.1 routing with the
    FIR correction, the screen says we're on 7.1". The function's own docstring already asks the
    right question -- is the optical input what the room is HEARING -- and here it is not.
    """
    from corrector import direct, feeder

    monkeypatch.setattr(direct, "_live_source_device", lambda: feeder.TOSLINK_READ)
    assert direct.analog_wanted(), "the fixture must put the appliance in analog direct"
    assert not direct.owns_the_bus(), (
        "the optical copy is on the bus for the graphs, but in analog direct the room hears the "
        "ADC -- its declared layout must not steer the routing")


def test_the_optical_declaration_still_steers_the_routing_when_it_is_what_plays(mode_on, monkeypatch):
    """The other half, so the fix above cannot be satisfied by switching the gate off everywhere.

    With the optical input genuinely what the room hears, its AC-3 declaration is the fact
    (srcformat.declared_active: "this is the fact"), and it must keep applying."""
    from corrector import direct, feeder

    monkeypatch.setattr(direct, "_live_source_device", lambda: feeder.TOSLINK_READ)
    assert not direct.analog_wanted()
    assert direct.owns_the_bus(), "on the optical input, its declared layout must still apply"


def test_a_chunk_below_the_dac_floor_is_refused_loudly(mode_on, monkeypatch):
    """Chunk 128 plays the right samples out of the wrong speakers, and every counter says fine.

    CamillaDSP derives its ALSA period as chunk/2, so 128 asks the DAC8x for a 64-frame period.
    That card is four stereo DACs on one TDM bus and its channel slots misalign there: measured
    2026-09-19, the engine emitted dialogue on FL/FR with its own playback meters showing FL/FR
    30-45 dB above everything else, and the dialogue came out of the REAR speakers. Chunk 256 was
    correct on both sides of the test.

    The reason this is a floor in code rather than a note: on the RT kernel chunk 128 produced
    ZERO engine underruns in 90 s, zero dropouts, zero xruns, and a servo tracking its target. The
    instruments cannot see this fault at all.
    """
    from corrector import direct

    said = []
    import corrector.swallowed as sw
    monkeypatch.setattr(sw, "swallowed", lambda where, e: said.append(str(e)))

    direct.save(direct_chunksize=128)
    cfg = {"devices": {"chunksize": 1024, "target_level": 2048}}
    out = direct.overlay(cfg, __import__("corrector.feeder", fromlist=["x"]).TOSLINK_READ)
    assert out["devices"]["chunksize"] == 1024, "a chunk below the floor must not be applied"
    assert said and "128" in said[0] and "512" in said[0], f"the refusal was silent: {said}"

    # At the floor it applies, with target_level following at 2x.
    direct.save(direct_chunksize=direct.MIN_CHUNK)
    cfg = {"devices": {"chunksize": 1024, "target_level": 2048}}
    out = direct.overlay(cfg, __import__("corrector.feeder", fromlist=["x"]).TOSLINK_READ)
    assert out["devices"]["chunksize"] == 512
    assert out["devices"]["target_level"] == 1024


# ---- analog direct --------------------------------------------------------------------------
#
# The engine captures the ADC8x -- the capture side of the DAC8x card it plays on -- so the TV is
# not in the audio path. Measured 2026-09-26: the TV's optical output is 165 ms behind the HDMI
# extractor's analog output (scripts/tv-delay.py). docs/changes/2026-09-26-analog-direct.md.

@pytest.fixture
def analog_on(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    direct.save(analog_direct=True, toslink_direct=True, direct_chunksize=512)
    monkeypatch.setattr(direct, "analog_device", lambda: "hw:sndrpihifiberry")
    return tmp_path


def _analog_build(in_channels):
    """What production builds for the ADC: note the capture format is NOT the card's.

    `Camilla._config` falls through to `fmts[0]` for a non-loopback capture, and on this binary
    that is F32_LE. Built here the same way, so the overlay is tested against what it will receive.
    """
    from corrector.export import build_config
    cfg = build_config(
        fs=48000, out_channels=8, corr_files={}, capture_device="hw:sndrpihifiberry",
        playback_device="hw:sndrpihifiberry", backend="Alsa", capture_format="F32_LE",
        volume_db=-1.0, in_channels=in_channels, chunksize=1024,
        playback_format="S32_LE", strips=_strips(),
    )
    # A resampler as the loopback paths carry, to prove the overlay removes it.
    cfg["devices"]["resampler"] = {"type": "AsyncSinc", "profile": "Balanced"}
    cfg["devices"]["enable_rate_adjust"] = True
    return cfg


def test_analog_direct_captures_the_card_it_plays_on_with_no_servo(analog_on):
    """ADC and DAC are ONE crystal, so there is nothing to resample and nothing to servo.

    A rate-adjust servo with no drift to correct is not harmless on this appliance: it is what the
    glitch hunt eventually found, after three wrong explanations. And the DAC8x's shared DAI pins
    channel count AND format for both directions to whichever stream opens first, so the capture
    must be opened with the PLAYBACK's geometry -- a 6-channel or F32_LE capture is refused, and if
    it opened first it would refuse the playback instead.
    """
    assert direct.engine_capture("hw:Loopback,1,1") == "hw:sndrpihifiberry"
    cfg = direct.overlay(_analog_build(6), "hw:sndrpihifiberry")
    d = cfg["devices"]
    assert d["capture"]["channels"] == d["playback"]["channels"] == 8, d["capture"]
    assert d["capture"]["format"] == d["playback"]["format"] == "S32_LE", (
        f"capture format {d['capture']['format']!r}: fmts[0] is F32_LE on this binary and the "
        f"ADC8x refuses it")
    assert "resampler" not in d, "one crystal: a resampler here converts nothing"
    assert d.get("enable_rate_adjust") is False, "a servo with no drift to correct"
    assert "capture_samplerate" not in d
    assert cfg["mixers"]["route"]["channels"]["in"] == 8
    assert d["chunksize"] == 512
    # Stated, not left to CamillaDSP's default: a hardware capture's build emits no drift stanza,
    # so without this the playback depth would be an implicit value on the one path that exists
    # to state every buffer.
    assert d.get("target_level") == 1024, d.get("target_level")


def test_analog_direct_switches_the_optical_direct_mode_off(analog_on):
    """One engine capture, one owner: the optical path goes back to plain bus behaviour.

    With both on, the feeder would move to the optical TAP expecting the engine to hold cable 1,
    and nobody would -- while the layout follower, which reads the bus, lost its copy of the
    programme. Off, the feeder copies the optical cable onto the bus as it does without any direct
    mode, and the layout follower keeps reading the TV's copy of the same programme.
    """
    from corrector import feeder
    assert direct.wanted() is False
    assert direct.applies_to(feeder.TOSLINK_READ) is False
    assert direct.feeder_source(feeder.TOSLINK_READ) == feeder.TOSLINK_READ
    assert direct.pipe_capture(feeder.TOSLINK_READ) == ""


def test_analog_direct_changes_only_the_devices_stanza_and_the_mixer_width(analog_on):
    """Whole-config diff, as for optical direct mode, plus the resampler it must delete."""
    classic = _build("hw:Loopback,1,1", 8, 1024)
    classic["devices"]["resampler"] = {"type": "AsyncSinc", "profile": "Balanced"}
    classic["devices"]["enable_rate_adjust"] = True
    analog = direct.overlay(_analog_build(6), "hw:sndrpihifiberry")
    a, b = _flat(classic), _flat(analog)
    changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
    unexpected = changed - direct.ANALOG_ALLOWED_DIFF
    assert not unexpected, f"analog direct changed more than it may: {sorted(unexpected)}"


def test_analog_direct_offers_adc_tap_when_toslink_is_silent(analog_on, monkeypatch):
    """When analog direct captures the ADC, the tee's side tap keeps the live spectrum and bus
    meter fed even while TOSLINK is silent or disconnected, while still yielding to streams."""
    from corrector import arbiter, devices, feeder

    tap_write = feeder.ANALOG_TAP_WRITE_PLUG.replace("plughw:", "hw:")
    monkeypatch.setattr(devices, "stream_open",
                        lambda dev, direction=None: dev == tap_write)

    srcs = feeder.sources("hw:Loopback2,1,1", now=10.0)
    dec, _ = arbiter.pick(srcs, now=10.0)
    assert dec.device == feeder.ANALOG_TAP_READ, (
        f"expected analog ADC tap fallback when TOSLINK is silent, got {dec}")
    assert dec.source is not None and dec.source.kind == "hardware"

    # A streaming source (e.g. AirPlay) still preempts the ADC tap fallback.
    airplay_write = feeder.AIRPLAY_WRITE_PLUG.replace("plughw:", "hw:")
    monkeypatch.setattr(devices, "stream_open",
                        lambda dev, direction=None: dev in (tap_write, airplay_write))
    monkeypatch.setattr(feeder, "_has_signal", lambda name, read, now: name == "AirPlay")
    srcs2 = feeder.sources("hw:Loopback2,1,1", now=12.0)
    dec2, _ = arbiter.pick(srcs2, now=12.0)
    assert dec2.source is not None and dec2.source.kind == "airplay"


def test_analog_direct_camilla_pipes_through_stdin_for_tap(analog_on, monkeypatch):
    """Camilla detects Linux analog-direct same-card capture/playback and converts only capture
    to Stdin so antinode-tee can feed both CamillaDSP and the non-blocking tap cable."""
    from corrector import camilla, feeder, plat

    monkeypatch.setattr(plat, "IS_LINUX", True)
    monkeypatch.setattr(feeder, "binary", lambda: "/usr/local/bin/antinode-tee")

    c = camilla.Camilla()
    cfg = direct.overlay(_analog_build(6), "hw:sndrpihifiberry")
    spec = c._analog_tap_spec(cfg)
    assert spec == ("/usr/local/bin/antinode-tee", "hw:sndrpihifiberry", 8, 48000, "S32_LE")

    stdin_cfg = c._to_stdin_cfg(cfg)
    assert stdin_cfg["devices"]["capture"] == {
        "type": "Stdin", "channels": 8, "format": "S32_LE"
    }
    assert stdin_cfg["devices"]["playback"] == cfg["devices"]["playback"]
    assert stdin_cfg["mixers"] == cfg["mixers"]
    assert stdin_cfg["pipeline"] == cfg["pipeline"]


def test_analog_direct_defaults_chunksize_and_auto_enables_on_same_card(tmp_path, monkeypatch):
    """Users never have to hand-edit mode.json: saving a routing with capture == playback on the
    same physical card enables analog_direct automatically, and direct.overlay defaults chunksize
    to MIN_CHUNK (512) with target_level 2x when direct_chunksize is omitted."""
    from corrector import hardware, plat
    from corrector.runtime_local import LocalRuntime

    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    monkeypatch.setattr(plat, "IS_LINUX", True)
    monkeypatch.setattr(direct, "analog_device", lambda: "hw:sndrpihifiberry")
    # Stub bus helpers so put_config doesn't touch host ALSA or systemd.
    import corrector.feeder as _feeder
    import corrector.tee as _tee
    monkeypatch.setattr(_tee, "ensure", lambda *a, **k: "")
    monkeypatch.setattr(_feeder, "ensure", lambda *a, **k: "")

    cfg = hardware.HardwareConfig(
        enabled=True, inputs=6, outputs=2, fs=48000,
        capture_device="hw:sndrpihifiberry",
        playback_device="hw:sndrpihifiberry",
        strips=[
            hardware.Strip(out=0, name="FL", role="main", sends=[hardware.Send(input=0)],
                           device="hw:sndrpihifiberry", device_channel=0),
            hardware.Strip(out=1, name="FR", role="main", sends=[hardware.Send(input=1)],
                           device="hw:sndrpihifiberry", device_channel=1),
        ],
    )
    rt = LocalRuntime()
    monkeypatch.setattr(rt, "devices", lambda: [])
    assert direct.analog_wanted() is False
    assert rt.put_config(cfg) == ""
    assert direct.analog_wanted() is True

    # Without direct_chunksize in mode.json, overlay still enforces MIN_CHUNK (512).
    out = direct.overlay(_analog_build(6), "hw:sndrpihifiberry")
    assert out["devices"]["chunksize"] == direct.MIN_CHUNK == 512
    assert out["devices"]["target_level"] == 1024


