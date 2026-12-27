"""Playback + capture for room measurement.

Plays a staggered multichannel excitation out of the DAC while recording the
UMIK-1, in a single continuous capture so inter-channel timing is exact. Uses
independent CoreAudio/ALSA streams for output and input (different devices,
different clocks) - a constant, common offset between them that the staggered
extraction removes automatically.

Requires the `hw` extra: ``pip install -e '.[hw]'`` (pulls in sounddevice).
"""

from __future__ import annotations

import threading

import numpy as np

from .sweep import (Sweep, staggered_excitation, extract_scheduled, Schedule,
                    correct_clock_drift)


def list_devices() -> str:
    import sounddevice as sd

    return str(sd.query_devices())


class Cancelled(Exception):
    """The user stopped the sweep. Distinct from a failure: nothing is wrong, and the caller
    should say "cancelled" rather than showing an error."""


#: Devices seen in a successful enumeration, keyed by ALSA address. A device that is BUSY for
#: capture is not merely reported with zero channels -- PortAudio probes by opening it, so it
#: vanishes from the list entirely, and there is nothing left for `_fill_busy_from_alsa` to fill.
#: Its display name cannot be rebuilt either: PortAudio renders card 3 as "USB HIFI Audio: Audio"
#: (the card ID) and card 4 as "Hifi Audio: USB Audio" (the PCM name), from the same driver.
#: So the name is remembered rather than reconstructed.
_SEEN: dict = {}


def _remember(devices: list[dict]) -> None:
    from . import devices as _dev
    for d in devices:
        a = _dev.address(d.get("name", ""))
        if a is not None and a.card.isdigit():
            _SEEN[(int(a.card), int(a.device or 0))] = dict(d)


def _restore_busy(devices: list[dict], cards: list[dict]) -> list[dict]:
    """Re-add a device ALSA still has but PortAudio could not probe, because we are using it.

    The failure this fixes: selecting the Mains DAC as the program input made it disappear from
    the input picker, because the feeder then held it open continuously and PortAudio drops what
    it cannot open. The picker could no longer show the selection it had just been given, which
    reads as the setting being rejected.

    Only a card that is STILL PRESENT in /proc gets one back, so unplugging a device really does
    remove it -- the cache resurrects what is busy, never what is gone.
    """
    from . import devices as _dev
    present = {int(c["index"]) for c in (cards or []) if str(c.get("index", "")).isdigit()}
    have = set()
    for d in devices:
        a = _dev.address(d.get("name", ""))
        if a is not None and a.card.isdigit():
            have.add((int(a.card), int(a.device or 0)))
    for (card, dev), entry in sorted(_SEEN.items()):
        if card in present and (card, dev) not in have:
            devices.append({**entry, "busy": True})
    return devices


def _fill_busy_from_alsa(devices: list[dict], cards: list[dict]) -> list[dict]:
    """Widen a PortAudio device's channel count to its ALSA card's real capability.

    A hw device the appliance engine is currently playing through (or capturing from) reports
    0 usable channels to PortAudio -- it is busy -- so a Pi that never stops playing dropped
    its own output card from the Routing picker even though the card list (which asks the driver)
    still showed it. Match each device to its card by the `hw:N` in its name and take the wider.

    WIDER, not fill-only-when-zero, which is what this did first. PortAudio's answer for a busy
    ALSA card is not "unknown", it is the width the card is currently PINNED to -- and on a card
    whose capture and playback share one DAI, holding either direction pins both, so the idle
    direction reports the pin too. The 8xOUT HAT showed `out=2` for an eight-output card because
    our own program feeder had its capture open at 2, and a zeros-only fill left that 2 alone. The
    card probe strictly dominates here: it is the same driver asked the same question with the
    range kept, so it is never worse than PortAudio's single number.

    A genuine capture-only or playback-only device still gets no phantom channels, because its
    card reports 0 in that direction too. The AirPlay stereo clamp is unaffected: `annotate()`
    runs after this and only ever clamps DOWN, so a loopback widened to 32 here still comes out
    at the source's real 2. Mutates and returns `devices`.
    """
    from . import devices as _dev
    by_index = {c["index"]: c for c in (cards or [])}
    for d in devices:
        a = _dev.address(d.get("name", ""))
        card = by_index.get(int(a.card)) if (a and a.card.isdigit()) else None
        if not card:
            continue
        for key in ("out", "in"):
            if int(card.get(key, 0) or 0) > int(d.get(key, 0) or 0):
                d[key] = int(card[key])
    return devices


def query_devices(rescan: bool = False) -> list[dict]:
    """Structured device list: [{index, name, in, out}].

    PortAudio caches the CoreAudio device list when it initialises, so a device
    hot-plugged after the app started won't appear until PortAudio is re-scanned.
    Pass rescan=True (e.g. on a Refresh button) to force that.
    """
    import sounddevice as sd

    if rescan:
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
    out = []
    for i, d in enumerate(sd.query_devices()):
        out.append({"index": i, "name": d["name"],
                    "in": d["max_input_channels"], "out": d["max_output_channels"]})
    # Reconcile against ALSA's own view of the cards (see _fill_busy_from_alsa): a device the
    # always-on appliance engine is currently playing THROUGH reports 0 usable channels to
    # PortAudio because the hw device is busy, and would drop off the picker.
    try:
        from . import devices as _dev
        cards = _dev.list_cards()
        _fill_busy_from_alsa(out, cards)
        _remember(out)          # before restoring, so a busy entry never overwrites a live one
        _restore_busy(out, cards)
    except Exception:
        pass
    # Label the capture device that carries a receiver (AirPlay), so the picker can show
    # "AirPlay" instead of a cryptic loopback name -- this is where the signal enters.
    try:
        from . import sources
        out = sources.annotate(out)
    except Exception:
        pass
    return out


def play_channel(out_device, n_channels: int, channel: int,
                 fs: int = 48_000, dur: float = 1.0) -> None:
    """Play a short sweep out a single output channel (wiring/level check)."""
    import sounddevice as sd

    from .sweep import make_sweep
    x = make_sweep(f1=30, f2=15_000, duration=dur, fs=fs, amplitude=0.4).excitation
    buf = np.zeros((len(x), n_channels), dtype=np.float32)
    buf[:, channel] = x
    sd.play(buf, samplerate=fs, device=out_device, blocking=True)


def find_device(name: str, kind: str) -> int:
    """Return the index of the first device whose name contains `name`.

    kind: 'input' or 'output'.
    """
    import sounddevice as sd

    want_in = kind == "input"
    for idx, dev in enumerate(sd.query_devices()):
        chans = dev["max_input_channels"] if want_in else dev["max_output_channels"]
        if chans > 0 and name.lower() in dev["name"].lower():
            return idx
    raise ValueError(f"no {kind} device matching {name!r}")


def play_intro(out_device: int | str, fs: int, n_channels: int) -> None:
    """Play Antinode's branding motif once, as a pre-roll before a sweep or the timing sync.

    It plays BEFORE the recording starts, so it never enters the measurement -- it just lets
    the system come alive audibly before the (harsher) sweep, and gives the app a signature.
    On every output channel, so it announces itself wherever the speakers are. Best-effort: a
    failure here (a busy device, an odd channel count) must never abort a measurement.
    """
    try:
        import sounddevice as sd
        from .branding import tune
        mono = tune(fs)
        buf = np.zeros((len(mono), max(1, int(n_channels))), dtype=np.float32)
        for ch in range(buf.shape[1]):
            buf[:, ch] = mono
        sd.play(buf, samplerate=fs, device=out_device, blocking=True)
        sd.stop()
    except Exception:
        pass


def record_sweep(
    sweep: Sweep,
    out_device: int | str,
    in_device: int | str,
    n_out_channels: int,
    groups,
    in_channel: int = 0,
    gap: float = 1.5,
    tail: float = 1.5,
    monitor: dict | None = None,
    intro: bool = True,
) -> tuple[np.ndarray, Schedule]:
    """Play the staggered excitation and capture one continuous mono recording.

    groups: list of channel-groups, e.g. [[0], [1], [0, 1]] for L, R, L+R.
    monitor: optional dict updated live with 'play_frac' and 'in_peak' for a GUI.
    intro: play the branding motif as a pre-roll first (off for the frequent Verify re-measure).
    Returns (recording, schedule).
    """
    import sounddevice as sd

    fs = sweep.fs
    if intro:
        play_intro(out_device, fs, n_out_channels)
    sched = staggered_excitation(
        sweep, n_out_channels, groups, gap=gap, tail=tail
    )
    play = sched.buffer
    n_play = len(play)
    n_rec = n_play + int(tail * fs)

    rec_buf = np.zeros(n_rec, dtype=np.float32)
    # t_dac0 = host time output sample 0 hits the DAC; t_adc0 = host time input
    # sample 0 is captured at the ADC (both on CoreAudio's shared host clock).
    # Their difference is the buffering delay between the two streams, which lets
    # us convert an arrival (buffering + flight) into absolute acoustic distance.
    state = {"play_pos": 0, "rec_pos": 0, "t_dac0": None, "t_adc0": None}
    done = threading.Event()

    def out_cb(outdata, frames, time_info, status):
        p = state["play_pos"]
        if state["t_dac0"] is None:
            try:
                state["t_dac0"] = float(time_info.outputBufferDacTime)
            except Exception:
                state["t_dac0"] = 0.0
        if monitor is not None and monitor.get("cancel"):
            # Silence rather than a truncated sweep: the DAC keeps running for a few more
            # buffers as the stream closes, and half a sweep at full level is unpleasant.
            outdata[:] = 0.0
            state["play_pos"] = n_play
            raise sd.CallbackStop
        chunk = play[p : p + frames]
        n = len(chunk)
        outdata[:n] = chunk
        if monitor is not None:
            monitor["play_frac"] = min(1.0, state["play_pos"] / max(1, n_play))
        if n < frames:
            outdata[n:] = 0.0
            state["play_pos"] = n_play
            raise sd.CallbackStop
        state["play_pos"] = p + frames

    def in_cb(indata, frames, time_info, status):
        if monitor is not None and monitor.get("cancel"):
            done.set()               # or the wait below sits out its full timeout
            raise sd.CallbackStop
        r = state["rec_pos"]
        if state["t_adc0"] is None:
            try:
                state["t_adc0"] = float(time_info.inputBufferAdcTime)
            except Exception:
                state["t_adc0"] = 0.0
        end = min(r + frames, n_rec)
        k = end - r
        rec_buf[r:end] = indata[:k, in_channel]
        if monitor is not None and k:
            monitor["in_peak"] = float(np.max(np.abs(indata[:k, in_channel])))
        state["rec_pos"] = end
        if end >= n_rec:
            done.set()
            raise sd.CallbackStop

    in_stream = sd.InputStream(
        samplerate=fs, device=in_device, channels=in_channel + 1,
        dtype="float32", callback=in_cb,
    )
    out_stream = sd.OutputStream(
        samplerate=fs, device=out_device, channels=n_out_channels,
        dtype="float32", callback=out_cb,
    )
    # Verify the devices actually run at fs (PortAudio can silently resample,
    # which would invalidate the deconvolution).
    for label, st in (("input", in_stream), ("output", out_stream)):
        if abs(st.samplerate - fs) > 1:
            raise RuntimeError(
                f"{label} device opened at {st.samplerate} Hz, not {fs} Hz - "
                f"set the device to {fs} Hz (Audio MIDI Setup) and retry.")

    # Start capture slightly before playback so the whole sweep is recorded.
    with in_stream:
        with out_stream:
            done.wait(timeout=n_rec / fs + 10.0)

    # Buffering delay between the streams (seconds), or None if the backend didn't
    # report usable timestamps (e.g. both zero) - callers then fall back to a
    # user-set distance anchor for the absolute scale.
    if monitor is not None and monitor.get("cancel"):
        # Raise rather than return the partial buffer: deconvolving half a sweep produces a
        # plausible-looking impulse response that is entirely wrong, which is far worse than
        # no measurement at all.
        raise Cancelled("measurement cancelled")
    t_dac0, t_adc0 = state["t_dac0"], state["t_adc0"]
    latency_s = (t_dac0 - t_adc0) if (t_dac0 and t_adc0) else None
    return rec_buf.astype(np.float64), sched, latency_s


def measure(
    sweep: Sweep,
    out_device: int | str,
    in_device: int | str,
    n_out_channels: int,
    groups,
    ir_seconds: float = 1.0,
    pre_ms: float = 5.0,
    return_arrivals: bool = False,
    **kwargs,
):
    """Full measurement: play, capture, and return impulse responses keyed by
    group index (groups e.g. [[0], [1], [0, 1]]). With `return_arrivals`, also
    returns per-group direct-sound arrival samples and the buffering delay
    (seconds) so arrivals can be turned into absolute acoustic distance."""
    rec, sched, latency_s = record_sweep(
        sweep, out_device, in_device, n_out_channels, groups, **kwargs
    )
    rec, ppm = correct_clock_drift(rec, sched, sweep)
    if abs(ppm) > 2:
        print(f"  corrected {ppm:+.1f} ppm capture/playback clock drift")
    length = int(ir_seconds * sweep.fs)
    pre = int(pre_ms * 1e-3 * sweep.fs)
    res = extract_scheduled(rec, sched, sweep, length=length, pre=pre,
                            return_arrivals=return_arrivals)
    if return_arrivals:
        irs, arrivals = res
        # arrivals relative to each group's start remove the staggered buffer
        # spacing, leaving (system latency + acoustic delay); their *differences*
        # are the true inter-channel acoustic delays, and subtracting `latency_s`
        # (the measured buffering delay) leaves the absolute acoustic delay.
        return irs, {gi: arrivals[gi] - sched.starts[gi] for gi in arrivals}, latency_s
    return res


def measure_positions(
    sweep: Sweep,
    out_device: int | str,
    in_device: int | str,
    n_out_channels: int,
    groups,
    n_positions: int,
    prompt=input,
    **kwargs,
) -> dict[int, dict[int, np.ndarray]]:
    """Measure at several mic positions for spatial robustness.

    Prompts to reposition the mic between captures (move it around the seats,
    ~30-50 cm apart). Returns {position: {group_index: ir}}.
    """
    results: dict[int, dict[int, np.ndarray]] = {}
    arrivals: dict[int, int] = {}
    for p in range(n_positions):
        if n_positions > 1:
            prompt(f"Position {p + 1}/{n_positions}: place the mic, then press Enter...")
        if p == 0:
            results[p], arrivals, _lat = measure(
                sweep, out_device, in_device, n_out_channels, groups,
                return_arrivals=True, **kwargs)
        else:
            results[p] = measure(
                sweep, out_device, in_device, n_out_channels, groups, **kwargs)
    return results, arrivals
