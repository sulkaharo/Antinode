"""TOSLINK direct mode: the engine captures the optical cable, skipping the bus and the fan-out.

**What it is.** On the classic path the TV's audio makes three snd-aloop hops before the engine
sees it -- `spdif-out` writes its cable, the feeder copies that onto the bus, and `antinode-tee`
fans the bus out to a private cable per consumer. Measured on this appliance, those three hops cost
**117 ms of a 270 ms end-to-end budget**, because a blocking writer with data behind it holds its
whole buffer and every write end sits at the brim of a 40 ms ring.

Direct mode removes two of them: the engine captures `hw:Loopback2,1,1` itself. Everything else --
the filters, the mixer, the volume, the limiter, the playback stanza -- is byte-identical, because
an A/B in which the correction also changed would say nothing about the hops.

**Why the visualisations survive.** `spdif-out` writes a second cable in parallel (`--tap`), the
feeder copies THAT onto the bus, and the tee fans it out exactly as before. So the live spectrum,
the bus meter and the format follower keep working. That last one is not optional: it reads the bus
meter to decide 2.0 versus 5.1, and reading the engine instead is circular -- CamillaDSP reports
only on channels its pipeline consumes, so a channel the mixer has narrowed away reads digital zero
however loud it is, and the follower can never widen again. It stranded this appliance in 2.1 with
a 5.1 film playing.

**Why one engine and not two.** A second CamillaDSP would need a second port, a second owner for the
master volume, and a second supervisor for the servo watchdog -- three new places for two instances
to disagree about what the room is playing. The existing engine is restarted with a different
`devices` block instead, through the same `_resume_playback()` path every boot already uses.

**What it gives up.** The arbiter cannot hand the bus to another source without restarting the
engine, so direct mode is a property of the TOSLINK source: when anything else wins the bus, the
engine goes back to the fan-out. Music sources are untouched.

**What it does NOT change: the clock chain.** `spdif-out`'s ASRC still reconciles the TV to the
cable, and CamillaDSP still servos `PCM Rate Shift` on whichever cable it captures. One adapter per
independent clock pair, which is the same shape as the classic path and the same shape an AV
receiver uses.
"""
from __future__ import annotations

import json
import os

#: Where the preference lives. An appliance fact, like `engaged.json` -- the room either is or is
#: not in this mode, and a desktop connecting must REFLECT that rather than impose its own idea.
#: Desktop preferences never travel (AGENTS.md, "Where state lives").
_MODE_NAME = "mode.json"

#: The cable `spdif-out` writes for the engine, and the sibling it writes for the visualisations.
#: Both are `feeder`'s facts; they are named here only to say which is which in this mode.
ENGINE_CABLE_SUB = 1
TAP_CABLE_SUB = 2

#: The smallest chunk this appliance may use, and it is a HARDWARE limit rather than a taste.
#:
#: CamillaDSP takes its ALSA period as chunk/2, so chunk 128 asks the card for a 64-frame period.
#: The DAC8x is four stereo DACs sharing one TDM bus, and at 64 frames its channel slots
#: misalign: the engine emits dialogue on FL/FR, its own playback meters confirm FL/FR are 30-45 dB
#: above every other output, and the sound comes out of the REAR speakers. Measured 2026-09-19 by
#: the owner's ears, twice, with chunk 256 correct on both sides of it.
#:
#: **Every counter reads clean while this happens.** On the PREEMPT_RT kernel chunk 128 gave zero
#: engine underruns in 90 s, zero dropouts, zero xruns and a servo tracking its target -- which is
#: exactly why the floor is enforced here rather than left to whoever is reading the logs. A green
#: measurement is not a correct room.
#:
#: 512 is not a guess either: on 2026-12-20, chunk 256 (128-frame ALSA period) also slipped
#: channel slots on a stream reopen during a 2.0/7.1 profile switch on the DAC8x, putting front
#: audio on the rear speakers with zero xruns or servo errors. 512 (256-frame period) keeps a
#: clean lock across reopens. If a future card tolerates less, lower it with an A/B by EAR, not
#: by counters.
MIN_CHUNK = 512


#: Exactly the keys direct mode is allowed to differ by. `tests/test_direct_mode.py` builds both
#: configs from identical inputs and asserts the difference is this set and nothing else -- which is
#: the only way an A/B between the two paths means anything. If a change here needs a new key, that
#: is a decision to make deliberately, not a test to relax.
ALLOWED_DIFF = frozenset({
    "devices.capture.device",
    "devices.capture.channels",
    "devices.capture.format",
    "devices.chunksize",
    "devices.target_level",
    "mixers.route.channels.in",
})

#: Analog direct is allowed the optical set plus the RESAMPLER it has to delete. ADC and DAC are one
#: crystal, so a resampler would convert 48 kHz to 48 kHz and its servo would chase drift that does
#: not exist -- the glitch hunt's eventual answer on this appliance, after three wrong ones.
ANALOG_ALLOWED_DIFF = ALLOWED_DIFF | frozenset({
    "devices.resampler.type",
    "devices.resampler.profile",
    "devices.enable_rate_adjust",
    "devices.capture_samplerate",
    # The build emits the drift stanza for LOOPBACK captures only, so a hardware capture has no
    # `adjust_period` -- the servo's update interval, meaningless with no servo.
    "devices.adjust_period",
})


def _path() -> str:
    # Beside `engaged.json`, and for the same reason: this is a fact about the appliance, so it
    # lives where the appliance's other facts do rather than in a desktop's settings.
    from .store import home
    return os.path.join(home(), _MODE_NAME)


def load() -> dict:
    """The stored mode. `{}` when it has never been set, which reads as everything off."""
    try:
        with open(_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(**kw) -> dict:
    """Merge and persist. Returns the whole mode, so a caller can report what is now true."""
    d = load()
    d.update({k: v for k, v in kw.items() if v is not None})
    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=2)
    os.replace(tmp, _path())            # atomic: a torn mode file would be read as "off"
    return d


def analog_wanted() -> bool:
    """Is ANALOG direct mode asked for? It REPLACES optical direct mode rather than joining it.

    The engine captures the ADC8x -- the capture side of the card it plays on -- so an HDMI audio
    extractor's analog outputs reach the room without the television in the path. Measured
    2026-09-26: the TV's optical output is 165 ms behind the extractor's analog output
    (`scripts/tv-delay.py`), four times this appliance's entire chain.

    AirPlay, UPnP and Bluetooth take the room back when one of them wins the bus: the engine
    returns to the tee's fan-out for as long as it plays (`engine_capture`). That fallback was
    first declined for the arbiter's 2 Hz oscillation history and then asked for; what makes it
    safe is that no input to the arbiter's decision reads the engine's capture
    (docs/changes/2026-09-26-analog-fallback.md).
    """
    return bool(load().get("analog_direct"))


#: Sources that take the room from the HDMI extractor when they win the bus. Everything the feeder
#: can copy except the optical input, which carries the same programme the ADC does.
ANALOG_YIELDS_TO = ("airplay", "bluetooth", "upnp")


def analog_device() -> str:
    """The capture side of the card being PLAYED on: same card, so the same crystal, by construction.

    Derived rather than named, because "one crystal from ADC to DAC" is the whole premise -- it is
    what makes deleting the resampler correct -- and a separately stored device name could point at
    a different card and silently break it.
    """
    from . import hardware
    try:
        return str(hardware.load().playback_device or "")
    except Exception:
        return ""


def wanted() -> bool:
    """Is OPTICAL direct mode asked for? Not the same as being in it -- see `applies_to`.

    False while analog direct is on, whatever `toslink_direct` says. Both at once would have the
    feeder move to the optical tap expecting the engine to hold cable 1, and nothing would. Off,
    the optical path behaves exactly as in plain bus mode, which is what keeps the layout follower
    reading the TV's copy of the programme.
    """
    d = load()
    return bool(d.get("toslink_direct")) and not d.get("analog_direct")


def applies_to(capture_device: str) -> bool:
    """Should THIS capture be redirected? Only the TOSLINK source, and only when asked for.

    The check is on the source rather than a global flag because the engine must go back to the
    fan-out the moment anything else wins the bus: AirPlay and UPnP are fed by the feeder, and
    there is no optical cable for them to be captured from.
    """
    if analog_wanted():
        dev = analog_device()
        return bool(dev) and str(capture_device or "") == dev
    if not wanted():
        return False
    from . import feeder
    return str(capture_device or "") == feeder.TOSLINK_READ


def _live_source_device() -> str:
    """The device of whatever the feeder is copying right now, or "".

    This exists because of the bug it fixes. `applies_to` asks about the SOURCE, and the guard
    pins that meaning -- but `remote_play` was calling `engine_capture(STATE.capture)`, and
    `STATE.capture` is the ENGINE's device, the tee's fan-out. A fan-out is never `TOSLINK_READ`,
    so the test could not be true and the mode did nothing when switched on.

    Asking the feeder is the question the docstrings always described: "only the TOSLINK source,
    and only when asked for". `feeder.source()` reads the running feeder, so it goes back to ""
    the moment the optical input stops -- which is exactly when the engine must return to the
    fan-out.

    **`feeder.source()` returns a DEVICE, not a kind.** The first version of this function compared
    it against the string `"toslink"` and could therefore never be true -- the identical units
    error one level down from the one it was written to fix, and it went unnoticed because the
    guard beside it monkeypatched `source()` to return `"toslink"` too. A test that asserts an
    invented contract is green against the fiction and says nothing about the code. The units are
    now taken from `feeder`'s own constants, which is the only reading that cannot drift from them.

    The tap is folded onto the cable deliberately. Once the mode ENGAGES the feeder moves to
    `TOSLINK_TAP_READ`, because the engine has taken cable 1 -- so a reading that recognised only
    cable 1 would answer "not optical" the instant the mode took effect, put the engine back on
    the fan-out, and oscillate at the arbiter's 2 Hz. Both devices mean the same fact about the
    room: the optical input owns the bus.
    """
    from . import feeder
    live = feeder.source()
    return feeder.TOSLINK_READ if live in (feeder.TOSLINK_READ, feeder.TOSLINK_TAP_READ) else live


def profile_for_width(label: str, default: str) -> str:
    """The profile the owner wants for this programme WIDTH, or `default`.

    Keyed on `srcformat.describe()`'s label -- "2.0", "2.1", "5.1", "7.1" -- because that is the
    string the appliance already computes, already logs, and the owner already reads. Inventing a
    separate "mode" vocabulary beside it would be a second name for one fact.

    Asked for because the two realizations suit different programmes: the owner's 7-channel
    `parallel` design for film, and a direct-FIR design of the same Vocal clarity target for music
    once the routing has narrowed to the pair and the sub.

    **The CPU argument for this is false and worth writing down so it is not re-derived.** Both
    realizations render to ~16k-tap minimum-phase FIRs and CamillaDSP convolves seven of them
    either way, at 13.4% load -- measured 2026-09-20. `parallel` versus `fir` is a DESIGN method,
    not a runtime cost, so nothing is being bought back by using the cheaper-sounding one on 5.1.
    The reason to do it is that they sound different, which is the owner's call and not a number.

    **Latency is not a reason against it either, here.** `profile_for` above rejects keying
    substitution on channel count, because a stereo FILM still has a face moving on screen and
    must not get a slow filter. That objection is about GROUP DELAY, and it does not apply to
    these: all three 7-channel profiles peak at tap 4, 0.08 ms, measured. If a linear-phase design
    is ever added to the store this rule has to be re-examined, because switching into one on a
    stereo film would put ~170 ms into the lip-sync path and no counter here would notice.

    **It does not touch `engaged.json`**, for the same reason `profile_for` does not: an automatic
    action is not the owner's decision and must not overwrite one. The moment the programme widens
    again the engine goes back to their selection.

    The channel-count hazard -- a 5-channel correction engaged on a 7-output routing, leaving two
    speakers flat and silent in every log -- is already refused by `_correction_gaps` inside
    `remote_play._play`, so it is deliberately NOT re-checked here.
    """
    want = str((load().get("width_profiles") or {}).get(str(label)) or "")
    if not want or want == default:
        return default
    from . import store
    if want not in store.list_profiles():
        # LOUD, exactly as in `profile_for`: falling back silently would present as "the
        # correction sounds different on music" with nothing anywhere to explain it.
        from .swallowed import swallowed
        swallowed("direct.profile_for_width",
                  RuntimeError(f"mode.json maps programme width {label!r} to profile {want!r}, "
                               f"which is not in the store; the engine is playing {default!r}"))
        return default
    return want


def wanted_profile(owner: str, programme: str = "") -> str:
    """THE answer to "which profile should the engine run". Every path that engages one asks this.

    Two rules substitute for the owner's selection, and until 2026-09-27 each kept its own belief
    about what the engine was running and restarted it whenever that disagreed with its own half of
    the answer. Measured on the appliance: the width rule engaged '7.1 FIR for 2.1' for a stereo
    programme at 08:59:49, the direct-mode follower saw a profile that was not `profile_for('7.1')`
    and restarted the engine on '7.1' two seconds later -- same capture device, so the profile was
    the only trigger -- and the width rule, whose memo still said FIR, never tried again. Fifteen
    minutes on the wrong correction under a log saying the right one was engaged.

    Precedence is the owner's standing priority, lip sync first:

    1. `profile_for` -- the optical input's low-latency design, while it owns the bus;
    2. `profile_for_width` -- the owner's mapping for this programme width;
    3. `owner` -- `engaged.json`.

    `programme` is `srcformat.describe()`'s label as the format follower last computed it; empty
    means no programme has been classified yet, which leaves the width rule out.
    """
    latency = profile_for(owner)
    if latency != owner:
        return latency
    return profile_for_width(programme, owner) if programme else owner


def owns_the_bus() -> bool:
    """Is the optical input what the room is hearing, in EITHER arrangement?

    True in bus mode, where the feeder copies the cable, and in direct mode, where the feeder has
    moved to the tap because the engine took cable 1. `_live_source_device` already folds those two
    readings into one -- for the oscillation reason its docstring gives -- so this only names the
    question. Deliberately independent of `wanted()`: this asks what is PLAYING, not which plumbing
    carries it, and the AC-3 layout is declared either way.
    """
    # NOT in analog direct, whatever is on the bus. There the room hears the ADC; the optical copy
    # rides the bus only so the spectrum has something to draw (3978483). Answering "is it on the
    # bus" instead of "is it what plays" handed the TV's DECLARED layout authority over the routing
    # -- and the TV declares 5.1 for everything, stereo music included -- so the follower started
    # from 5.1 and took NARROW_AFTER_S (600 s) to reach the stereo it could hear. Reported as stereo
    # showing "7.1" where it should get the 2.1 routing and its FIR profile. docs/changes/
    # 2026-09-27-analog-direct-declared-layout.md.
    if analog_wanted():
        return False
    from . import feeder
    return _live_source_device() == feeder.TOSLINK_READ


def engine_capture(capture_device: str) -> str:
    """The device the ENGINE should open. Unchanged unless direct mode applies to it.

    `capture_device` is what it would open otherwise -- the fan-out -- and is returned untouched
    whenever the mode is off, a measurement holds the bus, or anything else owns the bus.
    """
    from . import feeder
    if feeder.held_for_measure():
        return capture_device
    if analog_wanted():
        # The ADC unless a STREAM owns the bus. Not keyed on whether the ADC is playing: it always
        # produces samples, so that has no signal-gated answer, and asking the engine is the loop
        # `_live_source_device` documents. The stream's liveness comes from its own cable and the
        # bus meter (`feeder._bus_level`), neither of which moves when the engine does.
        #
        # TOSLINK is not a stream to yield to here: it is the TV's copy of what the extractor is
        # already delivering 165 ms sooner. Nothing on the bus means the default input: the ADC.
        if feeder.winner_kind() in ANALOG_YIELDS_TO:
            return capture_device
        return analog_device() or capture_device
    if not applies_to(_live_source_device()):
        return capture_device
    return feeder.TOSLINK_READ


#: How the engine is fed when the cable is gone: on its own stdin, by the process that spawned it.
#:
#: Not a FIFO, and that was tried first. CamillaDSP 4.1.3's `RawFile` capture does not sustain a
#: stream from one -- it exits inside a second whether or not a writer is already feeding, and the
#: writer takes EPIPE. `Stdin` is byte-exact. The price is that `spdif-out` must be the engine's
#: PARENT, which is the genuine cost of deleting the cable.
PIPE_PATH = "-"


def pipe_capture(capture_device: str) -> str:
    """The FIFO the engine should capture, or "" to keep the cable. A no-op unless asked for.

    This is Stage 3 of docs/low-latency-plan.md, and it deletes the loopback cable entirely: its
    two ends measured 26.0 + 20.0 ms on the appliance and did no audio work whatever -- they existed
    only to connect `spdif-out` to CamillaDSP.

    **It also removes a rate adapter rather than adding one.** With the cable there are three clocks
    and two adapters: `spdif-out`'s ASRC for TV->cable, and CamillaDSP's `enable_rate_adjust` for
    cable->DAC. A pipe has no clock, so the engine is pulled by the DAC and the surviving ASRC
    reconciles TV->DAC directly. One adapter, which is what the clock-domain rule asks for.
    """
    if not wanted() or not load().get("toslink_pipe"):
        return ""
    if not applies_to(_live_source_device()):
        return ""
    return PIPE_PATH


def feeder_source(capture_device: str) -> str:
    """The device the FEEDER should copy to the bus.

    In direct mode the engine owns cable 1, so the feeder takes the tap instead -- otherwise both
    would open the same `hw:` capture, which admits exactly one reader, and the second would get
    "Device or resource busy". The bus then carries the same audio it always did, so the meter, the
    spectrum and the format follower are unaffected.
    """
    if not applies_to(capture_device):
        return capture_device
    from . import feeder
    return feeder.TOSLINK_TAP_READ


def in_channels(capture_device: str, default: int) -> int:
    """Input width for the engine's mixer.

    The optical cable is opened by `spdif-out` at a constant six channels whatever the TV sends, so
    direct mode captures six where the bus carries eight. `Camilla._config` only ever WIDENS its
    idea of the input width from the running device, so the narrower number has to be passed in or
    an 8-channel capture is asked of a 6-channel cable and snd-aloop refuses.
    """
    # Asks about the live SOURCE for the same reason `engine_capture` does: the caller passes the
    # engine's device, which is never the optical cable until this module has redirected it.
    if not applies_to(_live_source_device()):
        return default
    return 6


def _analog_devices(cfg: dict) -> dict:
    """The capture stanza for the ADC: the PLAYBACK's geometry, and no resampler or servo.

    Geometry from the playback stanza of the SAME config, because the DAC8x's shared DAI pins
    channel count and format for both directions to whichever stream opens first. That is also why
    it cannot be read from the running card: during an engine restart nothing is running, so
    `devices.running` returns nothing, the build falls back to the routing's six inputs, and a
    6-channel capture opening first would then refuse the 8-channel playback.

    And the FORMAT is not optional. `Camilla._config` takes a loopback's format from the cable, but a
    hardware capture falls through to `fmts[0]`, which on this binary is F32_LE -- refused by the
    ADC8x with "snd_pcm_hw_params_set_format failed", the fault the comment beside that fallback
    documents for a fan-out.
    """
    dev = cfg.setdefault("devices", {})
    cap = dev.setdefault("capture", {})
    pb = dev.get("playback") or {}
    if pb.get("channels"):
        cap["channels"] = pb["channels"]
    if pb.get("format"):
        cap["format"] = pb["format"]
    # One crystal from ADC to DAC: nothing to convert and no drift for a servo to track.
    dev.pop("resampler", None)
    dev.pop("capture_samplerate", None)
    dev["enable_rate_adjust"] = False
    route = (cfg.get("mixers") or {}).get("route")
    if route and cap.get("channels"):
        route.setdefault("channels", {})["in"] = cap["channels"]
    return cfg


def overlay(cfg: dict, capture_device: str) -> dict:
    """Apply direct mode's device settings to a built config. A no-op when it does not apply.

    Deliberately the LAST thing done to the config and deliberately tiny: everything else must come
    out of the ordinary build, or the two paths are not comparable. `tests/test_direct_mode.py`
    asserts this function is byte-for-byte a no-op with the mode off.
    """
    if not applies_to(capture_device):
        return cfg
    chunk = int(load().get("direct_chunksize") or (MIN_CHUNK if analog_wanted() else 0))
    if chunk and chunk < MIN_CHUNK:
        # REFUSED, and not silently: below this the card plays the right samples out of the wrong
        # speakers, which every counter in this appliance reports as healthy.
        from .swallowed import swallowed
        swallowed("direct.overlay",
                  RuntimeError(f"direct_chunksize {chunk} is below the DAC8x's floor of "
                               f"{MIN_CHUNK}; ignoring it and leaving the chunk alone"))
        chunk = 0
    if chunk:
        dev = cfg.setdefault("devices", {})
        dev["chunksize"] = chunk
        # `target_level` is 2x chunk everywhere in this appliance (export._drift_stanza), and it is
        # the PLAYBACK device's fill rather than a buffer of its own -- so it has to move with the
        # chunk or the servo aims at a depth the ring cannot hold.
        #
        # It is also LATENCY, directly: it is queued audio the DAC has not played yet, 512 frames
        # = 10.7 ms of the budget at chunk 256. `direct_target_level` overrides the 2x convention
        # for the low-latency path only, because that is where the milliseconds are being counted.
        #
        # Three earlier attempts to move this number are recorded in export._drift_stanza and all
        # three "changed nothing" -- but every one of them was chasing DROPS, and this is the only
        # reason it is being touched again. The measured headroom: the servo holds 492-545 against
        # a target of 512, a +/-25 frame excursion, so the floor is set by how far it can swing
        # rather than by the convention.
        #
        # The floor enforced here is ONE CHUNK. Below that the servo aims at less than a single
        # write and cannot help but underrun; CamillaDSP queues in chunks, so there is no meaning
        # to a target that cannot hold one.
        want_tl = 2 * chunk
        tl = int(load().get("direct_target_level") or 0)
        if tl and tl < chunk:
            from .swallowed import swallowed
            swallowed("direct.overlay",
                      RuntimeError(f"direct_target_level {tl} is below one chunk ({chunk}); the "
                                   f"servo cannot aim at less than a single write. Using "
                                   f"{want_tl}"))
        elif tl:
            want_tl = tl
        # Also written for analog direct, where the build has NOT emitted one: the drift stanza
        # (target_level + adjust_period) is produced for loopback captures only, so a hardware
        # capture would leave the playback depth to CamillaDSP's own default -- an implicit value
        # on the one path whose whole point is to state every buffer.
        if "target_level" in dev or analog_wanted():
            dev["target_level"] = want_tl
    if analog_wanted():
        cfg = _analog_devices(cfg)
    return cfg


#: A correction whose stored latency exceeds this is not a low-latency correction, whatever it is
#: called. 2 ms is a tolerance for rounding in old profiles, not a budget: the realizations this
#: substitution exists to select between are 0 ms (magnitude-only) against 22.3 ms (`audibility`)
#: or 85.3 ms (`cycles`), so nothing legitimate lands near the line.
LOW_LATENCY_MAX_MS = 2.0


def profile_latency_ms(name: str) -> float | None:
    """The worst per-channel latency a STORED profile carries, in ms. None if it cannot be read.

    Read from the profile's own `meta.json`, where `save_profile` records `latency_samples` per
    channel, rather than recomputed -- the number the engine will actually play is the number that
    was designed, and a second derivation of it would be a second owner.
    """
    try:
        from . import store
        _, meta = store.load_profile(name)
    except Exception:
        return None
    chans = (meta or {}).get("channels") or {}
    worst, fs = 0, 48000
    for info in chans.values():
        worst = max(worst, int(info.get("latency_samples") or 0))
        fs = int(info.get("fs") or fs) or 48000
    return worst * 1000.0 / fs


def profile_for(default: str) -> str:
    """Which correction the engine should play, given what is on the bus. Falls back loudly.

    **Why a whole profile and not a flag.** The realization is baked into the FIR at design time;
    there is no runtime switch between a minimum-phase FIR with a windowed excess-phase stage and a
    magnitude-only one. Both are designed from the SAME measured impulse responses, so this costs no
    second calibration -- only a second export.

    **Why it is keyed on the SOURCE and not the channel count.** The obvious axis is "2.1 gets the
    slow filter, 7.1 gets the fast one", and it is wrong in the case that matters: a stereo film on
    the optical input still has a face moving on screen, and this TV sends 2.0 PCM regularly. The
    question is whether the programme is VIDEO, and the only thing that knows that is which source
    owns the bus.

    **It does not touch `engaged.json`.** The profile the owner chose stays chosen; this is a
    substitution for as long as the television is playing, and the moment it stops the engine goes
    back to their selection. A rule this file already lives under (AGENTS.md, "Where state lives"):
    an automatic action is not a user's decision and must not overwrite one.
    """
    if not applies_to(_live_source_device()):
        return default
    want = str(load().get("toslink_profile") or "")
    if not want or want == default:
        return default
    from . import store
    if want not in store.list_profiles():
        # LOUD, not silent. The whole point of this substitution is latency, so falling back to the
        # slow correction without saying so would hand back exactly the fault it exists to prevent
        # -- and it would present as "lip sync is bad again", with nothing in any log.
        from .swallowed import swallowed
        swallowed("direct.profile_for",
                  RuntimeError(f"mode.json names TOSLINK profile {want!r}, which is not in the "
                               f"store; the engine is playing {default!r} and its full latency"))
        return default
    return want


def profile_warning(default: str = "") -> str:
    """"" when the configured TOSLINK profile really is low-latency, or why it is not.

    The guard the owner asked for, phrased so it can be READ rather than assumed: a profile is
    low-latency because its stored `latency_samples` says so, not because of what it is called.
    A magnitude-only design reports 0; `audibility` reports 22.3 ms and `cycles` 85.3.
    """
    want = str(load().get("toslink_profile") or "")
    if not want:
        return ""
    from . import store
    if want not in store.list_profiles():
        return f"the TOSLINK profile {want!r} is not in the store"
    ms = profile_latency_ms(want)
    if ms is None:
        return f"the TOSLINK profile {want!r} does not report its latency"
    if ms > LOW_LATENCY_MAX_MS:
        return (f"the TOSLINK profile {want!r} carries {ms:.1f} ms of filter latency, so it is not "
                f"a low-latency correction -- design it magnitude-only, or the optical path is "
                f"paying for phase correction nobody asked it to")
    return ""


def input_kind(engine_device: str) -> str:
    """What kind of input a device the ENGINE captures is: "analog", "toslink" or "bus".

    Beside `analog_device` and `engine_capture` because it is their inverse. The remote needs it
    to say what the listener hears, and deriving it in the handler would be a second reading of
    the same units that `_live_source_device` already had to learn the hard way.
    """
    from . import feeder
    if engine_device and engine_device == analog_device() and analog_wanted():
        return "analog"
    if engine_device in (feeder.TOSLINK_READ, PIPE_PATH):
        return "toslink"
    return "bus"


#: The fields of `mode.json` the remote may EDIT. The rest (`direct_chunksize`, `toslink_profile`,
#: the optical flag) stay file-only: each has a latency or lip-sync consequence that wants the
#: measurement beside it, not a checkbox.
EDITABLE = ("analog_direct", "width_profiles")


def mode_view() -> dict:
    """The editable modes, as stored, plus what the remote needs to offer valid values."""
    from . import srcformat, store
    d = load()
    return {"analog_direct": bool(d.get("analog_direct")),
            "analog_device": analog_device(),
            "width_profiles": {k: str(v) for k, v in (d.get("width_profiles") or {}).items()},
            "widths": list(srcformat.WIDTHS),
            "profiles": store.list_profiles()}


def apply_mode_edit(body: dict) -> dict:
    """Validate an edit from the remote and persist it. Raises ValueError, writes nothing, if bad.

    Validation is the whole job: a width mapped to a profile that is not in the store is caught by
    `profile_for_width` at play time, but only as a swallowed error while the wrong correction
    plays -- refusing it at the edit is where the owner can still see why. An empty string clears
    a width's mapping, which `profile_for_width` already reads as "the selected profile".
    """
    from . import srcformat, store
    unknown = set(body) - set(EDITABLE)
    if unknown:
        raise ValueError(f"not editable here: {sorted(unknown)}")
    kw = {}
    if "analog_direct" in body:
        if not isinstance(body["analog_direct"], bool):
            raise ValueError("analog_direct must be true or false")
        if body["analog_direct"] and not analog_device():
            raise ValueError("no playback card configured, so there is no ADC to capture")
        kw["analog_direct"] = body["analog_direct"]
    if "width_profiles" in body:
        wp = body["width_profiles"]
        if not isinstance(wp, dict):
            raise ValueError("width_profiles must be an object of width -> profile")
        profiles = set(store.list_profiles())
        merged = dict(load().get("width_profiles") or {})
        for k, v in wp.items():
            if k not in srcformat.WIDTHS:
                raise ValueError(f"unknown width {k!r}; one of {', '.join(srcformat.WIDTHS)}")
            if not isinstance(v, str) or (v and v not in profiles):
                raise ValueError(f"width {k}: {v!r} is not a stored profile")
            if v:
                merged[k] = v
            else:
                merged.pop(k, None)
        kw["width_profiles"] = merged
    save(**kw)
    return mode_view()


def describe() -> dict:
    """What `/agent/mode` answers: what is asked for, and what is actually in force."""
    from . import feeder
    d = load()
    want = str(d.get("toslink_profile") or "")
    return {
        "toslink_direct": bool(d.get("toslink_direct")),
        "direct_chunksize": int(d.get("direct_chunksize") or 0),
        "engine_capture": feeder.TOSLINK_READ,
        "feeder_source": feeder.TOSLINK_TAP_READ,
        # The correction the optical path gets, its MEASURED filter latency, and why it is not
        # acceptable if it is not. Reported rather than merely enforced, because "lip sync is bad
        # again" is what this looks like from the room and the number is the only thing that says so.
        "toslink_profile": want,
        "toslink_profile_latency_ms": (round(profile_latency_ms(want), 1)
                                       if want else None),
        "toslink_profile_warning": profile_warning(),
        "note": ("direct mode applies only while TOSLINK owns the bus; any other source puts the "
                 "engine back on the tee's fan-out"),
    }
