"""What the appliance plays, on which outputs, at which trims -- and putting it back after.

Split out of `remote.py`. This is the module that decides what a card is fed, so most of this
project's audible bugs have passed through it, and the rules it carries are the expensive ones:

**Surgical splices start from the RUNNING config.** `_reroute_mixer_only` and `_retrim_levels`
return a deep copy of the live config with one key replaced. Rebuilding instead is how a routing
change once shipped bare crossovers with the room correction stripped out, and it looked completely
healthy from every meter.

**The appliance owns what it is playing.** These functions read the stored routing and the engaged
profile from the appliance's own store; nothing here takes a desktop's idea of the system as
authority. A field that arrives with a request and also lives on disk is the bug (AGENTS.md,
"Where state lives").

**Whoever changes the bus's parameters makes the engines let go**, which is what `rebind_engines`
is for: snd-aloop pins a subdevice's parameters while either end is open, so a fan-out an engine
still holds stays on the OLD triple and the tee's reopen fails forever -- silently, as a channel
that has gone quiet.
"""
from __future__ import annotations

import json
import os

from . import plat, store
from . import tee as _tee
from .swallowed import swallowed
from .remote_base import _FANOUTS, _local, _measuring
from .remote_volume import _restore_volume
from .service_engine import CAM, PLAY
from .service_state import STATE

#: How long the output-device list may be reused, seconds. It changes when somebody plugs in
#: hardware, which is not something that happens four times a second.
OUTPUTS_TTL_S = 10.0
_OUTPUTS_CACHE: dict = {}


def invalidate_outputs() -> None:
    """Forget the cached device list. Called wherever a rescan is explicitly asked for."""
    _OUTPUTS_CACHE.clear()


def _outputs(max_age_s: float | None = None) -> list[str]:
    """The names of devices that can PLAY. Cached, because enumerating them is not cheap.

    Measured on the reference appliance: 48.7 ms of CPU per call, out of the 76.75 ms that one
    `/api/state` costs -- and the desktop polls `/api/state` at 4 Hz as its heartbeat, so this one
    line was about 30% of one core for as long as the app was open. Reported as a Python process
    sitting at 14% in `top` whenever the Mac was connected, and as an audible change in the Pi's
    fan: the die sat at 63 C against a fan that ramps around 60.

    The cost is real work -- `query_devices` re-initialises PortAudio's enumeration and then
    reconciles it against ALSA's own card list, because a device the engine is playing through
    reports zero usable channels and would otherwise vanish from the picker. None of that is
    wrong. It is simply an answer about which hardware is plugged in, asked at the rate of a
    level meter.

    Deliberately cached HERE and not inside `query_devices`: the picker and `/agent/devices` want
    the live answer and can ask for a rescan, and a cache underneath them would be the kind that
    is quietly wrong. This one only serves the heartbeat, holds for `OUTPUTS_TTL_S`, and is
    dropped outright whenever anything asks for a rescan.
    """
    import time
    ttl = OUTPUTS_TTL_S if max_age_s is None else float(max_age_s)
    now = time.monotonic()
    if _OUTPUTS_CACHE and (now - float(_OUTPUTS_CACHE.get("at", 0.0))) < ttl:
        return list(_OUTPUTS_CACHE.get("names") or [])
    from .measure import query_devices
    names = [d["name"] for d in query_devices() if d["out"] > 0]
    _OUTPUTS_CACHE["at"], _OUTPUTS_CACHE["names"] = now, names
    return list(names)


def _output(requested: str = "") -> str:
    """The output to use: what was asked for, else the Routing choice, else the CLI default.

    The stored Routing config is the appliance's REAL output and beats the CLI --playback,
    which is only a first-boot guess. Pinning `--playback hw:Audio` in the service unit was
    silently overriding a merged 'antinode_out' the user had selected in Routing, so every
    path without an explicit output (passthrough, auto-resume, play-without-output) played
    out of ONE of the two DACs instead of the merged pair. Routing owns the choice now.
    """
    if requested:
        return requested
    routed = _routing_output()
    if routed:
        return routed
    # No guessing beyond this point. The CLI default is a first-boot convenience for a host with no
    # routing yet; picking "whatever enumerated first" is not a default, it is a coin toss, and it
    # is how audio used to appear from an unexpected card.
    return STATE.playback


def _requested_output(want) -> str:
    """A caller's requested output device, or "" when it cannot mean anything HERE.

    A desktop driving a split measurement used to send its own PortAudio device INDEX, which is a
    position in that machine's enumeration and nothing at all on this one. It went straight into an
    aplay command line: "aplay -D 1 failed: Unknown PCM 1". The device the appliance plays out of is
    the routing's -- there has been no other answer since the playback-device picker went away -- so
    anything that is not a device name this machine could open is discarded rather than pasted into a
    shell argument, and _output() then gives the real answer.
    """
    if want is None or isinstance(want, bool):
        return ""
    if isinstance(want, (int, float)):
        return ""                     # an index into somebody else's device list
    s = str(want).strip()
    return "" if (not s or s.isdigit()) else s


def _routing_ready() -> str:
    """"" when the routing can play, else why not.

    Nothing plays through an unconfigured routing. There is no longer any other way to say which
    device to use, so falling back would mean picking a device the user never chose and cannot see
    -- which is how sound used to come out of whatever enumerated first.
    """
    try:
        from . import hardware
        return hardware.load().why_not_configured()
    except Exception as e:
        return f"could not read the routing: {e}"


def _routing_output() -> str:
    """The output device the stored Routing config selects, or '' if none/unset.

    A merged device's name ('antinode_out') is an ALSA PCM that opens directly; a plain
    device carries its display form ('USB HIFI Audio: Audio (hw:3,0)') which CamillaDSP's
    backend resolves downstream. Either is safe to hand back verbatim.
    """
    try:
        from . import hardware
        return (hardware.load().playback_device or "").strip()
    except Exception:
        return ""


def _multi_device_ok() -> bool:
    """Whether this machine can drive several output CARDS at once -- one engine per card.

    Linux only, and it is the loopback tee that makes it possible: a `hw:` capture admits one
    reader, so the fan-out is what lets a second engine exist at all. On macOS and Windows an
    output is one device.
    """
    from . import plat
    return plat.IS_LINUX


def _remember_playback(pb_dict: dict) -> None:
    """Save the last engaged playback so the appliance resumes it after a reboot.

    Stores the IDENTITY -- mode and profile NAME -- whenever this host has that profile, and the
    whole self-contained blob only when it does not.

    It used to store the blob unconditionally, and that is how the appliance kept reverting. A
    desktop `/api/start` carries its own profile and filters; `_overlay_current_routing` then
    replaced the DEVICES and channel counts with the appliance's while leaving the pushed profile
    and FIRs alone, and the result was written here verbatim. So the file ended up holding two
    machines' answers at once -- observed as `profile: "2.1 BASS"` with `n_channels: 5` and three
    FIRs, a five-output routing convolving a 2.1 correction, with two speakers silently
    uncorrected. Every later resume replayed that, and setting the profile ON the appliance did
    not stick because the next push overwrote it.

    A name is also the only form that stays TRUE. Filters go stale when the profile is rebuilt;
    the name still resolves to whatever this host now holds, which is the copy its own routing was
    built against. The blob remains for the case it was written for -- a design that exists only in
    the desktop's memory and has no name here -- because that genuinely cannot be reconstructed.

    Best-effort: failing to remember must never fail the playback the user just started.
    """
    import json
    try:
        from .store import home
        name = str(pb_dict.get("profile") or "").strip()
        if name and name in set(store.list_profiles()):
            pb_dict = {k: v for k, v in pb_dict.items()
                       if k in ("mode", "profile", "output", "volume_db")}
        with open(os.path.join(home(), "last_playback.json"), "w", encoding="utf-8") as fh:
            json.dump(pb_dict, fh)
    except Exception:
        pass


def _correction_gaps(pb_dict: dict) -> list:
    """Corrected outputs this playback has no filter for. [] when it is coherent.

    The check that would have caught the mixed state above at the door. A routing says which
    outputs are CORRECTED; a playback carries a filter per logical channel. If a corrected output
    has none, that speaker plays flat while its neighbours are corrected -- audible, and silent in
    every log. Only `corrected` strips are checked: a `manual` output is meant to have no filter.
    """
    try:
        from . import hardware
        cfg = hardware.load()
        if not getattr(cfg, "enabled", False):
            return []
        have = {int(c) for c in (pb_dict.get("firs") or {})}
        if not have:
            return []                      # plays by NAME; the profile is resolved here instead
        return sorted(int(st.out) for st in cfg.strips
                      if st.source == "corrected" and st.acoustic and int(st.out) not in have)
    except Exception:
        return []


def _resume_playback() -> str:
    """Re-engage the last remembered playback. Returns "" or why not. For boot only.

    This is the appliance expectation: the engine is playing the previous config at all times
    unless something (a measurement) is deliberately using the devices. A measurement stops
    the engine for its sweep; resuming afterwards is the caller's job, not this one's.
    """
    import json
    try:
        from .store import home
        p = os.path.join(home(), "last_playback.json")
        if not os.path.isfile(p):
            return "no previous playback to resume"
        with open(p, encoding="utf-8") as fh:
            pb = json.load(fh)
    except Exception as e:
        return str(e)
    why = _routing_ready()
    if why:
        return why                 # an unconfigured appliance stays silent, and says so
    # A playback started from the appliance itself names a PROFILE and carries no filters --
    # there was never a desktop in the room to send any. Resolve it from this host's own store,
    # which is the whole point of profiles living here. Anything else is the desktop's
    # self-contained blob and replays as it always did.
    if pb.get("profile") and not pb.get("firs"):
        if pb["profile"] not in store.list_profiles():
            return f"the remembered profile {pb['profile']!r} is no longer here"
        # DIRECT MODE substitutes the correction the same way it substitutes the capture device:
        # while the optical input owns the bus, the engine plays the low-latency design. The
        # remembered profile is not rewritten, so the owner's choice comes back when the TV stops.
        from . import direct
        # The base is the owner's choice and is recorded BEFORE the substitution, so that the two
        # can be compared without either being reconstructed later from the other.
        STATE.direct_profile_base = pb["profile"]
        # `wanted_profile`, the one owner, so a restart for the capture device lands on the profile
        # the width rule would pick too, instead of undoing it for a tick. Remembered only when it
        # IS the owner's pick: this used to persist the low-latency substitution into
        # last_playback.json, which is the 2026-09-20 "automatic action becomes the owner's
        # setting" fault on the other rule's path.
        prof = direct.wanted_profile(pb["profile"], STATE.programme_label)
        r = _play(prof, _output(pb.get("output") or ""), remember=(prof == pb["profile"]))
        return str(r.get("error") or "")
    _overlay_current_routing(pb)          # which also pins the capture to this host's own
    from .runtime import Playback
    STATE.forget_format()               # the engine is about to run the STORED routing again
    t = _local().start(Playback.from_dict(pb))
    _restore_volume()          # CamillaDSP resets its fader to 0 on a fresh spawn; re-assert ours
    _group_reconcile(bool(t.running and not t.error), STATE.volume_db)  # other cards follow the primary
    return "" if (t.running and not t.error) else (t.error or "did not start")


#: No more than one direct-mode engine restart per this many seconds. The arbiter ticks at 2 Hz,
#: so without a floor a source that flickers -- a TV that stops sending mid channel-change -- would
#: restart CamillaDSP twice a second and turn an upstream fault into continuous silence.
_DIRECT_MIN_S = 5.0
_DIRECT_AT = 0.0


def _follow_direct_mode() -> str:
    """Reopen the engine when the optical input gains or loses the bus. What changed, for the log.

    Direct mode is a property of the SOURCE, not a global switch: the engine captures the optical
    cable while the TV owns the bus and goes back to the tee's fan-out the moment anything else
    does. Which one is live changes while the appliance plays -- someone turns the TV off, someone
    AirPlays -- so the decision has to be re-asked, and nothing was asking it. `engine_capture` was
    consulted only when a playback STARTED, so the mode could take effect only if the source
    happened to already be optical at that instant and could never be left again.

    **A device change is a restart, not a hot-swap**, which is what makes this different from
    `_follow_programme_format` beside it. That one re-routes a mixer on the standing chain and the
    programme does not stop; CamillaDSP cannot be asked to put down one ALSA device and pick up
    another without reopening. So this costs a gap in the audio, and it is therefore deliberately
    driven by an event the listener already knows about: they switched the source.

    Rate-limited for the same reason. The arbiter ticks at 2 Hz and a source that flickers -- a TV
    that stops sending during a channel change -- would otherwise restart the engine twice a second.
    `feeder`'s own hold already damps the source decision; this adds a floor under the restarts so a
    fault upstream costs a stutter rather than a machine-gun.
    """
    import time as _t
    global _DIRECT_AT
    from . import direct, feeder
    if not STATE.want_playback or _measuring() or feeder.held_for_measure() or not PLAY.primary.running():
        return ""
    want = direct.engine_capture(STATE.capture)
    # The COMPOSED answer, not the latency half of it. Asking only `profile_for` is what restarted
    # the engine two seconds after every width substitution on 2026-09-27 -- the same capture
    # device on both sides of the restart, so the profile was the only trigger.
    want_profile = direct.wanted_profile(STATE.direct_profile_base or "", STATE.programme_label)
    if want == STATE.direct_capture and want_profile == STATE.direct_profile:
        return ""                      # the common case, twice a second, and it writes nothing

    # THE RULE: the engine moves when the answer changes FOR A POSITIVE REASON. An idle bus is not
    # one; the mode being switched off is.
    #
    # It is one rule because the two halves were found one after the other and patching them
    # separately would have left the second hidden. The arbiter's notion of a live source is
    # SIGNAL-GATED -- `feeder.sources` requires a source to be making sound, since a connected but
    # silent Bluetooth laptop would otherwise hold the bus forever -- so "nothing is streaming"
    # means "quiet", not "the TV is gone". Keying the engine's DEVICE on that reopened CamillaDSP
    # every time a film went quiet and again when it came back: four engage/release pairs inside
    # two minutes, measured on the appliance the first time the mode was switched on, each one an
    # audible gap. The module's own statement is "when anything else WINS THE BUS, the engine goes
    # back to the fan-out", and silence is not something else winning.
    #
    # But the hold must not swallow the OFF switch. With the mode turned off while the programme
    # happens to be quiet, there is no live source to notice, and a hold that asked only "is
    # something streaming" would leave the engine on the optical cable indefinitely -- the setting
    # says off, the room is still in it, and nothing ever reconciles them. Switching it off IS the
    # positive reason, so it is exempt.
    if direct.wanted() and not feeder.source():
        return ""
    now = _t.monotonic()
    if now - _DIRECT_AT < _DIRECT_MIN_S:
        return ""
    _DIRECT_AT = now
    was = STATE.direct_capture
    err = _resume_playback()           # rebuilds through the overlay, which rewrites direct_capture
    if err:
        return f"could not move the engine to {want}: {err}"
    kind = direct.input_kind(STATE.direct_capture)
    verb = ("engaged -- the HDMI extractor on the ADC" if kind == "analog" else
            "engaged -- the optical input owns the bus" if kind == "toslink" else
            f"released -- {feeder.why() or 'another source owns the bus'}, back on the fan-out")
    note = f"direct mode {verb} (engine capture {was or '(unset)'} -> {STATE.direct_capture})"
    if STATE.direct_profile and STATE.direct_profile != STATE.direct_profile_base:
        note += f"; correction {STATE.direct_profile_base!r} -> {STATE.direct_profile!r}"
    return note


def path_plan():
    """The signal path this appliance INTENDS, solved once from the routing and the hardware.

    Built here rather than in plan.py because this is where the appliance's own shape is known: the
    bus, which fan-outs the tee writes, and which cards the routing drives. plan.py stays pure so it
    can be reasoned about without a Pi attached.
    """
    from . import devices as _dev, feeder, hardware, plan, tee
    cfg = hardware.load()
    src = feeder.wanted(cfg.capture_device)
    devs = cfg.output_devices() if getattr(cfg, "enabled", False) else []
    return plan.build(
        source=src,
        source_offer=_dev.offers(src) if src else None,
        # What the bus IS, when anything holds it. On this appliance shairport-sync does, always --
        # and a cable another process pinned is a constraint, not a preference.
        bus_pinned=tee.bus_params(),
        fanouts=list(_FANOUTS[:max(1, len(devs))]),
        outputs={d: _dev.offers(d, capture=False) for d in devs},
        out_channels={d: len(cfg.strips_for_device(d)) for d in devs})


def path_notes() -> list:
    """Adjustments the path plan made silently. [] when it made none.

    Separate from `path_problems` because these did not block anything -- but a silent adjustment
    that works is exactly the kind that gets rediscovered the hard way later, so it is said once.
    """
    from . import plan                                            # noqa: F401  (kept symmetric)
    try:
        return list(path_plan().notes)
    except Exception:
        return []


def path_problems() -> list:
    """Where the machine differs from the path it is supposed to be running. [] when it agrees.

    Cheap to ask and worth asking often. The subwoofer played an empty cable for a whole session
    while every component reported success, because success was only ever measured per component.
    """
    from . import plan
    try:
        p = path_plan()
        return list(p.problems) + plan.verify(p)
    except Exception as e:
        return [f"the signal path could not be checked: {e}"]


def rebind_engines(reason: str = "") -> str:
    """Let the engines go so the tee can re-pin the bus, then put playback back. What happened.

    Changing the bus's parameters restarts the tee, and the tee then has to REOPEN every fan-out at
    the new rate and format. snd-aloop will not let it: a subdevice keeps its parameters for as long
    as either end is open, so a fan-out an engine is still holding stays pinned to the OLD triple and
    the tee's open fails. Nothing resolves that on its own -- the tee retries once a second forever,
    the engine has no reason to exit, and the two sit there. The DAC keeps running and plays an empty
    cable, which is why the failure reads as a channel that has gone quiet rather than as an error.

    So whoever changes the bus's parameters is responsible for making the engines let go. The tee's
    retry loop picks the fan-out up within about a second of it going free, so the sequence is:
    stop, wait past one retry, start.
    """
    import time
    if not PLAY.running():
        return ""                       # nothing is holding a fan-out; the tee can re-pin freely
    PLAY.stop()
    time.sleep(1.5)                     # the tee retries the fan-outs ~once a second
    err = _resume_playback()
    what = f"re-pinned the engines to the bus{f' ({reason})' if reason else ''}"
    return f"{what}, but playback did not come back: {err}" if err else what


def _overlay_current_routing(pb: dict) -> None:
    """Refresh a remembered playback's DEVICES from the routing configured NOW.

    last_playback.json is a historical snapshot: it holds the devices that were selected when
    it was last played, which may be weeks and a re-cabling stale -- one Pi had its output
    baked to the loopback's write side ('hw:2,0'), which resume then dutifully replayed
    forever, so no audio ever reached a speaker. An appliance must resume through what Routing
    selects NOW (e.g. a merged 'antinode_out'), not that snapshot. The correction FILTERS are
    the design and stay; only the routing -- devices, strips, channel counts -- is refreshed
    from the current HardwareConfig. Left untouched when Routing is not engaged.
    """
    try:
        from . import hardware
        cur = hardware.load()
    except Exception:
        return
    if not (getattr(cur, "enabled", False) and cur.playback_device):
        return
    pb["hw"] = cur.as_dict()
    pb["output"] = cur.playback_device
    pb["capture"] = cur.capture_device or pb.get("capture", "")
    pb["n_channels"] = cur.outputs
    pb["in_channels"] = cur.inputs
    # ...and the RATE, which was the one routing-derived field this overlay did not take.
    #
    # `pb["hw"]` has just been replaced with the appliance's own routing, so `cfg.fs` downstream is
    # the appliance's -- while `pb["fs"]` was still the desktop's, and `LocalRuntime.start` uses
    # that one for the engine and for writing the LF drives. A field that is BOTH machines' is the
    # bug (AGENTS.md, "Where state lives"): the two agree at 48000 today and would have diverged
    # silently the first time a desktop was set to anything else.
    pb["fs"] = int(cur.fs)
    # ...except the capture, where THIS host's --capture is the physical truth and wins.
    #
    # It is the loopback fan-out the tee writes, fixed at install. Everything else can name a
    # capture that is wrong here: a routing edited on a desktop holds that desktop's PortAudio
    # display name ("USB HIFI Audio: Audio (hw:3,0)"), and a snapshot can hold a pre-tee device.
    # Replaying either opens the wrong device or collides with whoever legitimately holds it, and
    # the engine then reports the same "Device or resource busy" for both.
    #
    # This rule lived in _resume_playback and again in _play, but not in /api/start -- so the one
    # path the desktop actually drives was the one that could not start. Applied here, every
    # caller of the overlay gets it, which is the point of the overlay.
    if STATE.capture:
        # DIRECT MODE substitutes here, at the one place the capture is already being decided, so
        # every caller of the overlay gets it -- which is the whole reason this rule lives in the
        # overlay rather than in each path. `direct.engine_capture` returns its argument unchanged
        # unless the mode is on AND the source is the optical input.
        from . import direct
        pb["capture"] = direct.engine_capture(STATE.capture)
        pb["in_channels"] = direct.in_channels(STATE.capture, int(pb.get("in_channels") or 0) or 8)
        # What the engine is being told, remembered so `_follow_direct_mode` can tell that the
        # answer has since changed. See `ServiceState.direct_capture` for why it is written here
        # and nowhere else.
        STATE.direct_capture = pb["capture"]


def _play(profile: str, output: str, remember: bool = True) -> dict:
    """Engage a saved profile using THIS appliance's own routing.

    This used to hand the correction straight to one CamillaDSP on one device, with the channel
    count read off the profile's metadata. On a 2.1 appliance -- mains on one card, sub on
    another -- that asks a two-channel card for three channels and gets
    `snd_pcm_hw_params_set_channels ... Invalid argument (22)`, so choosing a profile from the
    remote could not work at all while the same profile played fine from the desktop. The
    difference was that the desktop's request carried a routing and this path carried none.

    So it builds the same Playback the desktop sends and lets the appliance's persisted
    HardwareConfig supply the devices and channel counts -- one engine per output card, which is
    what `_local().start` does with a routing. The profile owns the CORRECTION (filters, delays,
    loudness, LF mode control); hardware.json owns the SYSTEM. Neither has to know the other.
    """
    # What the engine is ACTUALLY playing, which may be direct mode's substitution rather
    # than the owner's choice. Recorded here because this is the one place a named profile
    # becomes playback, and `_follow_direct_mode` compares against it.
    STATE.direct_profile = profile
    why = _routing_ready()
    if why:
        return {"running": "", "error": f"nothing to play through: {why}"}
    from .export import inter_channel_align
    from .runtime import Playback
    try:
        corrs, meta = store.load_profile(profile)
    except Exception as e:
        return {"running": "", "error": f"could not load the profile {profile!r}: {e}"}
    if not corrs:
        return {"running": "", "error": f"the profile {profile!r} has no filters"}
    fs = next(iter(corrs.values())).fs
    # The same coverage check a pushed correction gets. It was only applied to requests that CARRY
    # filters -- a play-by-NAME was waved through on the grounds that the profile is resolved here,
    # and then nothing checked what it resolved to. So a 3-channel profile could be engaged on a
    # 5-output routing, leaving two speakers flat while their neighbours were corrected, which is
    # audible and silent in every log. Reported as playback reverting to a 2.1 correction on its own.
    gaps = _correction_gaps({"firs": {int(c): True for c in corrs}})
    if gaps:
        return {"running": "", "error":
                f"the profile {profile!r} has no filter for output(s) "
                + ", ".join(str(g + 1) for g in gaps)
                + ", which this routing marks as corrected -- it was designed for a different "
                  "speaker layout."}
    from . import hardware as _hardware
    _hw = _hardware.load()
    roles = {int(s.out): str(s.role) for s in _hw.strips} if getattr(_hw, "strips", None) else None
    gains, _ = inter_channel_align(corrs, fs, roles=roles)
    delays = {int(k): v for k, v in (meta.get("delays") or {}).items()}
    from . import loudness as _loud
    loud = (_loud.params(meta.get("loudness_ref", -20.0)) if meta.get("loudness") else None)
    # Low-frequency mode control travels with the profile: store.load_profile has already read
    # the drive FIRs back off disk. Without this the mode nulling was silently absent from
    # anything played on the appliance itself -- the room modes it was designed to cancel came
    # straight back, and nothing said so.
    lfm = meta.get("lf_modes") or meta.get("lf_mimo")
    lf = ({"crossover_hz": lfm.get("crossover_hz"), "delay_ms": lfm.get("delay_ms"),
           "invert": lfm.get("invert"), "firs": lfm["firs"]}
          if lfm and lfm.get("firs") else None)
    # Modal decay shaping travels with the profile, exactly as loudness and the LF drives do --
    # `store.save_profile` writes it into meta.json and it is part of the CORRECTION, not of
    # whoever pressed play. Without this a Pi-only resume played the profile with its shaping
    # missing, which is silent in every log and audible in the room: the reference appliance's
    # engaged profile carries a section for channel 4 and its running engine had none.
    caps = {int(k): v for k, v in (meta.get("cap") or {}).items()}
    pb = Playback(
        mode="corrected", fs=fs, n_channels=int(meta.get("n_channels", 2)),
        capture=STATE.capture, output=output, channel_gains=gains, channel_delays=delays,
        loudness=loud, lf=lf, profile=profile, cap=caps, makeup_db=STATE.makeup_db,
        firs={int(ch): (c.fir, c.taps, c.latency_samples) for ch, c in corrs.items()})
    d = pb.as_dict()
    _overlay_current_routing(d)     # devices, channel counts and capture from the appliance
    STATE.forget_format()               # ditto: a fresh start rebuilds the mixer from the routing
    STATE.profile_plays += 1            # every start is an audible gap; a fight shows as this climbing
    t = _local().start(Playback.from_dict(d))
    _restore_volume()
    _group_reconcile(bool(t.running and not t.error), STATE.volume_db)
    if t.running and not t.error:
        # The WHOLE playback, filters and all -- not just {mode, profile}. This file is not only
        # the resume snapshot: playback.corrections() and playback.lf_modes() read it to build
        # every SECONDARY card's engine, because a per-card engine is assembled outside the
        # correction pipeline and has nowhere else to learn what it should be applying.
        #
        # Remembering only the name silently stripped the subwoofer's engine back to a bare
        # lowpass -- no correction Conv and no mode-null drive -- while the mains engine, built
        # straight from this object, looked perfect. Which is the exact shape of the bug this
        # profile's mode nulling was supposed to fix.
        # `remember=False` for an AUTOMATIC substitution, which must not become sticky.
        #
        # The programme-width rule engages a different profile for as long as the programme is
        # that shape. It was careful not to touch `engaged.json` -- and that was not enough,
        # because a reboot resumes from THIS file instead. Measured 2026-09-20: the width rule
        # swapped to '7.1 FIR for 2.1' on stereo music, the name was written here, and after the
        # next restart the appliance resumed the substitution while engaged.json still read '7.1'
        # and the programme had gone back to 5.1. An automatic action had outlived its condition
        # and become the owner's setting through the back door.
        if remember:
            _remember_playback(d)
    if t.running and not t.error:
        STATE.running_profile = profile
    return {"running": t.running, "error": t.error}


def running_profile_view(owner: str) -> dict:
    """What profile the engine is running, and -- when it is not the owner's pick -- why.

    The remote named `engaged.json`'s profile as the one playing. That is the owner's SELECTION,
    and the width rule and the optical input's low-latency rule both substitute for it without
    touching it (deliberately: an automatic action must not overwrite a decision). So a stereo album
    ran "7.1 FIR for 2.1" under a page that said "7.1". The reason is given because a profile that
    changed by itself reads as a bug unless the page says which rule chose it.
    """
    from . import direct
    run = STATE.running_profile or ""
    # From the same rules that chose it, not from a memo of which rule last ran: `direct_profile`
    # is written by EVERY `_play`, so it named the width rule's pick as "the optical input's
    # low-latency profile" whenever that branch was reached.
    wanted = direct.wanted_profile(owner, STATE.programme_label) if owner else ""
    why = ""
    if run and owner and run != owner:
        if run == direct.profile_for(owner):
            why = "the optical input's low-latency profile"
        elif STATE.programme_label and run == direct.profile_for_width(STATE.programme_label, owner):
            why = "chosen automatically for this programme's width"
        else:
            why = "not the selected profile"
    # `wanted_profile` beside `running_profile` is the live check the 2026-09-27 fault needed: the
    # two disagreeing for longer than one arbiter tick means something undid the choice.
    return {"running_profile": run, "running_why": why, "wanted_profile": wanted,
            "profile_plays": int(STATE.profile_plays)}


def _group_reconcile(want: bool, volume_db=None) -> None:
    """Make the SECONDARY cards match the primary: playing when it plays, stopped when it does not,
    and tracking the master volume. A single-card system has no secondaries, so this is a no-op."""
    from . import export, plat
    engines = PLAY.engines()
    if len(engines) < 2 or not want:
        for _dev, eng in engines[1:]:
            if eng.running():
                eng.stop()
        return
    from . import hardware, sources
    cfg = hardware.load()
    corr, makeup = PLAY.corrections()
    lf = PLAY.lf_modes()          # this card's own mode-null drive, if the design made one
    caps = PLAY.cap_sections()    # ...and its modal decay shaping, for the same reason
    for i, (dev, eng) in enumerate(engines[1:], start=1):
        # `tee.fanout` RAISES when the appliance is asked for more engine cables than it has.
        # This used to be `_FANOUTS[i] if i < len(_FANOUTS) else _FANOUTS[-1]`, which handed a
        # second output card the FIRST card's cable: two engines on one `hw:` capture, which
        # admits one reader. Half the speakers go silent and every component reports success.
        try:
            cap = _tee.fanout("engine", i)
        except ValueError as e:
            eng.error = str(e)
            print(f"antinode: {e}", flush=True)
            continue
        # What the BUS carries -- from tee.bus_params, which owns that fact. Probing the fan-out
        # instead (what this used to do) asks a mirror: snd-aloop reflects back whoever opened the
        # subdevice first, so an engine that beat the tee there was handed its own stale guess,
        # confirmed it, and pinned the cable where the tee could no longer open it. That is how the
        # sub came to play an empty cable for a whole session after the program source changed.
        from . import devices as _dev, tee
        p = tee.bus_params()
        csr, capfmt = int(p.rate), _dev.camilla_format(str(p.format))

        def build(fmt, dev=dev, cap=cap, csr=csr, capfmt=capfmt, caps=caps):
            # `cap` is the CAPTURE DEVICE here and `caps` the modal sections -- adjacent names
            # for unrelated things, kept explicit in the signature so the closure cannot bind
            # the wrong one.
            return export.build_device_config(
                cfg, dev, corr, lf_modes=lf, cap_sections=caps, capture_device=cap,
                capture_samplerate=csr, capture_format=capfmt, playback_format=fmt,
                backend=plat.camilla_backend(), makeup_db=makeup)
        eng.start_config(build, dev, mode="group")
        if volume_db is not None and eng.running():
            try:
                eng.set_volume(volume_db)
            except Exception as e:
                # A secondary card that silently keeps its old level is the "one speaker louder
                # than the others" fault, and nothing else reports it.
                swallowed(f"group volume on {dev}", e)


def _reroute_mixer_only(live: dict, routing, dev: str, _only_out=None) -> dict:
    """`live` with ONLY its route mixer replaced, from `routing`. Everything else untouched.

    A routing change is a change to which input feeds which output. It is not a change to the
    correction, the crossovers, the level trims or the delays -- those are per-OUTPUT and have
    nothing to do with which source is playing.

    Rebuilding the whole processing instead is what broke it: `_hotswap_pipeline` asks
    `PLAY.corrections()` for the FIRs, and when that cannot answer it builds a config with none.
    So following the programme QUIETLY STRIPPED the room correction, the inter-channel trims and
    the delays, leaving bare crossovers -- heard as "the front speakers are weirdly muffled and
    the subwoofer is too strong", with the running chain showing `['hp_0', 'volume', 'limiter']`
    where it had been `['corr_0', 'hp_0', 'dly_0', 'volume', 'limiter']`.

    Splicing one key is also the smallest thing that can go wrong. The dest set is unchanged --
    only the sources per output move -- so the pipeline downstream still refers to the same
    channels.
    """
    import copy
    from . import export, plat
    built = export.build_device_config(
        routing, dev, {},
        capture_device=live["devices"]["capture"].get("device", "-"), capture_samplerate=None,
        capture_format=live["devices"]["capture"]["format"],
        playback_format=live["devices"]["playback"]["format"],
        backend=plat.camilla_backend(),
        out_channels=int(live["devices"]["playback"]["channels"]))
    out = copy.deepcopy(live)
    route = (built.get("mixers") or {}).get("route")
    if route is None:
        raise RuntimeError("the rebuilt routing has no route mixer")
    cap_ch = int((live.get("devices") or {}).get("capture", {}).get("channels") or 0)
    if cap_ch > 0:
        route.setdefault("channels", {})["in"] = cap_ch
    out.setdefault("mixers", {})["route"] = route
    return out


def _retrim_levels(live: dict, routing, dev: str, deltas: dict) -> dict:
    """`live` with ONLY its per-output level gains moved by `deltas` (logical channel -> dB).

    The same surgical spirit as `_reroute_mixer_only`, and for the same hard-won reason: rebuilding
    the whole processing asks `PLAY.corrections()` for the FIRs, and when that cannot answer it
    silently returns a config with none -- which is how following the programme once stripped the
    room correction and left bare crossovers. Splicing one number per channel cannot do that.

    A DELTA rather than an absolute, because `lvl_N` is already the sum of two things: the
    measurement's trim and the user's own offset. Nothing here needs to know the split -- moving
    the user's offset by d moves the sum by d, so the measurement is preserved untouched
    underneath, which is the whole point of having an offset rather than editing the measurement.

    A channel with no `lvl_N` yet (its gain was zero, so `_build_from_strips` emitted no filter)
    gets one inserted ahead of `volume`, where a level trim belongs: before the master fader and
    before the limiter that has to see the level it will actually be asked to hold.
    """
    import copy
    out = copy.deepcopy(live)
    filters = out.setdefault("filters", {})
    for st in routing.strips:
        d = float(deltas.get(int(st.out), 0.0) or 0.0)
        if abs(d) < 1e-6:
            continue
        try:
            sdev, ch = routing.resolved_output(st)
        except Exception as e:
            # A strip that cannot be resolved is a channel that silently keeps its old trim.
            swallowed("output trim: resolving a strip", e)
            continue
        if sdev != dev:
            continue                   # a strip on another card, whose engine gets its own pass
        key = f"lvl_{int(ch)}"
        f = filters.get(key)
        if f is not None:
            prm = f.setdefault("parameters", {})
            prm["gain"] = round(float(prm.get("gain") or 0.0) + d, 3)
            continue
        filters[key] = {"type": "Gain",
                        "parameters": {"gain": round(d, 3), "scale": "dB",
                                       "inverted": False, "mute": False}}
        for stage in (out.get("pipeline") or []):
            if stage.get("type") != "Filter" or int(ch) not in (stage.get("channels") or []):
                continue
            names = stage.setdefault("names", [])
            if key in names:
                break
            names.insert(names.index("volume") if "volume" in names else len(names), key)
            break
    return out


def _set_output_trim(out_ch: int, gain_db: float) -> dict:
    """Set one speaker's USER level offset, persist it, and hot-swap it in. {'error'|'gain_db'}.

    Persisted to the routing before the swap, not after: a level someone set by ear and lost to
    the next restart is worse than one that never moved, and the routing is where a per-speaker
    gain already lives -- `build_device_config` has always summed `strip.gain_db` with the
    measurement's trim, describing them as "the strip's number is the user's, this one is the
    measurement's". Only the user's half is touched here.
    """
    from . import hardware
    cfg = hardware.load()
    strip = next((st for st in cfg.strips if int(st.out) == int(out_ch)), None)
    if strip is None:
        return {"error": f"no output {out_ch}"}
    old = float(strip.gain_db)
    new = max(-30.0, min(12.0, float(gain_db)))
    strip.gain_db = new
    err = _local().put_config(cfg)
    if err:
        return {"error": err}
    if PLAY.primary.running():
        d = {int(out_ch): new - old}
        swap = PLAY.reroute(cfg, lambda live, routing, dev, _o=None:
                            _retrim_levels(live, routing, dev, d))
        if swap:
            return {"error": swap, "gain_db": new}
    return {"gain_db": new}


def passthrough_params(output: str = "") -> tuple:
    """`(fs, out_channels, in_channels)` for a passthrough start, DERIVED rather than assumed.

    Three call sites did `start("passthrough", 48000, 2, ...)`. Every one of those numbers is a
    fact about this appliance that it already knows, written down again as a constant -- the same class as the `fs`
    field D3 fixed, and inert only while everything is 48 kHz stereo.

    Neither is safe to assume here. The bus carries whatever the programme produces: AirPlay is
    44.1 kHz and shairport cannot be told otherwise, and an optical input relocks to whatever the
    TV sends. Handing CamillaDSP 48000 for a 44.1 kHz bus makes it resample by 8.8% -- everything
    plays sharp and fast -- or fail the open outright. And `2` asks an 8-channel DAC for two
    channels, which on a card with a shared DAI PINS it at two for every other stream as well
    (see the DAC8x note in AGENTS.md), so the *corrected* path is then stuck at stereo too.

    A third number was wrong in the same way and is returned here too: `in_channels`, which the
    call sites left at `Camilla.start`'s default of 2 while the bus on this appliance carries
    EIGHT. Asking an 8-channel cable for two is the mismatch that pins snd-aloop against the tee.

    All three are read from the machines that own them: `fs` and `in_channels` from
    `tee.bus_params()`, which owns what the bus carries, and `out_channels` from the CARD via
    `export._card_out_channels` -- not from the routing's strip count, because a strip is a
    logical output and the DAC wants its physical width (a sub on channel 0 of a stereo card
    still needs a 2-channel stream). That is the same distinction that put `cap_3_0` on the wrong
    speaker, so it is worth naming: `out_channels` is a HARDWARE width.

    Falls back to the old constants only where there is nothing to ask -- a first-boot host with
    no routing and no bus, rather than a running appliance.
    """
    from . import tee
    from .export import _card_out_channels
    fs, inch = 0, 0
    try:
        p = tee.bus_params()
        fs, inch = int(p.rate or 0), int(getattr(p, "channels", 0) or 0)
    except Exception:
        pass
    ch = 0
    try:
        ch = int(_card_out_channels(_output(output)) or 0)
    except Exception:
        pass
    return (fs or 48000, ch or 2, inch or 2)


def _output_trims() -> list:
    """Per-speaker level, split into the two numbers that set it, for the UIs to show together.

    `user` is the offset someone dialled by ear and `net` is what the engine is actually applying
    (the measurement's trim included). Showing only one of them is what made this hard to reason
    about: the routing view's GAIN knob read 0.0 while the rears were being held down 3.4 and
    6.7 dB by a trim the screen never mentioned.
    """
    from . import hardware
    try:
        cfg = hardware.load()
    except Exception:
        return []
    net = {}
    try:
        for _dev, eng in PLAY.engines():
            live = json.loads(eng.ws._cmd("GetConfigJson"))
            for k, v in (live.get("filters") or {}).items():
                if k.startswith("lvl_"):
                    net[int(k[4:])] = float((v.get("parameters") or {}).get("gain") or 0.0)
            break
    except Exception:
        net = {}
    rows = []
    for st in sorted(cfg.strips, key=lambda x: int(x.out)):
        try:
            _sdev, ch = cfg.resolved_output(st)
        except Exception:
            ch = None
        rows.append({"out": int(st.out), "name": str(st.name), "role": str(st.role),
                     "user": round(float(st.gain_db), 2),
                     "net": (round(net[ch], 2) if ch in net else 0.0)})
    return rows

