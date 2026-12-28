"""Get the program onto the bus, whatever the program happens to be.

The appliance has ONE bus: the snd-aloop cable `hw:Loopback,0,0` (written) / `hw:Loopback,1,0`
(read). The tee reads the bus and fans it out to the engines and the live tap. Everything
downstream of the tee cares only about the bus.

What varies is how the program GETS there:

* **AirPlay** writes the bus itself -- shairport-sync's output device is `plughw:Loopback,0,0`.
  Nothing else is needed, and nothing here runs.
* **A hardware input** (a sound card's line in) cannot write anywhere. So a feeder copies it onto
  the bus: the same `antinode-tee` binary in a one-output role.

  ⚠️ A DAC's optical socket is usually NOT one of these, and this project believed otherwise for a
  long time. Read the USB terminal descriptors before assuming, because the appliance's own mains
  DAC (SAVITECH 262a:9123) declares:

      IN  0x0101 USB Streaming      audio from the host
      IN  0x0603 Line Connector     an ANALOGUE line input
      OUT 0x0605 SPDIF interface    S/PDIF OUT, not in
      OUT 0x0101 USB Streaming      the capture endpoint the Pi reads

  There is no S/PDIF INPUT terminal. The capture endpoint carries the analogue line connector, so
  optical audio never reaches the host at all -- it is decoded to the DAC's own outputs and heard
  directly. That sounds identical to a working chain until someone changes the volume or engages a
  correction and nothing happens, which is exactly how it was eventually found: an evening of
  digital silence at every rate and format, through a USB reset and a reboot.
* **A measurement** writes the bus directly, with the feeder paused for the duration.

This inversion is the point. The tee's source used to FOLLOW the routing's capture device, which
made everything sharing the tee -- including measurement -- depend on where the music came from.
Measuring the speakers then required changing the program source, which is backwards: the sweep is
about the speakers and has nothing to do with what is playing. Reported as "I still get the
'excitation is injected to Loopback' error ... looks like the routing is not used".

Now the tee never moves. The bus is always its source, the fan-outs never change parameters, the
engines are never restarted by a source change, and a measurement is a pause of one child process
rather than a restart of the audio chain. The three attempts at doing this by switching the tee
mid-measurement are in the git history; each one silenced every output, because restarting the tee
closes the fan-outs and the engines' capture dies with them.

The feeder is a CHILD of the audio service rather than a systemd unit, deliberately: measurement
has to pause it precisely, and asking systemd would need root the service does not have.
"""
from __future__ import annotations

import os
import subprocess
import threading

#: The bus, from both ends. The tee reads the capture side; everything that produces program audio
#: writes the playback side.
BUS_WRITE = "hw:Loopback,0,0"
BUS_READ = "hw:Loopback,1,0"

#: The feeder writes through the PLUG layer, exactly as shairport does. The bus's parameters are
#: pinned by whoever opened it first (the tee), and adapting to them is what lets the tee stay put
#: across a source change instead of restarting to re-pin.
BUS_WRITE_PLUG = "plughw:Loopback,0,0"

#: A cable per streaming source, so nothing contends for the bus's single writer slot. shairport
#: used to write the bus DIRECTLY and so did the feeder, which is not a policy but a race: whoever
#: opened first won and the other was locked out. See docs/sources.md.
#:
#: 0 is the bus, 1-2 the engine fan-outs, 3 the live tap, 4-5 spare fan-outs for a third and fourth
#: output card (remote._FANOUTS). That leaves exactly these two, which is why they are at the top.
AIRPLAY_CABLE = 6
BLUETOOTH_CABLE = 7
AIRPLAY_WRITE_PLUG = f"plughw:Loopback,0,{AIRPLAY_CABLE}"
BLUETOOTH_WRITE_PLUG = f"plughw:Loopback,0,{BLUETOOTH_CABLE}"
AIRPLAY_READ = f"hw:Loopback,1,{AIRPLAY_CABLE}"
BLUETOOTH_READ = f"hw:Loopback,1,{BLUETOOTH_CABLE}"

#: UPnP/DLNA lives on a SECOND snd-aloop card, because the first one is full.
#:
#: The budget above fits exactly in snd-aloop's eight subdevices -- that is not a coincidence, it is
#: the reason the fan-outs and the cables were numbered the way they were. A third streaming source
#: therefore cannot be squeezed in, and the two ways to make room are both worse than a second
#: card: taking a spare fan-out removes a future output card silently, and renumbering breaks every
#: device string anyone has written down.
#:
#: `snd-aloop` takes an array of card parameters, so a second card costs one modprobe line and a
#: reboot. Referenced BY NAME (`Loopback2`) rather than by index, for the reason `devices.card_id`
#: exists: indices shuffle when a USB DAC is plugged in and names do not.
UPNP_CARD = "Loopback2"
UPNP_CABLE = 0                       # its own card, so it starts at 0 again
UPNP_WRITE_PLUG = f"plughw:{UPNP_CARD},0,{UPNP_CABLE}"
UPNP_READ = f"hw:{UPNP_CARD},1,{UPNP_CABLE}"

#: The TOSLINK optical input, on the second card for the same reason UPnP is: the first card's
#: eight subdevices are spoken for and the note above says why taking a spare fan-out or
#: renumbering would both be worse.
#:
#: Unlike every other source this one is not a receiver that happens to write ALSA -- there is no
#: daemon upstream of it. The whole path is ours: RP1 PIO samples GPIO12, `spdif-decode` recovers
#: the biphase-mark waveform, ffmpeg demuxes IEC 61937 and decodes AC-3, and the result is written
#: here as ordinary multichannel PCM. From this cable onwards it is indistinguishable from AirPlay.
#: See docs/toslink-hardware.md.
TOSLINK_CARD = "Loopback2"
TOSLINK_CABLE = 1
TOSLINK_WRITE_PLUG = f"plughw:{TOSLINK_CARD},0,{TOSLINK_CABLE}"
TOSLINK_READ = f"hw:{TOSLINK_CARD},1,{TOSLINK_CABLE}"

#: The sibling cable `spdif-out` writes for the visualisations (`--tap`). It carries exactly what
#: the engine's cable carries, and it exists so DIRECT mode can hand the engine's cable to
#: CamillaDSP while the feeder keeps the bus -- and therefore the spectrum, the bus meter and the
#: format follower -- alive. On the classic path nothing writes it.
TOSLINK_TAP_CABLE = 2
TOSLINK_TAP_WRITE_PLUG = f"plughw:{TOSLINK_CARD},0,{TOSLINK_TAP_CABLE}"
TOSLINK_TAP_READ = f"hw:{TOSLINK_CARD},1,{TOSLINK_TAP_CABLE}"

#: The sibling cable the analog-direct pipe tee writes for the visualisations and bus meter.
#: When analog direct captures the ADC8x directly (e.g. HDMI extractor -> ADC8x), CamillaDSP is fed
#: over stdin from `antinode-tee` while this cable receives a non-blocking copy so the live
#: spectrum, touch display, Studio Web UI, and 8-channel format follower stay live even when
#: TOSLINK is silent or disconnected.
ANALOG_TAP_CABLE = 3
ANALOG_TAP_WRITE_PLUG = f"plughw:{TOSLINK_CARD},0,{ANALOG_TAP_CABLE}"
ANALOG_TAP_READ = f"hw:{TOSLINK_CARD},1,{ANALOG_TAP_CABLE}"

#: Arbiter state. Kept here rather than in `arbiter` so that module stays a pure function of its
#: arguments and can be reasoned about without a running appliance.
_HOLDING = ""
_HELD_UNTIL = 0.0
_ACTIVE_SINCE: dict = {}
_LAST_WHY = ""

_LOCK = threading.Lock()
_PROC: subprocess.Popen | None = None
_SOURCE = ""            # what the running feeder is copying, "" when none is needed
_PAUSED_FROM = ""       # remembered across a measurement
#: Monotonic deadline until which the bus is HELD for a measurement, or 0.0. Separate from
#: `_PAUSED_FROM`, which only remembers what to RESTART -- there may be nothing to restart and the
#: bus must still be held. See `pause()`.
#:
#: A DEADLINE rather than a flag, because the holder can die. On 2026-09-06 the desktop crashed
#: part-way through a measurement and the appliance was silent afterwards; a hold with no expiry
#: turns any client that never sends `measure_release` -- a crash, a closed laptop, a dropped
#: wifi link -- into an appliance that plays nothing until someone restarts the service. Every
#: burst refreshes it, so a real measurement never expires under itself.
_HELD_UNTIL_MEAS = 0.0
#: How long one hold lasts without being refreshed. Comfortably longer than the longest single
#: write the excitation makes (a staggered sweep across every output, tens of seconds) and short
#: enough that a dead client costs minutes rather than an evening.
MEASURE_HOLD_S = 300.0


def binary() -> str:
    """The antinode-tee binary, which is also the feeder. "" when it is not installed."""
    for p in (os.path.expanduser("~/.corrector/bin/antinode-tee"),
              "/usr/local/bin/antinode-tee", "/usr/bin/antinode-tee"):
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return ""


def wanted(capture_device: str) -> str:
    """The hardware device the routing has selected as the program input, or "".

    "" for a loopback capture: cable 0 IS the bus, and copying it to itself is a feedback loop that
    presents as a hang. A streaming source lives on its own cable and reaches the bus through the
    arbiter, not through this.
    """
    from . import devices as _dev
    a = _dev.address(capture_device or "")
    if a is None or a.is_loopback:
        return ""
    return f"hw:{a.card_id},{a.device}"


def sources(capture_device: str, now: float | None = None) -> list:
    """Everything that could be playing, with what each is doing right now.

    Activity is read from the kernel -- whether a streaming daemon has its cable open -- rather than
    from shairport's metadata pipe or bluez's D-Bus. That keeps this working across upgrades of
    either and needs nothing installed to ask the question. See `devices.stream_open`.
    """
    import time as _t
    from . import arbiter
    from . import devices as _dev
    from . import direct as _direct
    now = _t.monotonic() if now is None else now
    out = []
    analog_tap_open = (
        _direct.analog_wanted()
        and _dev.stream_open(ANALOG_TAP_WRITE_PLUG.replace("plughw:", "hw:"), direction="p")
    )
    for name, kind, read, write in (("AirPlay", "airplay", AIRPLAY_READ, AIRPLAY_WRITE_PLUG),
                                    ("Bluetooth", "bluetooth", BLUETOOTH_READ, BLUETOOTH_WRITE_PLUG),
                                    ("UPnP", "upnp", UPNP_READ, UPNP_WRITE_PLUG),
                                    # The optical input is a stream like the rest from here on: the
                                    # `antinode-spdif` bridge writes its cable, and this loop asks
                                    # the same two questions of it as of the others. What is
                                    # different is upstream, not here -- there is no receiver
                                    # daemon, the whole front end is ours (docs/toslink-hardware.md).
                                    # DIRECT MODE: the engine may hold cable 1 exclusively, in
                                    # which case every OTHER reader of the optical input -- this
                                    # loop's signal probe and the feeder the decision starts --
                                    # has to use the tap instead. Substituted here, once, because
                                    # `pick_now` builds the decision from this very list, so the
                                    # probe and the feeder cannot end up disagreeing about which
                                    # cable the optical input is.
                                    #
                                    # Doing it per-consumer instead is what went wrong: the feeder
                                    # was moved to the tap and the probe was not, so `peak_dbfs`
                                    # tried to open a device CamillaDSP was holding, read silence
                                    # from the EBUSY, and the arbiter concluded the TV was off --
                                    # while a film was audibly playing through that exact cable.
                                    # The bus then had no writer, so the meter, the spectrum and
                                    # the format follower all went blind at once.
                                    ("TOSLINK", "toslink",
                                     _direct.feeder_source(TOSLINK_READ), TOSLINK_WRITE_PLUG)):
        # The PLAYBACK side specifically. snd-aloop mirrors a cable's two ends, so asking about
        # "either" end means the feeder's own READING of the cable answers yes -- the arbiter then
        # detects itself, the source never looks idle, and it can never hand the bus back. Observed
        # exactly that: the tone stopped, and cable 6 still reported streaming because the feeder
        # was still copying it. The question is only ever "is a WRITER there".
        # The writer's end of this source's cable, derived from the cable itself rather than
        # rebuilt from a card name and a number -- UPnP is on a different CARD, and a formatter
        # that assumed "Loopback" would have asked about the wrong device and always answered no.
        live = _dev.stream_open(write.replace("plughw:", "hw:"), direction="p")
        # THE OPTICAL INPUT IN DIRECT MODE IS DIFFERENT, and treating it like the others is a
        # feedback loop rather than a nuance.
        #
        # The level gate below exists because a streaming daemon can hold a cable open while
        # sending digital silence -- a paired laptop does exactly that, and it took the bus
        # permanently. The optical bridge is not like that: `spdif-out` writes this cable only
        # while it has a locked S/PDIF signal, so "the writer is open" already means "the
        # television is on". A quiet passage in a film is not the TV going away.
        #
        # And in direct mode the gate cannot be asked honestly anyway. The probe reads the tap,
        # which the feeder holds while it runs, so `_has_signal` falls through to the BUS level --
        # and the bus is what the feeder itself fills. One transient "silent" stops the feeder, the
        # bus dies, the meter goes stale, and the format follower loses the levels it steers by and
        # falls back to the engine's own, which is the circularity that has stranded this appliance
        # before. Measured on 2026-09-19: the feeder stopped and restarted repeatedly with direct
        # mode on and not once with it off, and the owner heard the routing move each time.
        #
        # ANALOG DIRECT NEEDS THE SAME EXCEPTION, and did not get it. `applies_to(TOSLINK_READ)` is
        # False whenever analog direct is on (the engine is on the ADC, not the optical cable), so
        # the optical input fell straight back into the loop above. It is the SAME loop: the feeder
        # still copies the tap onto the bus for the spectrum, the bus meter and the format follower,
        # so the probe still finds the tap held and reads the bus the feeder fills. Measured
        # 2026-09-26 with `spdif-out` locked throughout: "TOSLINK is streaming" at 21:01:01,
        # "nothing is streaming" at 21:01:38, and every graph dark over a healthy optical input.
        # The reason for the exception -- `spdif-out` writes only while locked -- holds in both.
        #
        # Safe for lip sync: TOSLINK is not in `ANALOG_YIELDS_TO`, so winning the bus here feeds
        # the graphs and never takes the engine off the ADC.
        if kind == "toslink" and analog_tap_open:
            # In analog direct, when the ADC pipe tee is writing the live ADC tap cable, the bus
            # should carry the real 0-ms-lag 8-channel ADC audio rather than the TV's 165-ms-lagged
            # (or silent/ACQUIRING) optical copy.
            live = False
        elif live and kind == "toslink" and (_direct.applies_to(TOSLINK_READ)
                                             or _direct.analog_wanted()):
            pass                       # the writer being open IS the signal; no level gate
        elif live:
            # Open is necessary but not sufficient. bluealsa-aplay opens its cable when a phone
            # CONNECTS, and a Mac paired to the appliance streams digital silence for as long as it
            # is connected -- so an idle laptop took the bus permanently and the selected hardware
            # input never played again. A source counts as playing only if it is making sound.
            live = _has_signal(name, read, now)
        if live and name not in _ACTIVE_SINCE:
            _ACTIVE_SINCE[name] = now          # when it STARTED, which is what breaks a tie
        elif not live:
            _ACTIVE_SINCE.pop(name, None)
        out.append(arbiter.Source(name=name, kind=kind, device=read, active=live,
                                  since=_ACTIVE_SINCE.get(name, 0.0)))
    hw = wanted(capture_device)
    if analog_tap_open:
        # In analog direct, the engine's pipe tee holds the ADC card exclusively and copies it
        # onto ANALOG_TAP_READ. Use that tap cable as the hardware fallback even when hardware.json
        # names the ADC card as capture_device (trying to open hw:sndrpihifiberry directly would
        # fail with EBUSY and leave the bus, spectrum tap, and touch display dark).
        analog_a = _dev.address(_direct.analog_device() or "")
        hw_a = _dev.address(hw) if hw else None
        same_card = bool(
            analog_a and hw_a
            and (analog_a.card_id or analog_a.card) == (hw_a.card_id or hw_a.card)
        )
        if not hw or same_card:
            out.append(arbiter.Source(name="Analog (ADC)", kind="hardware",
                                      device=ANALOG_TAP_READ))
            return out
    if hw:
        label = _dev.address(hw)
        out.append(arbiter.Source(name=(label.card_id if label else hw) or hw,
                                  kind="hardware", device=hw))
    return out


#: When each stream was last heard making sound, and the level that decided it.
_HEARD: dict = {}
_LAST_LISTEN: dict = {}
_PENDING: dict = {}

#: How long a source counts as "making sound" after it last did. Covers the gap between tracks and
#: the pause inside one, without which the arbiter would drop a stream on every quiet passage.
HEARD_FOR_S = 8.0

#: How often a cable is sampled. Listening costs an `arecord` and ~0.1 s, so not every tick.
LISTEN_EVERY_S = 2.0


def _has_signal(name: str, read_device: str, now: float) -> bool:
    """Is this stream actually making sound? Remembered, because listening is not free.

    The cable we are CURRENTLY feeding cannot be sampled -- the feeder holds it -- so its answer
    comes from the engines, which report the level of the bus they are reading. Every other cable
    is free and can be listened to directly.
    """
    from . import devices as _dev
    if now - _LAST_LISTEN.get(name, -1e9) >= LISTEN_EVERY_S:
        _LAST_LISTEN[name] = now
        if read_device == source():
            lvl = _bus_level()                 # we hold it; ask the engines what they hear
            if lvl is None:
                # The engines could not be asked -- they are restarting, or a measurement has
                # them. That is NOT evidence of silence, and treating it as such is how a
                # perfectly good stream loses its hold: the source goes inactive, the arbiter
                # switches to the hardware input, the feeder restarts (a hard gap in the audio),
                # the cable is free again, the next listen hears the stream and it switches back.
                # Observed flapping every ~13 s while the engines were being restarted, with the
                # music glitching once per switch. No evidence means no change.
                return (now - _HEARD.get(name, -1e9)) < HEARD_FOR_S
        else:
            lvl = _dev.peak_dbfs(read_device)
        # Two consecutive listens, not one. A single loud reading is how a stale ring buffer or a
        # transient starts a switch; two of them a couple of seconds apart is programme material.
        if lvl > _dev.SILENCE_DBFS:
            if _PENDING.get(name):
                _HEARD[name] = now
            _PENDING[name] = True
        else:
            _PENDING[name] = False
    return (now - _HEARD.get(name, -1e9)) < HEARD_FOR_S


def _bus_level() -> float | None:
    """The loudest thing on the BUS, dBFS, or None if nothing can say.

    None and -200.0 are different answers and the caller must not conflate them: -200 means the
    bus was measured and is silent, None means there was nobody to ask. Returning a very
    quiet NUMBER for "unknown" made every engine restart look like the programme stopping.

    **The bus meter first, the engine only while the engine is ON the bus.** This asked the
    engines alone, which was the same reading until analog direct: there the engine captures the
    ADC, so the gate for the cable being fed onto the bus read the HDMI extractor instead. Right by
    coincidence while that cable was the TV's copy of the same programme; circular the moment a
    stream can take the engine off the ADC, because the stream's liveness would then depend on
    where the engine is. `remote_telemetry._input_levels` already prefers the meter, for the
    format follower's version of this trap.
    """
    try:
        from .service_state import STATE
        lv = STATE.bus.levels() if STATE.bus is not None else None
        if lv:
            return max(float(x) for x in lv)
        from . import direct
        if direct.input_kind(STATE.direct_capture or STATE.capture) == "analog":
            return None                        # the engine hears the ADC: no evidence about the bus
        from .remote import PLAY
        rms = (PLAY.levels() or {}).get("capture_rms") or []
        return max(float(x) for x in rms) if rms else None
    except Exception:
        return None


def tick(capture_device: str, now: float | None = None) -> str:
    """Make the bus carry whatever should be playing. What changed, for the log; "" when nothing.

    The arbiter decides and this executes, which is the whole split: the decision is a pure function
    with tests, and the part that opens devices has no opinions.
    """
    global _HOLDING, _HELD_UNTIL, _LAST_WHY, _LAST_KIND
    import time as _t
    from . import arbiter
    if _t.monotonic() < _HELD_UNTIL_MEAS:
        return ""                              # a measurement owns the bus; see pause()
    now = _t.monotonic() if now is None else now
    decision, held = pick_now(capture_device, now)
    _HELD_UNTIL = held
    _HOLDING = decision.name if (decision.source and decision.source.is_stream) else ""
    _LAST_KIND = decision.source.kind if decision.source else ""
    # DIRECT MODE needs no substitution here: `sources()` already named the tap, and `pick_now`
    # builds the decision from that list, so `decision.device` IS the cable the feeder should open.
    #
    # Worth saying why it is not done here, since here is the obvious place. `_start` records the
    # device it opened and the line below compares that recording against the decision to answer
    # "is the right thing already playing". Translate anywhere downstream of the decision -- inside
    # `_start` above all -- and those two are permanently unequal, so every tick looks like a
    # change; the tick runs twice a second, so the feeder gets torn down and rebuilt at 2 Hz
    # forever. The substitution has to happen before the decision is formed, not after.
    want = decision.device
    if want == source():
        _LAST_WHY = decision.why
        return ""
    _LAST_WHY = decision.why
    if not want:
        _stop()
        return f"program feeder stopped -- {decision.why}"
    note = _start(want)
    return f"{note} -- {decision.why}" if note else ""


def pick_now(capture_device: str, now: float | None = None) -> tuple:
    from . import arbiter
    return arbiter.pick(sources(capture_device, now), now if now is not None else _monotonic(),
                        holding=_HOLDING, held_until=_HELD_UNTIL)


def _monotonic() -> float:
    import time as _t
    return _t.monotonic()


def why() -> str:
    """The arbiter's reason for the current source, for the UI and the log."""
    return _LAST_WHY


#: The KIND of the arbiter's last winner, "" when nothing won. Recorded by `tick`, where the
#: decision is formed, so a reader cannot re-derive it from a device string and get the units wrong
#: (`_live_source_device` in direct.py is the history of that mistake).
_LAST_KIND = ""


def winner_kind() -> str:
    """What kind of source owns the bus: "airplay", "bluetooth", "upnp", "toslink", "hardware" or "".

    Read by `direct.engine_capture` in analog direct, where a stream winning the bus is the reason
    to take the engine off the ADC. Independent of the engine's capture by construction -- every
    liveness input to the decision reads a cable or the bus meter, never the engine -- which is what
    keeps that move from feeding back into the decision that caused it.
    """
    return _LAST_KIND


def running() -> bool:
    with _LOCK:
        return _PROC is not None and _PROC.poll() is None


def source() -> str:
    """What the running feeder is copying, or ""."""
    with _LOCK:
        return _SOURCE if (_PROC is not None and _PROC.poll() is None) else ""


def ensure(capture_device: str) -> str:
    """Make the bus carry whatever should be playing. What happened, for the log.

    Now a synonym for one arbiter tick: the routing's capture device is no longer THE source, it is
    the fallback among several, and which one plays is a question that has to be re-asked whenever a
    stream starts or stops rather than only when a config is saved. Starting or stopping the feeder
    interrupts the program, so a tick that changes nothing writes nothing -- the common case.
    """
    return tick(capture_device)


def pause() -> str:
    """Stop the feeder for a measurement, remembering what to bring back. '' or why not.

    The bus admits ONE writer, so the excitation cannot share it with the program. Where the
    program is AirPlay there is no feeder and nothing happens here -- shairport simply is not
    playing during a measurement, and if it is, the excitation gets EBUSY and says so.

    The hold is unconditional, which is the point: `tick()` runs twice a second and would otherwise
    start a feeder underneath the sweep.
    """
    global _PAUSED_FROM, _HELD_UNTIL_MEAS
    import time as _t
    # HOLD FIRST, and hold whether or not a feeder happens to be running. The hold is a statement
    # about the BUS, not about a process.
    #
    # This used to return early when `source()` was empty, so a measurement that began in the
    # moment between the arbiter stopping one feeder and starting the next held nothing at all --
    # and the arbiter runs twice a second, so it would start a feeder part-way through, take the
    # bus, and the next burst got `Device or resource busy`. Intermittent by construction: it
    # depended on where the 0.5 s tick fell. Measured 2026-09-06 as one failed segment in about
    # twenty, which in a real calibration is one aborted sweep per run.
    _HELD_UNTIL_MEAS = _t.monotonic() + MEASURE_HOLD_S
    cur = source()
    if not cur:
        return "held the bus for the measurement (no program feeder was running)"
    _PAUSED_FROM = cur
    _stop()
    return f"paused the program feeder ({cur}) for the measurement"


def held_for_measure() -> bool:
    """True while a measurement holds the bus (`pause()` until `resume()` or deadline)."""
    import time as _t
    return _t.monotonic() < _HELD_UNTIL_MEAS


def resume() -> str:
    """Put the feeder back after a measurement."""
    global _PAUSED_FROM, _HELD_UNTIL_MEAS
    # Release the hold FIRST, so the arbiter is free again even when there was nothing to restart.
    # Leaving it set would silence every source until the hold expired.
    _HELD_UNTIL_MEAS = 0.0
    if not _PAUSED_FROM:
        return ""
    src, _PAUSED_FROM = _PAUSED_FROM, ""
    return _start(src)


def _width_args(src: str) -> list:
    """`-c N` for the feeder, N being the source CARD's full width. [] when it cannot be asked.

    Left to the tee's own negotiation, this landed on 2 -- and on a card whose capture and playback
    share one DAI, that 2 is not a local choice. It pins the whole card, in BOTH directions, for as
    long as the feeder holds it: the 8xOUT HAT's eight outputs became two, `--dump-hw-params`
    reported "CHANNELS: 2" to everyone who asked, and the engine could not open the 5 channels a
    4.1 routing needs -- `snd_pcm_hw_params_set_channels ... Invalid argument (22)`, with the
    appliance silent and the card looking like a stereo DAC.

    So the width is chosen deliberately and widely rather than negotiated narrowly. Widest is the
    right default in both directions at once: it is the only value that cannot cost an output, the
    routing is free to leave the channels it does not use silent, and on a multichannel input (a
    5.1 feed into the HAT's own ADC) it is what the program actually needs anyway.

    Hardware sources only. A loopback source is AirPlay, whose parameters are policy rather than a
    measurement -- see `tee._bus_params` -- and `_start` is never called for one.
    """
    from . import devices as _dev
    a = _dev.address(src)
    if a is None or a.is_loopback:
        return []
    n = _dev.card_channels(a.card_id or a.card, capture=True)
    return ["-c", str(int(n))] if n > 0 else []


def _start(src: str) -> str:
    global _PROC, _SOURCE
    exe = binary()
    if not exe:
        return "the antinode-tee binary is not installed, so a hardware source cannot reach the bus"
    _stop()
    # Flags BEFORE the positionals. antinode-tee takes "[flags] <source> <output>..." and stops
    # reading options at the first non-option, so `-c 8` appended after the devices was silently
    # ignored -- and worse, was a candidate for being read as two more OUTPUT device names. The
    # tee's own invocation in the unit file has always had this order; this one did not, because
    # it never passed a flag before.
    cmd = [exe] + _width_args(src) + [src, BUS_WRITE_PLUG]
    try:
        with _LOCK:
            # stderr to OUR stderr, which systemd puts in the journal. It used to go to DEVNULL,
            # so a feeder that opened its devices and then never moved a sample said nothing at
            # all: the process was alive, the arbiter was satisfied, and the room was silent with
            # no way to ask why. antinode-tee names the device and the errno when an open fails --
            # that message is the whole point of having it.
            _PROC = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
            _SOURCE = src
    except Exception as e:
        return f"could not start the program feeder ({src} -> the bus): {e}"
    return f"program feeder: {src} -> {BUS_WRITE}"


def _stop() -> None:
    global _PROC, _SOURCE
    with _LOCK:
        p, _PROC, _SOURCE = _PROC, None, ""
    if p is None:
        return
    try:
        p.terminate()
        p.wait(timeout=3.0)
    except Exception:
        try:
            p.kill()
            p.wait(timeout=2.0)
        except Exception:
            pass
