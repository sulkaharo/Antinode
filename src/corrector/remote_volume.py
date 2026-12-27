"""The appliance's master level: loading it, persisting it, and the knob that turns it.

Split out of `remote.py` (2780 lines) as one of three clusters that depend on nothing else in it.

**The appliance owns this number.** It has a physical knob on it and it survives a reboot, so
`volume.json` is the truth and every UI is a view of it -- pushing a laptop's saved -20 dB on
connect is what once dropped the Pi to near-silence a second after the app opened.

**Nothing here may write to disk from an input path.** The knob's evdev reader used to call
`_save_volume` on every detent, and the SD card charges ~37 ms of device time for an average
write, so a fast turn blocked the reader and events queued in the kernel buffer. Applying and
persisting both happen on `_volume_worker` now, and the persist is debounced to one write per
gesture: a power cut within two seconds of a turn loses the last level, which is cheaper than the
wear and the jitter.
"""
from __future__ import annotations

import json
import os
import threading

from . import plat
from .swallowed import swallowed
from .service_engine import PLAY
from .service_state import STATE

def _volume_path() -> str:
    from .store import home
    return os.path.join(home(), "volume.json")


def _load_volume() -> float:
    """The appliance's PERSISTED master level. It owns its own volume: the desktop reads this and
    reflects it, rather than imposing its default -- pushing a laptop's -20 dB on connect is what
    dropped the Pi to near-silence a second after the app opened ('the audio stopped')."""
    import json
    try:
        with open(_volume_path(), encoding="utf-8") as fh:
            return float(json.load(fh).get("db", 0.0))
    except (OSError, ValueError):
        return 0.0


def _load_makeup() -> float:
    """The appliance's PERSISTED makeup gain -- the other half of the level it plays at.

    It lives beside the master volume because it is the same kind of fact and lands in the same
    place: `export` builds the volume filter at `volume_db + makeup_db`. It was a DESKTOP slider
    persisted in the Mac's `settings.json` and sent with `/api/start`, so the appliance's own play
    path had nothing to set and defaulted to 0 -- and the same profile played at a different level
    depending on which machine pressed play. Shut the Mac down and reboot the Pi and the
    correction's clip-safety headroom stopped being recovered.

    Unlike the master volume it is NOT re-asserted after start: makeup is baked into the config at
    build time, so it has to be right when the config is built rather than nudged afterwards.
    """
    import json
    try:
        with open(_volume_path(), encoding="utf-8") as fh:
            return float(json.load(fh).get("makeup_db", 0.0))
    except (OSError, ValueError):
        return 0.0


def _save_volume(db: float, makeup_db: float | None = None) -> None:
    """Write the level file. Both fields, always -- a partial write loses the other one.

    `makeup_db=None` means "keep what is stored", which is what every volume-knob write wants; the
    knob has no opinion about makeup and must not zero it. Read-modify-write rather than a merge on
    the caller's side, so there is one place that knows the file has two fields in it.
    """
    import json
    try:
        keep = _load_makeup() if makeup_db is None else float(makeup_db)
        with open(_volume_path(), "w", encoding="utf-8") as fh:
            json.dump({"db": float(db), "makeup_db": keep}, fh)
    except OSError:
        pass


def _seed_master_volume() -> None:
    """Tell the engines the remembered level BEFORE anything plays.

    `Camilla.set_volume` remembers what it is told and re-asserts it as soon as its control socket
    comes up on the next spawn, which is what keeps a restart from beginning at unity. But the
    first spawn after a boot has never been told anything -- so it is told here, at startup, while
    nothing is playing yet. Cheap: with no engine running this only sets the remembered value.
    """
    try:
        PLAY.primary.master_db = float(STATE.volume_db)
    except Exception:
        pass


def _restore_volume() -> None:
    """Re-assert the remembered master level, and make sure nothing else is attenuating.

    Two controls, one level. CamillaDSP's fader is ours; an output card's own mixer is not, and it
    survives us -- this appliance's DAC came back from being switched off and on again at step 4 of
    7, a silent -18 dB, reported as "audio returned but volume dropped a lot". Analogue attenuation
    AFTER the correction has spent its digital headroom is the bad direction too: the listener
    turns the amplifier up and lifts the noise floor with it.

    Called from every path that starts playback, which is the one place that knows a device has
    just been opened. macOS has pinned its output to unity since the beginning; the appliance never
    did, and it is the one with a DAC a user can reach for.
    """
    try:
        PLAY.set_volume(STATE.volume_db)
    except Exception:
        pass
    try:
        from . import devices as _dev, hardware
        cfg = hardware.load()
        for dev in {getattr(st, "device", "") for st in (getattr(cfg, "strips", None) or [])}:
            if dev:
                _dev.pin_hardware_volume(dev)
        if getattr(cfg, "playback_device", ""):
            _dev.pin_hardware_volume(cfg.playback_device)
        # And which physical input of a multi-input card feeds the ADC. One ADC behind a selector,
        # so the device string cannot say -- and it arrived selected to Mic, with an unconnected
        # analogue input at +11 dB, reading as programme material with nothing playing.
        want = getattr(cfg, "capture_source", "")
        if want and getattr(cfg, "capture_device", ""):
            err = _dev.select_capture_source(cfg.capture_device, want)
            if err:
                print(f"  capture source: {err}", flush=True)
    except Exception:
        pass          # no routing, no mixer, not Linux: none of these is a reason not to play


#: How long to gather a burst before applying. Short enough to feel instant, long enough that a
#: turn of the knob is one ramp rather than a dozen.
_VOL_COALESCE_S = 0.03


#: How long the knob must be still before the level is written to disk. One write per gesture
#: instead of one per detent -- the card is the thing being protected here.
_VOL_PERSIST_AFTER_S = 2.0


#: The knob's own worker: it owns APPLYING the level and PERSISTING it, so neither happens on the
#: input reader thread.
#:
#: Both used to. Every detent did a websocket set_volume AND a synchronous file write, and the
#: write goes to an SD card measured at 37 ms of device time for an average operation -- so a fast
#: turn blocked the evdev reader, events queued in the kernel buffer, and the knob felt
#: intermittently laggy. Reported as "sometimes volume is applied instantly and sometimes it takes
#: time".
#:
#: Coalescing the APPLY matters separately: the engine's `volume_ramp_time` is 200 ms, so ten quick
#: detents used to chain ten ramps and the audible level trailed the hand. One apply per burst is
#: one ramp.
_VOL_WAKE = threading.Event()


def _volume_worker() -> None:
    """Apply and persist the master level off the input path. Runs for the life of the service."""
    import time as _t
    applied = saved = None
    dirty_at = 0.0
    while True:
        # Wake on a detent, but also tick, so a pending save still lands once the knob goes still.
        _VOL_WAKE.wait(0.5)
        _VOL_WAKE.clear()
        _t.sleep(_VOL_COALESCE_S)          # let a burst finish, then apply only its final value
        want = STATE.volume_db
        if want != applied:
            try:
                PLAY.set_volume(want)      # one master level across every card
            except Exception as e:
                # `applied` is set regardless, deliberately -- retrying a level that cannot be
                # applied would spin. But then the knob moves and the room does not, so the ONLY
                # evidence this happened is this line.
                swallowed("volume apply loop", e)
            applied = want
            dirty_at = _t.monotonic()
        if dirty_at and want != saved and _t.monotonic() - dirty_at >= _VOL_PERSIST_AFTER_S:
            _save_volume(want)             # the only SD write, and only once the hand has stopped
            saved = want
            dirty_at = 0.0


def _start_knob() -> str:
    """Wire a USB volume knob to the master fader, if one is present. What happened, for the log."""
    from . import knob as _knob
    from . import plat
    if not plat.IS_LINUX:
        return ""

    def step(delta_db):
        # The ONLY work on the reader thread: move the number and wake the worker.
        STATE.volume_db = _knob.clamp(STATE.volume_db + delta_db)
        _VOL_WAKE.set()

    def mute():
        if STATE.volume_db > _knob.MIN_DB:
            STATE.pre_mute_db = STATE.volume_db
            STATE.volume_db = _knob.MIN_DB
        else:
            STATE.volume_db = STATE.pre_mute_db
        _VOL_WAKE.set()

    threading.Thread(target=_volume_worker, daemon=True).start()
    STATE.knob = _knob.Knob(on_step=step, on_mute=mute)
    return STATE.knob.start()


def _normalise_card_volumes() -> None:
    """Raise every output card this routing drives to full hardware scale. Best-effort, and noisy
    in the log when it changes something, because it changes how loud the system is."""
    try:
        from . import devices as _dev, hardware
        cfg = hardware.load()
        if not getattr(cfg, "enabled", False):
            return
        for dev in cfg.output_devices():
            g = _dev.card_attenuation(dev)
            if g and float(g.get("db", 0.0)) <= -3.0:
                err = _dev.set_card_volume(dev, 100)
                print(f"  card volume: {dev} was {g['db']:.0f} dB, raised to full scale"
                      + (f" (failed: {err})" if err else ""), flush=True)
    except Exception:
        pass
