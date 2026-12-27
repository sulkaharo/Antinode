"""What the appliance reports about itself while it plays: the tap, the meters, the servo.

Split out of `remote.py`. It depends on nothing else in that module.

**An instrument must not become the fault.** Everything here runs while audio is flowing, so it
touches neither the filesystem nor `stderr` on any path a frame can reach, and the per-frame cost
of building a live frame is itself measured (`_LIVE_COST`) rather than assumed -- the tee was once
86% of every log line on this system before its reporting was aggregated onto a slow tick.

**One tap, however many clients are watching.** ALSA will not hand the same capture hardware to a
second process, so the monitor is reference-counted rather than started per client.
"""
from __future__ import annotations

import json
import os

from . import tee as _tee
from .service_engine import PLAY
from .service_state import STATE

# One shared tap, however many clients are watching: opening the capture device twice is
# either impossible or a second copy of the same audio.
#
# ⚠️ On Linux, CamillaDSP already holds the capture device, and ALSA will not hand the same
# hardware to a second process. Either configure an ALSA `dsnoop` device and point both at
# it, or accept that live meters are unavailable while playback runs. macOS aggregate and
# virtual devices (BlackHole) allow multiple readers, so this Just Works there.
_TAP_LOCK = __import__("threading").Lock()


def _tap_acquire(fs: int = 48000):
    """A SpectrumMonitor on the tap device, started on the first client.

    On the appliance this reads its OWN loopback fanout from the tee (STATE.tap_capture, e.g.
    hw:Loopback,1,2) -- a private single-reader capture, so the sample-graphs get real audio
    without sharing a ring with the engine (which reads a different fanout). Older builds pointed
    the tap at the engine's capture directly, where snd-aloop handed it an empty subdevice and
    every graph stayed dark; the tee is what fixed that. The tap opens at the loopback's NATIVE
    rate (44.1k for AirPlay), not a nominal 48k, so arecord's params match the device."""
    from .monitor import SpectrumMonitor
    from . import sources
    dev = STATE.tap_capture or STATE.capture
    native = sources.loopback_native(dev)
    tfs = native[0] if native else fs
    with _TAP_LOCK:
        if STATE.tap is None:
            t = SpectrumMonitor(dev, tfs)
            if not t.start():
                return None
            STATE.tap = t
        STATE.tap_clients += 1
        return STATE.tap


def _tap_release() -> None:
    """Drop a client, closing the device when the last one goes."""
    with _TAP_LOCK:
        STATE.tap_clients = max(0, STATE.tap_clients - 1)
        if STATE.tap_clients == 0 and STATE.tap is not None:
            try:
                STATE.tap.stop()
            except Exception:
                pass
            STATE.tap = None


#: Where the telemetry frame's time goes, accumulated. Read (and reset) via /agent/stacks.
_LIVE_COST = {"spectrum": 0.0, "gonio": 0.0, "outputs": 0.0, "encode": 0.0, "frames": 0}

#: How often the STAGE descriptor (names, angles, which speakers are driven) is rebuilt, s. It reads
#: hardware.json and the follower's state, which change on a human timescale; the levels it indexes
#: go out on every frame.
STAGE_LAYOUT_S = 1.0


def stage_layout(cfg) -> tuple:
    """(descriptor, where) for the panel's STAGE view, or (None, []) with no routing.

    `descriptor` is what the panel needs to DRAW the room, sent only when it changes:

        n    speaker names, in logical output order
        a    angle in degrees (0 ahead, + right) or None -- `display_constants.SPEAKER_ANGLES`
        sub  True for a sub: drawn as a pad, never counted in the direction
        on   whether the programme is driving it -- `_driven_outputs`, the one owner
        w    the dot's weight: ITU-R BS.1770's 1.41 for a surround, 1.0 in front, None for a sub

    `where` is [(logical output, device, hardware channel)] in the same order, from
    `playback.output_channels`, so every frame's levels line up with the names.
    """
    from .display_constants import (SPEAKER_ANGLES, STAGE_SURROUND_FROM_DEG,
                                    STAGE_SURROUND_WEIGHT)
    from .playback import output_channels
    from .remote_srcfmt import _driven_outputs
    if not getattr(cfg, "enabled", False):
        return None, []
    strips = {int(st.out): st for st in cfg.strips if st.acoustic}
    where = sorted((o, d, c) for o, d, c in output_channels(cfg) if o in strips)
    driven = _driven_outputs(cfg)
    names = [strips[o].label() for o, _d, _c in where]
    subs = [strips[o].role == "sub" for o, _d, _c in where]
    angles = [None if sub else SPEAKER_ANGLES.get(n.upper()) for n, sub in zip(names, subs)]
    desc = {"n": names,
            "a": angles,
            "sub": subs,
            "on": [o in driven for o, _d, _c in where],
            "w": [None if a is None else (STAGE_SURROUND_WEIGHT if abs(a) >= STAGE_SURROUND_FROM_DEG
                                          else 1.0) for a in angles]}
    return desc, where


#: Kinds of programme channel, as the panel receives them in the "p" descriptor.
KIND_FRONT, KIND_CENTRE, KIND_LFE, KIND_SURROUND = 0, 1, 2, 3


def programme_layout(cfg) -> tuple:
    """(descriptor, bus channel indices) for the PROGRAMME's channels, or (None, []).

    What the HAZE view draws and the dialogue readout reads: the source's own channels as they
    arrive on the bus, before any routing or correction. Only channels the routing has given a
    recognised role (FL FR C LFE RL RR SL SR).

        n    role names
        a    where that channel images, degrees, or None for the LFE -- `PROGRAMME_ANGLES`, with
             RL/RR moved to the backs when the stream also carries SL/SR
        k    KIND_FRONT / KIND_CENTRE / KIND_LFE / KIND_SURROUND
        on   whether the format follower counts it as part of the programme. A stereo album in a
             5.1 wrapper has a centre channel that is present and silent; `on` is what stops the
             dialogue readout calling that "buried".
    """
    from .display_constants import PROGRAMME_ANGLES, PROGRAMME_BACK_DEG, STAGE_SURROUND_FROM_DEG
    from .srcformat import INPUT_ROLE_SET
    if not getattr(cfg, "enabled", False):
        return None, []
    idx, roles = [], []
    for i in range(int(cfg.inputs)):
        r = str(cfg.input_role(i) or "").upper()
        if r in INPUT_ROLE_SET:
            idx.append(i)
            roles.append(r)
    if not idx:
        return None, []
    backs = "SL" in roles or "SR" in roles
    angles, kinds = [], []
    for r in roles:
        if r == "LFE":
            angles.append(None)
            kinds.append(KIND_LFE)
            continue
        a = PROGRAMME_ANGLES.get(r)
        if backs and r in ("RL", "RR"):
            a = -PROGRAMME_BACK_DEG if r == "RL" else PROGRAMME_BACK_DEG
        angles.append(a)
        kinds.append(KIND_CENTRE if r == "C" else
                     KIND_SURROUND if a is not None and abs(a) >= STAGE_SURROUND_FROM_DEG else
                     KIND_FRONT)
    act = set(STATE.format_active) if STATE.format_active else set(idx)
    return {"n": roles, "a": angles, "k": kinds, "on": [i in act for i in idx]}, idx


def dialogue_levels(chan_db, desc, idx) -> tuple:
    """(centre dBFS, surround dBFS) from per-bus-channel levels, or None for either that does not
    apply: no centre in the programme, or no surrounds. The surround figure is the POWER mean of
    the surround channels in play, so one loud rear is not averaged away in decibels."""
    if not desc or chan_db is None:
        return None, None
    lv = {i: chan_db[i] for i in idx if 0 <= i < len(chan_db)}
    centre = surround = None
    sur = []
    for i, k, on in zip(idx, desc["k"], desc["on"]):
        if not on or i not in lv:
            continue
        if k == KIND_CENTRE:
            centre = lv[i]
        elif k == KIND_SURROUND:
            sur.append(10.0 ** (lv[i] / 10.0))
    if sur:
        import math
        surround = round(10.0 * math.log10(sum(sur) / len(sur) + 1e-12), 1)
    return centre, surround


def stage_levels(where: list, per_device: dict) -> tuple:
    """([rms dBFS or None], [peak dBFS or None]) in `where`'s order.

    `per_device` is {device: CamillaDSP `GetSignalLevels` value}. None means that card reported
    nothing, which the panel draws as "no reading" -- never as silence.
    """
    rms, peak = [], []
    for _o, dev, ch in where:
        lv = per_device.get(dev) or {}
        r, p = lv.get("playback_rms") or [], lv.get("playback_peak") or []
        rms.append(round(float(r[ch]), 1) if 0 <= ch < len(r) else None)
        peak.append(round(float(p[ch]), 1) if 0 <= ch < len(p) else None)
    return rms, peak


def live_frames(tap, fs: int, hz: float = 15.0, haze: bool = False):
    """Yield NDJSON telemetry frames forever. One line per frame.

    15 Hz, not the renderer's 240 rows/s: the spectrogram already duplicates the current
    spectrum when a row is due and none arrived, so a slower feed costs no smoothness. It was 30,
    and halving it is the single biggest lever on the cost of having the graphs open -- most of
    which is not arithmetic but CONTENTION with the tap's reader thread for the ring lock and the
    GIL. Measured: 543 us for a frame's spectrum with the thread to itself against 1198 us in
    service, so two thirds of it is waiting, and waiting halves with the rate exactly as compute
    does. The
    spectrum is resampled onto a fixed log grid, which is sent once at the head and never
    again — see runtime.WIRE_BANDS for why the full FFT grid is not worth its bandwidth.
    """
    import base64
    import time
    import numpy as np
    from .runtime import log_grid
    grid = log_grid(fs)
    first = True
    period = 1.0 / max(1.0, hz)
    stage_desc, stage_where, stage_engines, stage_next, stage_sent = None, [], [], 0.0, None
    prog_desc, prog_idx, prog_sent = None, [], None
    while True:
        t0 = time.monotonic()
        frame = {}
        if first:
            frame["f"] = base64.b64encode(grid.tobytes()).decode()
            first = False
        if t0 >= stage_next:
            stage_next = t0 + STAGE_LAYOUT_S
            try:
                from . import hardware
                cfg = hardware.load()
                stage_desc, stage_where = stage_layout(cfg)
                stage_engines = PLAY.engines() if stage_where else []
                prog_desc, prog_idx = programme_layout(cfg)
            except Exception:
                stage_desc, stage_where, stage_engines = None, [], []
                prog_desc, prog_idx = None, []
        # The descriptor only when it changed, and again after a reconnect (`stage_sent` starts
        # None per stream), exactly like the grid above: it is layout, not meter data.
        if stage_desc is not None and stage_desc != stage_sent:
            frame["o"] = stage_desc
            stage_sent = stage_desc
        if prog_desc is not None and prog_desc != prog_sent:
            frame["p"] = prog_desc
            prog_sent = prog_desc
        # bands_on samples straight onto the wire grid -- far cheaper than bands()'s full-
        # resolution variable-octave smoothing, which at 30 Hz pegged a Pi core and overheated
        # the board for a result immediately downsampled to this same grid.
        _t = time.monotonic
        _a = _t()
        b = tap.bands_on(grid) if hasattr(tap, "bands_on") else tap.bands()
        if b is None:
            frame["db"] = None                  # silence: an explicit "nothing to show"
        else:
            f, db = b
            frame["db"] = base64.b64encode(
                (db if len(f) == len(grid) else np.interp(grid, f, db))
                .astype("<f4").tobytes()).decode()
        _b = _t()
        st = tap.stereo(512)
        if st is None:
            frame["st"] = None
        else:
            lr = np.stack([np.asarray(st[0]), np.asarray(st[1])], axis=1)
            # int16 rather than float32: half the bytes, and 96 dB of range is far more than
            # a goniometer trace can show.
            q = np.clip(lr * 32767.0, -32768, 32767).astype("<i2")
            frame["st"] = base64.b64encode(q.tobytes()).decode()
        _c = _t()
        # Every output's level, by LOGICAL output. One websocket round trip per engine (0.20 ms
        # measured) -- the panel's STAGE view, and the reason the OUTPUT meter no longer needs
        # the 11.7 ms /api/state poll to move.
        if stage_where:
            per = {}
            for dev, eng in stage_engines:
                try:
                    lv = eng.signal_levels()
                except Exception:
                    lv = None
                if lv:
                    per[dev] = lv
            frame["or"], frame["op"] = stage_levels(stage_where, per)
        # The programme's own channels, off the tap: the dialogue readout every frame, and the
        # haze only on a stream that asked for it (`/agent/live?haze=1`).
        if prog_idx and hasattr(tap, "channel_levels"):
            frame["dc"], frame["ds"] = dialogue_levels(tap.channel_levels(), prog_desc, prog_idx)
            if haze and hasattr(tap, "haze_on"):
                h = tap.haze_on()
                if h is not None and h.shape[0] > max(prog_idx):
                    # One byte per band, dB + 120, channel-major in the descriptor's order.
                    q = np.clip(np.round(h[prog_idx] + 120.0), 0, 255).astype(np.uint8)
                    frame["hz"] = base64.b64encode(q.tobytes()).decode()
        _o = _t()
        payload = (json.dumps(frame) + "\n").encode()
        _d = _t()
        # Per-part cost, so "the graphs are expensive" becomes three numbers instead of one.
        # Accumulated rather than logged: this runs 30 times a second and a log line per frame
        # would be the same mistake as the tee's per-xrun report.
        _LIVE_COST["spectrum"] += _b - _a
        _LIVE_COST["gonio"] += _c - _b
        _LIVE_COST["outputs"] += _o - _c
        _LIVE_COST["encode"] += _d - _o
        _LIVE_COST["frames"] += 1
        yield payload
        dt = period - (time.monotonic() - t0)
        if dt > 0:
            time.sleep(dt)


#: The bus meter's own fan-out, from `tee.FANOUT_ROLES` -- which owns the cable map.
#:
#: This was the literal `"hw:Loopback,1,2"`, under a docstring claiming the cable had "no consumer
#: at all". It had one: `remote_base._FANOUTS` handed the same cable to a second output card's
#: engine. A `hw:` capture admits exactly ONE reader, so the day a second card was added the meter
#: and that engine would have fought over it -- and the loser plays an empty cable while reporting
#: success. Dormant because this appliance has one output card; see agent-todo G3.
BUS_METER_DEVICE = _tee.fanout("busmeter")


def _start_busmeter() -> str:
    """Start the routing-independent per-input meter, if this machine has a tee to read.

    Silent no-op off the appliance: a desktop has no loopback fan-out, and the format follower is
    not running there either.
    """
    import sys
    if not sys.platform.startswith("linux"):
        return ""
    from . import busmeter, hardware
    dev = os.environ.get("ANTINODE_BUS_METER", BUS_METER_DEVICE)
    if not dev:
        return ""
    try:
        cfg = hardware.load()
        n = int(getattr(cfg, "inputs", 0) or 0)
    except Exception:
        n = 0
    if n < 3:
        return ""                      # a stereo input has no wider layout to detect
    # Open the cable at the width the CABLE carries, not at the width the routing uses.
    #
    # snd-aloop pins a cable to whoever opened it first -- the tee -- and refuses any other
    # geometry outright. Asking for `cfg.inputs` channels was asking for the wrong thing whenever
    # the bus is wider than the programme, which is the normal case here: an 8-channel bus
    # carrying a 6-channel optical feed. The open failed, the meter died, and `_input_levels`
    # fell back to the ENGINE -- the one source its own docstring calls a trap, because
    # CamillaDSP reports exact zero for every input the current mixer does not consume.
    #
    # That closes a loop: the follower narrows to 2.0, narrowing stops the engine reporting the
    # surround channels, and the evidence needed to widen again no longer exists. Reported over
    # and over as the 2.1 detection misfiring mid-film -- most recently with a measured -45 dBFS
    # of dialogue sitting on bus channel 2 while the appliance called the programme stereo.
    #
    # The extra channels cost nothing: the meter reports them and `srcformat` looks at the ones
    # the routing has inputs for.
    width = n
    try:
        from . import tee as _t
        bus = _t.bus_params()
        if getattr(bus, "channels", 0):
            width = max(n, int(bus.channels))
    except Exception:
        pass
    STATE.bus = busmeter.BusMeter(dev, width, 48000, log=lambda m: print(m, flush=True))
    return STATE.bus.start()


def _input_levels():
    """Per-input levels for anything that needs to know what the SOURCE is doing.

    The bus first, the engine only as a fallback. The engine's capture RMS is the obvious source
    and it is a trap: CamillaDSP measures only the channels its pipeline consumes, so every input
    the current mixer does not use reads exact digital zero however loud it really is. Steering the
    format follower off that is circular -- narrowing the mixer erases the evidence needed to widen
    it again -- and it stranded this appliance in 2.1 with a 5.1 film playing. See `busmeter`.
    """
    if STATE.bus is not None:
        lv = STATE.bus.levels()
        if lv:
            return list(lv)
    try:
        return list((PLAY.primary.levels() or {}).get("capture_rms") or [])
    except Exception:
        return []


#: Filters every channel carries identically. Counted, they would swamp the DIFFERENCE between two
#: channels, which is the only thing `_chain_gain_db` is for -- and `volume` is a Gain like any
#: other, so nothing but its name distinguishes it from a level trim.
_CHAIN_GAIN_SHARED = frozenset({"volume", "limiter", "loudness"})


def _chain_gain_db(live: dict, band=(500.0, 2000.0)) -> dict:
    """Midband gain each output's filter chain applies, in dB, per output channel.

    Sums what actually sets level: the Gain filters (the level-match trims) and the CORRECTION
    Conv, whose broadband gain is otherwise invisible -- a chain listing names it and the Gain
    params do not describe it, so a channel quieter than its neighbour by the correction's own
    doing looked identical to one that was not.

    `volume` and `limiter` are deliberately excluded: they are the same filter on every channel, so
    they cannot explain a DIFFERENCE between two of them, which is the only question this answers.
    Crossovers are excluded too -- inside `band` an 80 Hz high-pass is unity, and including it
    would invite reading this as an absolute level rather than a comparison.
    """
    import numpy as np
    filters = live.get("filters") or {}
    out: dict = {}
    for st in (live.get("pipeline") or []):
        if st.get("type") != "Filter":
            continue
        for ch in (st.get("channels") or []):
            total = 0.0
            for nm in (st.get("names") or []):
                if nm in _CHAIN_GAIN_SHARED:
                    continue           # same on every channel; see the docstring
                f = filters.get(nm) or {}
                kind, prm = f.get("type"), (f.get("parameters") or {})
                if kind == "Gain":
                    total += float(prm.get("gain") or 0.0)
                elif kind == "Conv":
                    g = _conv_band_gain_db(prm, band)
                    if g is not None:
                        total += g
            out[int(ch)] = round(total, 2)
    return out


def _conv_band_gain_db(prm: dict, band) -> float | None:
    """Mean magnitude of a Conv filter's coefficients inside `band`, or None if unreadable.

    Reads the WAV the RUNNING config names, not the one a profile would produce now -- a hot-swap
    goes over the websocket and the file on disk is only the truth because CamillaDSP loaded it by
    that name. An unreadable file returns None so the total says "not counted" rather than "0 dB",
    which would read as a filter that does nothing.
    """
    import numpy as np
    try:
        if str(prm.get("type")) in ("Values",):
            taps = np.asarray(prm.get("values") or [], dtype=float)
        else:
            import soundfile as _sf
            taps, _fs = _sf.read(str(prm.get("filename")), always_2d=True)
            taps = np.asarray(taps, dtype=float)[:, int(prm.get("channel") or 0)]
        if taps.size == 0:
            return None
        n = 1 << max(12, int(taps.size - 1).bit_length() + 1)
        H = np.abs(np.fft.rfft(taps, n=n))
        f = np.fft.rfftfreq(n, 1.0 / 48000.0)
        m = (f >= float(band[0])) & (f <= float(band[1]))
        if not np.any(m) or not np.any(H[m] > 0):
            return None
        return float(20.0 * np.log10(np.mean(H[m])))
    except Exception:
        return None


def _servo_state(eng, live: dict | None = None) -> dict:
    """What the rate-adjust servo is doing: its target, the level it sees, and its rate.

    The three are only meaningful TOGETHER -- the buffer level says where the ring is, the capture
    rate says whether the servo has any authority, and the target says what it is aiming for. With
    any one missing, an emptying ring cannot be told from a servo that is not acting at all, which
    is the difference between "raise the target" and "the target is irrelevant".

    **The target does not come from the engine.** `GetTargetLevel` is not implemented by CamillaDSP
    4.1.3: it answers `{}`, with no `result` field, so `_cmd` raises and this reported the string
    `"?: GetTargetLevel: {}"` where a number belongs -- an error shaped like a value, in the one
    place three numbers had to be read together. It is in the CONFIG, written by
    `export._drift_stanza` as `target_level`, and the caller has already fetched that config.

    Found by `/agent/snapshot` on its first live run against the appliance, which is the point of
    having built it.
    """
    out = {}
    for cmd, key in (("GetBufferLevel", "level"), ("GetCaptureRate", "capture_rate")):
        try:
            out[key] = eng.ws._cmd(cmd)
        except Exception as e:
            out[key] = f"?: {e}"
    devs = (live or {}).get("devices") or {}
    out["target"] = devs.get("target_level", "unavailable: pass the running config to read it")
    return out
