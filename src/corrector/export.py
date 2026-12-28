"""Export designed corrections as FIR wavs + a CamillaDSP configuration.

CamillaDSP applies the real-time convolution; we only generate its config and
filter files. The config is a starting template — device names and the exact
schema may need a tweak for your CamillaDSP version, but the structure (per-
channel Conv filters, optional bass-management mixer, crossover, sub delay,
volume) is complete.
"""

from __future__ import annotations

import os

import numpy as np
import soundfile as sf
import yaml

from .design import Correction


def build_config(**kw) -> dict:
    """A complete CamillaDSP config. See `_assemble_config` for the parameters.

    A wrapper so the rate-adjust invariant is applied to EVERY return path exactly once.
    `_assemble_config` returns from four places, and four places is how the flag came to be set
    independently four times -- correct in each, wrong as a whole. Callers that then add a resampler
    (camilla._config, build_device_config) re-apply it; doing so is idempotent, and the second
    application is the one that matters.
    """
    return enforce_rate_adjust(_assemble_config(**kw))


def _capture_stanza(backend: str, device: str, channels: int, fmt: str,
                    loopback: bool) -> dict:
    """The `capture` section of a CamillaDSP config.

    On Windows, `loopback: true` makes the Wasapi backend capture what other applications
    are *playing* on an output device — so the correction can process system audio with no
    virtual audio cable installed at all. The constraints come from WASAPI itself, not
    from us:

    * it only works in **shared** mode, so `exclusive` must be false — which also means
      the stream passes through the Windows mixer and volume control and is not
      bit-perfect;
    * capture and playback **cannot be the same device**, or the output feeds straight
      back into the input. The captured device has to be some other, unused output (a
      spare motherboard jack, an idle HDMI endpoint, or a virtual cable);
    * shared mode is always F32, and the configured samplerate must match that device's
      "Default format" in Windows Sound settings.

    Anywhere else this is the plain capture stanza; `loopback` is ignored because
    CoreAudio and ALSA reach system audio through a loopback *device* (BlackHole, a
    PipeWire null sink) rather than a capture flag.
    """
    # A FIFO path rather than a device name means the engine is fed by a pipe, not a cable. The
    # CamillaDSP spelling is asymmetric and worth stating because it is easy to get backwards: the
    # CAPTURE side is `RawFile` (`File` is rejected) while the PLAYBACK side is `File`.
    # "-" means the engine is fed on its own stdin by the process that spawned it.
    #
    # MEASURED, and the obvious alternative does not work: CamillaDSP 4.1.3's `RawFile` capture
    # from a FIFO exits within a second of starting, whether or not a writer is already feeding,
    # and the writer then takes EPIPE. `Stdin` streams byte-exactly. The cost is that the feeder
    # has to be the engine's parent, which is a real architectural constraint and not a detail.
    if str(device) == "-":
        return {"type": "Stdin", "channels": channels, "format": fmt}
    st = {"type": backend, "device": device, "channels": channels, "format": fmt}
    if loopback and backend == "Wasapi":
        st["loopback"] = True
        st["exclusive"] = False        # WASAPI loopback is shared-mode only
    return st


def write_fir(path: str, fir: np.ndarray, fs: int) -> None:
    sf.write(path, fir.astype(np.float32), fs, subtype="FLOAT")


def save_corrections(directory: str, corrections: dict[int, Correction]) -> dict[int, str]:
    """Write one FIR wav per output channel, named by a hash of its contents.

    CamillaDSP caches Conv-filter coefficients by filename, so hot-swapping a new
    correction over a *reused* filename leaves the old filter loaded while the rest
    of the config (headroom/volume) updates — an audible level/character mismatch
    until the process restarts. Content-hashed names guarantee a distinct FIR is
    always a distinct file, so it is reloaded. Stale files from prior designs are
    swept up (their coefficients are already in CamillaDSP's memory, so removing
    the on-disk file is safe)."""
    import glob
    import hashlib
    os.makedirs(directory, exist_ok=True)
    files: dict[int, str] = {}
    for ch, corr in corrections.items():
        fir32 = np.asarray(corr.fir, dtype=np.float32)
        h = hashlib.sha1(fir32.tobytes()).hexdigest()[:12]
        fname = os.path.join(directory, f"fir_ch{ch}_{h}.wav")
        if not os.path.exists(fname):
            write_fir(fname, fir32, corr.fs)
        files[ch] = fname
    keep = set(files.values())
    for old in glob.glob(os.path.join(directory, "fir_ch*.wav")):
        if old not in keep:
            try:
                os.remove(old)
            except OSError:
                pass
    return files


def save_lf_firs(directory: str, firs: dict, fs: int = 48000) -> dict:
    """Write the low-frequency drive FIRs (content-hashed, like the mains)."""
    import glob
    import hashlib
    os.makedirs(directory, exist_ok=True)
    files, keep = {}, set()
    for ch, fir in firs.items():
        f32 = np.asarray(fir, dtype=np.float32)
        h = hashlib.sha1(f32.tobytes()).hexdigest()[:12]
        fn = os.path.join(directory, f"lfm_ch{ch}_{h}.wav")
        if not os.path.exists(fn):
            write_fir(fn, f32, fs)
        files[ch] = fn
        keep.add(fn)
    for old in glob.glob(os.path.join(directory, "lfm_ch*.wav")):
        if old not in keep:
            try:
                os.remove(old)
            except OSError:
                pass
    return files


def _lf_front_pair(strips):
    """The two front-main strips (outputs 0 and 1), but only if they are the shape LF
    mode-nulling needs: both corrected mains, with no manual crossover of their own.

    LF mode-nulling OWNS the front-pair crossover -- it high-passes the mains and low-passes
    the mono-folded LF drive it sums back in -- so a strip that already carries a high/low-pass
    would double-filter the same band. In that case (or any non-stereo, non-corrected front
    pair) return None: the caller falls back to plain per-strip processing and ignores the LF
    drive, exactly as the measured path does when it cannot apply it.
    """
    by_out = {int(s.out): s for s in strips}
    s0, s1 = by_out.get(0), by_out.get(1)
    if not s0 or not s1:
        return None
    for s in (s0, s1):
        if s.source != "corrected" or s.role != "main" or s.highpass or s.lowpass:
            return None
    return (s0, s1)


def _emit_lf_mode(filters, mixers, pipeline, lf_pair, corr_files, lf_modes, loudness, limiter):
    """Fold LF mode-nulling into the front pair, on top of the strips' own routing.

    The same topology the measured-path recipe emits, but downstream of the strips' `route`
    mixer so the routing/trim/polarity chosen in Routing is honoured: split the routed stereo
    into 4 (mains + two mono-folded LF sources), correct + high-pass the mains, drive each LF
    source through its mode-null FIR + low-pass + delay, sum LF back into each main, then the
    master gain. This is what lets "use the selected routing" and LF mode control coexist,
    instead of the setup having to fall back to the measured path.
    """
    s0, s1 = lf_pair
    xo = lf_modes["crossover_hz"]
    filters["lfm_hp"] = {"type": "BiquadCombo", "parameters": {
        "type": "LinkwitzRileyHighpass", "freq": xo, "order": 4}}
    filters["lfm_lp"] = {"type": "BiquadCombo", "parameters": {
        "type": "LinkwitzRileyLowpass", "freq": xo, "order": 4}}
    filters["lfm_delay"] = {"type": "Delay", "parameters": {
        "delay": float(lf_modes.get("delay_ms", 0.0)), "unit": "ms", "subsample": True}}
    for ch, fn in lf_modes["fir_files"].items():
        filters[f"lfm_{ch}"] = {"type": "Conv",
                                "parameters": {"type": "Wav", "filename": fn, "channel": 0}}
    if lf_modes.get("invert"):
        filters["lfm_pol"] = {"type": "Gain", "parameters": {
            "gain": 0.0, "scale": "dB", "inverted": True, "mute": False}}
    half = -6.0206                                    # ½(L+R) mono fold, per source
    mixers["lf_split"] = {"channels": {"in": 2, "out": 4}, "mapping": [
        {"dest": 0, "sources": [{"channel": 0, "gain": 0.0, "inverted": False}]},
        {"dest": 1, "sources": [{"channel": 1, "gain": 0.0, "inverted": False}]},
        {"dest": 2, "sources": [{"channel": 0, "gain": half, "inverted": False},
                                {"channel": 1, "gain": half, "inverted": False}]},
        {"dest": 3, "sources": [{"channel": 0, "gain": half, "inverted": False},
                                {"channel": 1, "gain": half, "inverted": False}]}]}
    mixers["lf_sum"] = {"channels": {"in": 4, "out": 2}, "mapping": [
        {"dest": 0, "sources": [{"channel": 0, "gain": 0.0, "inverted": False},
                                {"channel": 2, "gain": 0.0, "inverted": False}]},
        {"dest": 1, "sources": [{"channel": 1, "gain": 0.0, "inverted": False},
                                {"channel": 3, "gain": 0.0, "inverted": False}]}]}
    pipeline.append({"type": "Mixer", "name": "lf_split"})
    for ch, st in ((0, s0), (1, s1)):                 # mains: correction (+ strip trim) -> HP
        nm: list = []
        if ch in corr_files:
            filters[f"corr_{ch}"] = {"type": "Conv", "parameters": {
                "type": "Wav", "filename": corr_files[ch], "channel": 0}}
            nm.append(f"corr_{ch}")
        if abs(st.gain_db) > 1e-3 or st.invert or st.mute:
            filters[f"lvl_{ch}"] = {"type": "Gain", "parameters": {
                "gain": float(st.gain_db), "scale": "dB",
                "inverted": bool(st.invert), "mute": bool(st.mute)}}
            nm.append(f"lvl_{ch}")
        if st.delay_ms > 1e-3:
            filters[f"dly_{ch}"] = {"type": "Delay", "parameters": {
                "delay": float(st.delay_ms), "unit": "ms", "subsample": True}}
            nm.append(f"dly_{ch}")
        nm.append("lfm_hp")
        pipeline.append({"type": "Filter", "channels": [ch], "names": nm})
    for lc in (2, 3):                                 # LF: drive FIR -> low-pass -> delay/pol
        nm = [f"lfm_{lc - 2}", "lfm_lp", "lfm_delay"]
        if lf_modes.get("invert"):
            nm.append("lfm_pol")
        pipeline.append({"type": "Filter", "channels": [lc], "names": nm})
    pipeline.append({"type": "Mixer", "name": "lf_sum"})
    for ch in (0, 1):                                 # master gain AFTER the sum
        nm = (["loudness"] if loudness else []) + ["volume"] + (["limiter"] if limiter else [])
        pipeline.append({"type": "Filter", "channels": [ch], "names": nm})


def _build_from_strips(*, strips, fs, in_channels, out_channels, corr_files,
                       capture_device, playback_device, backend, chunksize, volume_db,
                       makeup_db, limiter, loudness, capture_format, capture_loopback,
                       playback_format, lf_modes=None, cap_sections=None) -> dict:
    """Compile a HardwareConfig's strips into a CamillaDSP config.

    The whole feature is this function: routing, PEQ, crossovers, delay, polarity and mute
    are all things CamillaDSP already does, and the fixed recipes elsewhere in this module
    emit exactly these primitives by hand for two specific arrangements. This does it for
    whatever the user described instead.

    Order within a strip is fixed and deliberate:

        [correction] -> PEQ -> high-pass -> low-pass -> gain/polarity/mute -> delay
                     -> loudness -> volume -> limiter

    Correction first because it is derived from the acoustic result and everything after it
    is a deliberate modification of that. Delay after the filters because it is time
    alignment between drivers, and putting it earlier would have the crossover's own group
    delay added on top of the number the user typed. Limiter last, always, so nothing
    downstream can overshoot it.
    """
    filters: dict = {}
    mixers: dict = {}
    pipeline: list = []

    # -- routing: one mixer, inputs to outputs -------------------------------
    # It runs BEFORE the per-channel filters, so a manual strip taps the program signal
    # pre-correction. For a tactile output that is the acoustically correct tap, not just a
    # convenient one -- see hardware.py.
    mapping = []
    for st in sorted(strips, key=lambda s: s.out):
        # A dest with no sources is how CamillaDSP expresses silence, and is what a muted or
        # unrouted output must be. `mute` was honoured only in this comment, never in the code,
        # so muting a channel in Routing changed nothing -- and an output with a stray send it
        # was never meant to have kept playing. An explicit mute wins over any sends.
        srcs = [] if getattr(st, "mute", False) else [
            {"channel": int(sd.input), "gain": float(sd.gain_db),
             "inverted": bool(sd.invert)} for sd in st.sends]
        mapping.append({"dest": int(st.out), "sources": srcs})
    mixers["route"] = {"channels": {"in": in_channels, "out": out_channels},
                       "mapping": mapping}
    pipeline.append({"type": "Mixer", "name": "route"})

    if loudness:
        filters["loudness"] = {"type": "Loudness", "parameters": {
            "fader": "Main",
            "reference_level": float(loudness.get("reference_level", -20.0)),
            "low_boost": float(loudness.get("low_boost", 8.0)),
            "high_boost": float(loudness.get("high_boost", 4.0)),
            "attenuate_mid": False}}
    filters["volume"] = {"type": "Gain",
                         "parameters": {"gain": float(volume_db + makeup_db),
                                        "scale": "dB", "inverted": False, "mute": False}}
    if limiter:
        filters["limiter"] = {"type": "Limiter",
                              "parameters": {"clip_limit": -0.1, "soft_clip": True}}

    # LF mode-nulling, when present and the front pair is the shape it needs, replaces the
    # per-strip processing for outputs 0/1 with its fold (see _emit_lf_mode). It is stereo-only
    # -- the drive is defined for two sources -- so it engages only at out_channels == 2, where
    # 0/1 are the only strips. The route mixer above still runs first, so the routing chosen in
    # Routing is honoured. This is what removes the old "stereo + LF mode stays on the measured
    # path" exception: the selected routing and mode control now coexist.
    lf_pair = _lf_front_pair(strips) if (lf_modes and out_channels == 2) else None
    if lf_pair:
        _emit_lf_mode(filters, mixers, pipeline, lf_pair, corr_files, lf_modes,
                      loudness, limiter)
        return {
            "devices": _devices_stanza(
                fs=fs, chunksize=chunksize, backend=backend, capture_device=capture_device,
                in_channels=in_channels, capture_format=capture_format,
                capture_loopback=capture_loopback, playback_device=playback_device,
                out_channels=out_channels, playback_format=playback_format),
            "filters": filters, "mixers": mixers, "pipeline": pipeline}

    for st in sorted(strips, key=lambda s: s.out):
        ch = int(st.out)
        names: list = []

        # An LF mode-null drive for a strip that is ALREADY the mono bass -- a subwoofer, which
        # receives L+R summed and low-passed by bass management. That is exactly the signal the
        # drive filter expects, so it needs no split of its own: the Conv goes straight in.
        #
        # This is the half of mode-nulling that never existed. `_emit_lf_mode` builds the split for
        # the front pair, and a subwoofer on its own card falls through to this loop, where nothing
        # looked at lf_modes at all -- so the third source's drive was designed and then dropped.
        # A third source is the whole point: with two, design_mode_null_lf honestly returns None.
        lf_fir = (lf_modes or {}).get("fir_files", {}).get(st.logical)
        if lf_fir and (st.lowpass or getattr(st, "role", "main") == "sub"):
            filters[f"lfm_{ch}"] = {"type": "Conv", "parameters": {
                "type": "Wav", "filename": lf_fir, "channel": 0}}
            names.append(f"lfm_{ch}")

        # Modal decay shaping, as biquads. Not folded into the correction FIR: a shaping
        # section's impulse response is as long as the decay it aims for, and 16384 taps is
        # 341 ms, so rendering it works only for aggressive damping. See design.build's fold.
        for i, sec in enumerate((cap_sections or {}).get(ch, ())):
            key = f"cap_{ch}_{i}"
            b, a = sec["b"], sec["a"]
            filters[key] = {"type": "Biquad",
                            "parameters": {"type": "Free",
                                           "b0": float(b[0]), "b1": float(b[1]),
                                           "b2": float(b[2]),
                                           "a1": float(a[1]), "a2": float(a[2])}}
            names.append(key)

        if st.source == "corrected" and ch in corr_files:
            filters[f"corr_{ch}"] = {"type": "Conv",
                                     "parameters": {"type": "Wav",
                                                    "filename": corr_files[ch],
                                                    "channel": 0}}
            names.append(f"corr_{ch}")
        elif st.source == "manual":
            # Manual EQ is IGNORED on a corrected strip rather than layered under it: the
            # user asked for one or the other per channel, and "which of these two things is
            # this output doing" must stay answerable from one field.
            for i, band in enumerate(st.peq):
                if not band.enabled or (band.gain == 0.0 and band.type == "Peaking"):
                    continue
                key = f"peq_{ch}_{i}"
                filters[key] = {"type": "Biquad",
                                "parameters": {"type": band.type, "freq": float(band.freq),
                                               "q": float(band.q),
                                               "gain": float(band.gain)}}
                names.append(key)

        for label, xo, kind in (("hp", st.highpass, "Highpass"),
                                ("lp", st.lowpass, "Lowpass")):
            if not xo:
                continue
            key = f"{label}_{ch}"
            filters[key] = {"type": "BiquadCombo",
                            "parameters": {"type": f"{xo.type}{kind}",
                                           "freq": float(xo.freq), "order": int(xo.order)}}
            names.append(key)

        if abs(st.gain_db) > 1e-3 or st.invert or st.mute:
            key = f"lvl_{ch}"
            filters[key] = {"type": "Gain",
                            "parameters": {"gain": float(st.gain_db), "scale": "dB",
                                           "inverted": bool(st.invert),
                                           "mute": bool(st.mute)}}
            names.append(key)

        if st.delay_ms > 1e-3:
            key = f"dly_{ch}"
            filters[key] = {"type": "Delay",
                            "parameters": {"delay": float(st.delay_ms), "unit": "ms",
                                           "subsample": True}}
            names.append(key)

        if loudness:
            names.append("loudness")
        names.append("volume")
        if limiter:
            names.append("limiter")
        pipeline.append({"type": "Filter", "channels": [ch], "names": names})

    return {
        "devices": _devices_stanza(
            fs=fs, chunksize=chunksize, backend=backend, capture_device=capture_device,
            in_channels=in_channels, capture_format=capture_format,
            capture_loopback=capture_loopback, playback_device=playback_device,
            out_channels=out_channels, playback_format=playback_format),
        "filters": filters, "mixers": mixers, "pipeline": pipeline}


#: CamillaDSP's processing block, and the single largest latency in this appliance -- it sizes the
#: ALSA playback buffer with it, so the cost is paid twice. Measured on the Pi 5, per engine, with
#: 16384-tap FIRs and zero xruns at every setting:
#:
#:     chunksize 4096 -> ALSA buffer 16384 = 341 ms, 1.0% CPU
#:     chunksize 1024 -> ALSA buffer  4096 =  85 ms, 1.4% CPU
#:     chunksize  512 -> ALSA buffer  2048 =  43 ms, 2.2% CPU
#:
#: 4096 was costing a quarter of a second for 0.4% of a CPU core. It matters because a TV over
#: Bluetooth is already carrying A2DP's own ~100-200 ms, and lip sync has no headroom to spare.
#:
#: 1024, after 512 was tried and reverted. The scheduling-jitter argument for the larger chunk is
#: indeed answered by SCHED_FIFO -- but that was not the only thing the buffer was absorbing.
#:
#: Nothing in this chain compensates CLOCK DRIFT. The bus is written by antinode-tee on whatever
#: clock the source has (an AirPlay sender's, 44.1 kHz, resampled at a fixed ratio by plughw) and
#: read by CamillaDSP, which writes a DAC running on its own crystal. `enable_rate_adjust` is off
#: here, correctly, because there is no resampler for its servo to act on (see
#: enforce_rate_adjust) -- so the difference between those clocks accumulates until a ring wraps.
#:
#: The playback buffer is what absorbs it, and at 512 it is 2048 frames instead of 4096: the same
#: drift surfaces twice as often. Reported as "scratchy noises, multiple times a second, and a
#: tiny bit of vibrato as if a packet is being replayed" -- which is what a wrapping ring sounds
#: like, not what a dropped packet sounds like. Fixing the drift is the real work (see the
#: backlog); until then this buffer is load-bearing and not a latency knob.
CHUNKSIZE = 1024


def _devices_stanza(*, fs, chunksize, backend, capture_device, in_channels, capture_format,
                    capture_loopback, playback_device, out_channels, playback_format) -> dict:
    """The `devices` block of a CamillaDSP config. ONE of these.

    There were four, byte-for-byte the same but for their indentation, each with its own
    `enable_rate_adjust: True` -- and that is where the bug lived that stopped both engines when the
    program source stopped being a 44.1 kHz loopback: the flag has to follow whether a resampler
    exists, and a decision spread over four copies is a decision nobody owns. The flag is not set
    here at all; `enforce_rate_adjust` derives it once the caller has decided about resampling.
    """
    d = {"samplerate": fs, "chunksize": chunksize, "volume_ramp_time": 200,
         # Short, fixed fade so volume settles fast.
         "capture": _capture_stanza(backend, capture_device, in_channels,
                                    capture_format, capture_loopback),
         "playback": {"type": backend, "device": playback_device,
                      "channels": out_channels, "format": playback_format}}
    d.update(_drift_stanza(backend, capture_device, fs, chunksize, playback_device))
    return d


#: REFUTED, and kept written down so it is not re-derived. It looks as though a card whose ADC and
#: DAC share one DAI needs no drift servo -- one crystal, both ends, nothing to reconcile. It is
#: wrong, because the BUS BETWEEN THEM IS A THIRD CLOCK: snd-aloop is a software ring driven by the
#: kernel timer, not by the HAT. Removing the servo on that reasoning was measured on the appliance:
#: the loopback capture ring drained monotonically at ~50 frames/s (~1000 ppm), emptied, and wrapped
#: about every 12 seconds --
#:
#:     817 616 415 220 -> 1045 1037 837 638 439 434 232 -> 1056 1050 848 ...
#:
#: -- each wrap a discontinuity, heard as a tiny electric scratch and visible as a broadband stripe
#: in the waterfall. The servo is what holds that level, and it is required whenever the path goes
#: through the bus at all, whatever the cards at each end are.


def _drift_stanza(backend, capture_device, fs: int, chunksize: int,
                  playback_device: str = "") -> dict:
    """Async resampler + rate-adjust when capturing a LOOPBACK. {} otherwise.

    This is the only thing in the chain that reconciles two independent crystals. The bus is
    written by antinode-tee on whatever clock the SOURCE has -- an AirPlay sender's 44.1 kHz, put
    through plughw at a fixed ratio -- and read here by an engine that writes a DAC running on its
    own. Nothing tracked the difference, so it accumulated until a ring wrapped: "scratchy noises,
    multiple times a second... a tiny bit of vibrato as if a packet is being replayed". The ALSA
    playback buffer was absorbing it, which is why halving the chunk made it audible and why that
    buffer could not be treated as a latency knob.
    
    **The paragraph that used to be here was wrong, and it cost five sessions.** It said the
    resampler gives the servo a ratio to trim "instead of the capture device's own rate", that
    `PCM Rate Shift` is CARD-WIDE so two engines would fight over one control, and that this was
    verified on hardware because the shift stayed at unity. All three are false:

    * CamillaDSP 4.1.3 prefers the loopback control. `device.rs` `SetSpeed`: it writes
      `PCM Rate Shift 100000` when that control exists, and reaches the resampler only in the
      `else if` when it does not. On this appliance the 1:1 AsyncSinc is **never servoed**.
    * The shift is **per cable**, not card-wide, and applies to both ends of that cable. Each
      cable has its own timer. Two engines on two cables cannot contend.
    * "Stays at unity" was a measurement of the wrong control, or of an idle engine. Measured
      2026-09-05: the engine's cable moved 99997 -> 100001 -> 100003 -> 100004 in fifteen seconds
      while the bus cable sat static at 99995.

    That gap between the two cables is what antinode-tee was copying across, and its drop counter
    was the difference -- 90 ppm x 48000 = 259 frames/minute against the ~290 measured for five
    days. See docs/agent-todo.md B8. The tee now propagates the engine's cable clock to every cable
    it touches, which took drops to 6/minute.

    So the resampler is kept for a NARROWER reason than the old text claimed: it is the fallback
    for capture devices with no rate-shift control (anything that is not snd-aloop), and it is what
    CamillaDSP falls through to. On a loopback capture it is dead weight that costs CPU and a
    fractional-delay filter, and removing it is a real option -- but it is an audio-path change, so
    it needs ears before it needs a commit.

    Per engine on purpose. Each one tracks ITS OWN DAC, which is what two crystals require -- the
    mains and the sub drift apart from each other regardless of the source.
    """
    from . import devices as _dev
    if not str(backend).startswith("Alsa"):
        return {}                       # CoreAudio/WASAPI tune the cable differently; see
                                        # enforce_rate_adjust
    a = _dev.address(capture_device)
    if not (a and a.is_loopback):
        return {}                       # a real input has ONE clock; nothing to reconcile
    return {
        # The SAME resampler as the rate-converting path, and for the same reason: it is in the
        # signal chain for every sample, so its interpolation is the system's, not an incidental
        # cost of the drift servo.
        #
        # This was AsyncPoly/Cubic, chosen because "the ratio is within a few hundred ppm of 1.0,
        # so interpolation quality is nowhere near the limiting factor" and it is far cheaper on a
        # Pi. The first half does not follow -- a ratio near 1.0 still means a continuously moving
        # FRACTIONAL delay, and cubic interpolation's response droops with fractional position, so
        # the result is a slowly time-varying high-frequency loss rather than a fixed one. And the
        # second half was measured on smaller hardware: on the Pi 5 running eight channels this
        # engine sits at 4.8% of one core with a load average of 0.25 across four, so the saving
        # buys nothing that is in short supply.
        #
        # It mattered because the choice is invisible: moving the programme source from AirPlay
        # (44.1 kHz, so the rate-converting branch and AsyncSinc) to a 48 kHz ADC (this branch)
        # silently swapped the resampler under the whole system. Reported as "clarity is suddenly
        # gone".
        "resampler": {"type": "AsyncSinc", "profile": "Balanced"},
        "capture_samplerate": int(fs),
        # Where the servo holds the capture buffer. Two chunks: enough that a late wakeup does not
        # empty it, small enough not to hand back the latency this exists to make safe.
        #
        # ⚠️ RAISING THIS DOES NOT FIX THE RING EMPTYING, and was measured. The ring oscillates by
        # about a whole tee write-block (~900 frames) around a mean near 700 and repeatedly reaches
        # zero -- each touch a discontinuity, heard as a tiny electric scratch:
        #
        #     487 870 422 997 548 931 483 1058 417 992 543 1118 669 221 ... 204 ...
        #
        # Setting the target to three chunks changed nothing at all. The servo trims a RATE, by a
        # few hundred ppm at most, so moving the level 2400 frames would take minutes; the level is
        # set at startup and then dominated by write-cadence jitter, which `adjust_period` (3 s)
        # cannot see. The lever is the WRITER's cadence or a pre-filled ring, not this number.
        # Tried AGAIN on 2026-09-04, downward this time, and it changed nothing either. Tried a
        # THIRD time on 2026-09-05 (5.8 frames/min against 310, but 1.2 capture xruns a minute,
        # which is a worse fault). Three attempts, no improvement, so this stays where five days of
        # uptime measured it.
        #
        # ⚠️ **The 2026-09-05 attempt was made for a reason that is FALSE, and the false reason was
        # briefly written into three files here.** It said: 2048 is larger than the tee's fan-out
        # ring of 1920, so the target is unreachable by construction and the ring sits pinned full.
        #
        # `target_level` does not measure that ring. CamillaDSP's servo feeds its PI controller the
        # delay of the **PLAYBACK** device -- `buf_manager.current_delay(avail)` on the DAC, plus
        # `chunksize` per chunk queued in the channel -- and `GetBufferLevel` returns that. The DAC
        # ring here is 4096 frames with a 512 period, so 2048 is half of the DAC's buffer, which is
        # exactly what "two chunks of queued audio" is supposed to mean.
        #
        # The disproof was on screen the whole time and went unread: `/agent/engine` reported
        # `level` of 2120, 2076 and 2063 on a day when the fan-out ring was 1920. A level larger
        # than the ring cannot be a measurement of that ring. The boot-race reading of 7164 is the
        # same arithmetic from the other end -- 4096 + 3 x 1024 queued chunks -- and is impossible
        # to explain any other way.
        #
        # So the two "changed nothing" measurements were correct AND the comparison was between
        # unrelated buffers. The comment above is right for the reason it always gave: the lever is
        # the WRITER's cadence, not this number. See docs/agent-todo.md B8.
        "target_level": int(2 * chunksize),
        "adjust_period": 3,
    }


def enforce_rate_adjust(cfg: dict) -> dict:
    """`enable_rate_adjust` only where there is a resampler for it to act on. Returns cfg.

    CamillaDSP's rate-adjust servo works on the RESAMPLER's ratio. With no resampler in the pipeline
    it has nothing to trim but the capture DEVICE's own rate -- and several engines reading subdevices
    of one snd-aloop card then all reach for the same timer, which is how a second engine comes up
    Running and then falls silent.

    This existed as a hand-written `else` on the measurement path and as an unconditional True on the
    playback path, and the playback path was correct only because it always captured 44.1 kHz into a
    48 kHz correction and so always HAD a resampler. The day the source could be 48 kHz that
    coincidence ended. Derived, not set twice: a caller can add a resampler or not, and the flag
    follows.

    Alsa only. On CoreAudio the flag is how a virtual cable's clock is tuned to the DAC (there is no
    shared timer to fight over), so the macOS path sets it deliberately without a resampler.
    """
    d = cfg.get("devices") or {}
    if not d:
        return cfg
    cap_type = str((d.get("capture") or {}).get("type", ""))
    if cap_type in ("RawFile", "WavFile", "Stdin"):
        # A PIPE HAS NO CLOCK, so there is nothing for the servo to track and it must be off.
        # This branch exists because the `else` below would otherwise catch it and set the flag
        # TRUE -- that branch was written for CoreAudio/WASAPI, where a virtual cable does have a
        # clock. CamillaDSP accepts `enable_rate_adjust: true` on a RawFile capture and reports
        # nothing whatever (checked: `Config is valid`), so this would have been silently wrong
        # and the only symptom would be a servo chasing a rate it cannot measure.
        d["enable_rate_adjust"] = False
        d.pop("resampler", None)
    elif cap_type.startswith("Alsa"):
        d["enable_rate_adjust"] = bool(d.get("resampler"))
    else:
        # CoreAudio/WASAPI: the flag is how a virtual cable's clock is tuned to the DAC, and there
        # is no shared snd-aloop timer for engines to fight over. Deliberate, and stated here rather
        # than left to whichever of four copies of the devices block a path happened to return.
        d["enable_rate_adjust"] = True
    return cfg


def _assemble_config(
    *,
    fs: int,
    out_channels: int,
    corr_files: dict[int, str],
    capture_device: str,
    playback_device: str,
    backend: str = "CoreAudio",
    chunksize: int = CHUNKSIZE,
    volume_db: float = 0.0,
    makeup_db: float = 0.0,
    limiter: bool = True,
    bass: dict | None = None,
    channel_gains: dict | None = None,
    channel_delays: dict | None = None,
    loudness: dict | None = None,
    lf_modes: dict | None = None,
    cap_sections: dict | None = None,
    capture_format: str = "F32",
    capture_loopback: bool = False,
    playback_format: str = "F32",
    in_channels: int = 2,
    strips=None,
) -> dict:
    """Assemble a CamillaDSP config dict.

    bass (optional): {
        "crossover_hz": 80, "sub_channel": 2, "main_channels": [0, 1],
        "sub_from": [0, 1], "sub_gain_db": -6.0, "sub_delay_ms": 0.0,
    }
    channel_gains: {ch: dB}   per-channel trim (inter-channel level match)
    channel_delays: {ch: ms}  per-channel delay (inter-channel time alignment)
    loudness (optional): dynamic equal-loudness compensation tied to the main
        volume — {"reference_level": -20.0, "low_boost": 8.0, "high_boost": 4.0}.
        Boosts bass/treble progressively as volume drops below reference_level.
    """
    # The program source's channel count. Was hardcoded to 2, which is right for a stereo
    # loopback and wrong for anything with a multichannel input -- an 8-in HAT, a mixer, a
    # multichannel interface. Still defaults to 2, so nothing that does not ask changes.
    n_capture = max(1, int(in_channels))
    channel_gains = channel_gains or {}
    channel_delays = channel_delays or {}

    if strips is not None:
        # The declarative path: a HardwareConfig compiles to the same primitives the fixed
        # recipes below emit by hand. Kept as a separate branch rather than a rewrite so the
        # measured path is untouched by construction — there is no version of this change
        # that silently alters an existing profile's config.
        #
        # The design's inter-channel LEVEL TRIMS and DELAYS are folded into the strips here. This
        # branch used to drop both on the floor: it took neither argument, so a routing-based
        # playback -- which is every appliance playback -- ran with the channels unmatched in level
        # and unaligned in time, while `inter_channel_align` had computed both, `play_profile`
        # passed both, and the profile stored the delays. Measured on a 4.1: rears 5.6 and 7.9 dB
        # hot, and rear/sub delays of 5.2/13.1 ms simply absent. Folded into the strip's own gain
        # and delay rather than emitted as separate filters, so there is exactly one of each per
        # output and the design's number and the user's cannot disagree.
        if channel_gains or channel_delays:
            import dataclasses as _dc
            # Keyed by the LOGICAL channel, which is not `st.out` once a strip has been remapped
            # onto a card's local channels -- `lf_source_channel` is what survives that remap, and
            # is already the idiom here for the correction and mode-null filters. Getting this
            # wrong is silent and audible: on a 4.1 mapped FL,FR->0,1 RL,RR->4,5 SUB->3, indexing
            # by the hardware number put RR's -7.9 dB and 5.3 ms onto the SUB and the sub's 13.1 ms
            # onto RL -- every trim applied to the wrong speaker, which is worse than none.
            def _logical(st):
                return st.logical
            strips = [_dc.replace(
                st,
                gain_db=float(st.gain_db) + float(channel_gains.get(_logical(st), 0.0)),
                delay_ms=float(st.delay_ms) + float(channel_delays.get(_logical(st), 0.0)))
                for st in strips]
        return _build_from_strips(
            strips=strips, fs=fs, in_channels=n_capture, out_channels=out_channels,
            corr_files=corr_files, capture_device=capture_device,
            playback_device=playback_device, backend=backend, chunksize=chunksize,
            volume_db=volume_db, makeup_db=makeup_db, limiter=limiter, loudness=loudness,
            capture_format=capture_format, capture_loopback=capture_loopback,
            playback_format=playback_format, lf_modes=lf_modes,
            cap_sections=cap_sections)

    filters: dict = {}
    for ch, fname in corr_files.items():
        filters[f"corr_{ch}"] = {
            "type": "Conv",
            "parameters": {"type": "Wav", "filename": fname, "channel": 0},
        }
    for ch, g in channel_gains.items():
        if abs(g) > 1e-3:
            filters[f"lvl_{ch}"] = {"type": "Gain",
                                    "parameters": {"gain": float(g), "scale": "dB",
                                                   "inverted": False, "mute": False}}
    for ch, ms in channel_delays.items():
        if ms > 1e-3:
            filters[f"align_{ch}"] = {"type": "Delay",
                                      "parameters": {"delay": float(ms), "unit": "ms",
                                                     "subsample": True}}
    if loudness:
        filters["loudness"] = {"type": "Loudness", "parameters": {
            "fader": "Main",
            "reference_level": float(loudness.get("reference_level", -20.0)),
            "low_boost": float(loudness.get("low_boost", 8.0)),
            "high_boost": float(loudness.get("high_boost", 4.0)),
            "attenuate_mid": False}}
    filters["volume"] = {"type": "Gain",
                         "parameters": {"gain": float(volume_db) + float(makeup_db),
                                        "scale": "dB", "inverted": False, "mute": False}}
    if limiter:
        # Soft-clip brickwall at 0 dBFS — catches makeup-gain overshoot so the
        # user can push loudness up without hard clipping. Transparent until the
        # signal would exceed full scale.
        filters["limiter"] = {"type": "Limiter",
                              "parameters": {"soft_clip": True, "clip_limit": 0.0}}

    if bass:
        xo = bass["crossover_hz"]
        filters["xo_hp"] = {"type": "BiquadCombo",
                            "parameters": {"type": "LinkwitzRileyHighpass", "freq": xo, "order": 4}}
        filters["xo_lp"] = {"type": "BiquadCombo",
                            "parameters": {"type": "LinkwitzRileyLowpass", "freq": xo, "order": 4}}
        filters["sub_delay"] = {"type": "Delay",
                                "parameters": {"delay": bass.get("sub_delay_ms", 0.0),
                                               "unit": "ms", "subsample": True}}

    mixers: dict = {}
    pipeline: list = []

    # ---- low-frequency mode control: mono-fold the bass, per-source LF drive ----
    if lf_modes and out_channels == 2:
        xo = lf_modes["crossover_hz"]
        filters["lfm_hp"] = {"type": "BiquadCombo", "parameters": {
            "type": "LinkwitzRileyHighpass", "freq": xo, "order": 4}}
        filters["lfm_lp"] = {"type": "BiquadCombo", "parameters": {
            "type": "LinkwitzRileyLowpass", "freq": xo, "order": 4}}
        filters["lfm_delay"] = {"type": "Delay", "parameters": {
            "delay": float(lf_modes.get("delay_ms", 0.0)), "unit": "ms", "subsample": True}}
        for ch, fn in lf_modes["fir_files"].items():
            filters[f"lfm_{ch}"] = {"type": "Conv",
                                     "parameters": {"type": "Wav", "filename": fn, "channel": 0}}
        if lf_modes.get("invert"):
            filters["lfm_pol"] = {"type": "Gain", "parameters": {
                "gain": 0.0, "scale": "dB", "inverted": True, "mute": False}}
        half = -6.0206                                    # ½(L+R) mono fold, per source
        mixers["lf_split"] = {"channels": {"in": 2, "out": 4}, "mapping": [
            {"dest": 0, "sources": [{"channel": 0, "gain": 0.0, "inverted": False}]},
            {"dest": 1, "sources": [{"channel": 1, "gain": 0.0, "inverted": False}]},
            {"dest": 2, "sources": [{"channel": 0, "gain": half, "inverted": False},
                                    {"channel": 1, "gain": half, "inverted": False}]},
            {"dest": 3, "sources": [{"channel": 0, "gain": half, "inverted": False},
                                    {"channel": 1, "gain": half, "inverted": False}]}]}
        mixers["lf_sum"] = {"channels": {"in": 4, "out": 2}, "mapping": [
            {"dest": 0, "sources": [{"channel": 0, "gain": 0.0, "inverted": False},
                                    {"channel": 2, "gain": 0.0, "inverted": False}]},
            {"dest": 1, "sources": [{"channel": 1, "gain": 0.0, "inverted": False},
                                    {"channel": 3, "gain": 0.0, "inverted": False}]}]}
        pipeline.append({"type": "Mixer", "name": "lf_split"})
        for ch in (0, 1):                                # mains: correction + highpass
            nm = [n for n in (f"corr_{ch}", f"lvl_{ch}" if f"lvl_{ch}" in filters else None,
                              f"align_{ch}" if f"align_{ch}" in filters else None, "lfm_hp") if n]
            pipeline.append({"type": "Filter", "channels": [ch], "names": nm})
        for lc in (2, 3):                                # LF: drive fir + lowpass + delay/pol
            src = lc - 2
            nm = [f"lfm_{src}", "lfm_lp", "lfm_delay"]
            if lf_modes.get("invert"):
                nm.append("lfm_pol")
            pipeline.append({"type": "Filter", "channels": [lc], "names": nm})
        pipeline.append({"type": "Mixer", "name": "lf_sum"})
        for ch in (0, 1):                                # master gain AFTER the sum
            nm = (["loudness"] if loudness else []) + ["volume"] + (["limiter"] if limiter else [])
            pipeline.append({"type": "Filter", "channels": [ch], "names": nm})
        return {
            "devices": _devices_stanza(
                fs=fs, chunksize=chunksize, backend=backend, capture_device=capture_device,
                in_channels=n_capture, capture_format=capture_format,
                capture_loopback=capture_loopback, playback_device=playback_device,
                out_channels=out_channels, playback_format=playback_format),
            "filters": filters, "mixers": mixers, "pipeline": pipeline}

    # A mixer is needed when routing stereo -> N outputs (bass management) or
    # when the output channel count differs from the capture count.
    if bass or out_channels != n_capture:
        mapping = []
        mains = bass["main_channels"] if bass else [0, 1]
        for i, ch in enumerate(mains[:n_capture]):
            mapping.append({"dest": ch,
                            "sources": [{"channel": i, "gain": 0.0, "inverted": False}]})
        if bass:
            sub_sources = [{"channel": c, "gain": bass.get("sub_gain_db", -6.0),
                            "inverted": False} for c in bass["sub_from"]]
            mapping.append({"dest": bass["sub_channel"], "sources": sub_sources})
        mixers["route"] = {"channels": {"in": n_capture, "out": out_channels}, "mapping": mapping}
        pipeline.append({"type": "Mixer", "name": "route"})

    for ch in range(out_channels):
        names: list[str] = []
        if ch in corr_files:
            names.append(f"corr_{ch}")
        if f"lvl_{ch}" in filters:
            names.append(f"lvl_{ch}")
        if f"align_{ch}" in filters:
            names.append(f"align_{ch}")
        if bass:
            if ch in bass["main_channels"]:
                names.append("xo_hp")
            if ch == bass["sub_channel"]:
                names += ["xo_lp", "sub_delay"]
        if loudness:
            names.append("loudness")
        names.append("volume")
        if limiter:
            names.append("limiter")           # last: catch any overshoot to 0 dBFS
        pipeline.append({"type": "Filter", "channels": [ch], "names": names})

    return {
        "devices": _devices_stanza(
            fs=fs, chunksize=chunksize, backend=backend, capture_device=capture_device,
            in_channels=n_capture, capture_format=capture_format,
            capture_loopback=capture_loopback, playback_device=playback_device,
            out_channels=out_channels, playback_format=playback_format),
        "filters": filters,
        "mixers": mixers,
        "pipeline": pipeline,
    }


def program_gain_db(fir, fs: int, nfft: int = 1 << 16) -> float:
    """The loudness change a correction FIR imposes on typical program material.

    Summed over auditory (ERB-wide) bands on an ERB-spaced grid, weighted by the
    program energy in each band (pink — equal power per octave, a good stand-in for
    music). This is what "does this profile sound louder?" actually depends on: a
    mid-band median ignores that a broad bass lift adds real loudness, while a
    narrow band contributes almost none however large it is.

    An approximation to a loudness model (Moore & Glasberg 2007), not a
    reimplementation of one: no outer/middle-ear filter, no excitation spreading,
    no compressive specific-loudness — those change the number by a fraction of a
    dB here, while the auditory-bandwidth weighting is the part that matters.
    """
    from .analyze import erb_hz
    H = np.abs(np.fft.rfft(np.asarray(fir, dtype=float), nfft))
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    lo, hi = 30.0, min(16000.0, 0.45 * fs)
    # ERB-spaced grid: equal steps on the ERB-rate scale = one auditory channel each
    def rate(x):                       # ERB-number scale (Glasberg & Moore 1990)
        return 21.4 * np.log10(1.0 + 0.00437 * x)
    n = 160
    inv = np.linspace(rate(lo), rate(hi), n)
    fb = (10.0 ** (inv / 21.4) - 1.0) / 0.00437
    gains = np.interp(fb, f, H ** 2)               # power response per band
    w = erb_hz(fb) / fb                            # pink program energy in each ERB
    return float(10.0 * np.log10(max(np.sum(w * gains) / np.sum(w), 1e-12)))


def headroom_volumes(corrections: dict):
    """Return (corrected_volume_db, passthrough_volume_db, headroom_db).

    corrected_volume cancels the correction's *program loudness* (see
    program_gain_db), so every profile plays at the same perceived level: switching
    profiles, raising Max Boost, or changing target tilt no longer moves the volume.
    Two earlier references both failed here — the FIR *peak* attenuated everything
    by the single loudest boost (a 12 dB profile played 6 dB quieter than a 6 dB one
    for identical music), and a mid-band median ignored broad bass/treble shelves
    that genuinely change loudness. Bands that exceed 0 dBFS are caught by the
    limiter — its stated job.

    passthrough_volume is 0 dB: the flat bypass is then loudness-matched to the
    corrected path, which is what makes the A/B (and the blind test) unbiased —
    level mismatch is the single biggest confound in informal listening comparisons.
    """
    if not corrections:
        return 0.0, 0.0, 0.0
    nfft = 1 << 16
    peaks, gains = [], []
    for c in corrections.values():
        H = 20.0 * np.log10(np.abs(np.fft.rfft(c.fir, nfft)) + 1e-12)
        peaks.append(float(H.max()))
        gains.append(program_gain_db(c.fir, c.fs, nfft))
    g = float(np.mean(gains))
    return round(-g, 2), 0.0, round(max(0.0, max(peaks) - g), 2)


#: A channel whose measured response never rises within this of the loudest channel's mid-band level
#: does not reproduce the mid-band at all -- it is a subwoofer, not a quiet main. Levels for such a
#: channel mean nothing in that band and must not be compared there.
BAND_LIMITED_BELOW_DB = -18.0


def _level_trims(corrections: dict, roles: dict | None = None) -> dict:
    """Per-channel attenuation so the channels match, comparing each pair where they OVERLAP.

    `level_db` is the median across 200-2000 Hz, which is the mid-band for a loudspeaker and the
    STOPBAND for a subwoofer. Comparing them there is meaningless, and the result was not a small
    error: on this appliance's 2.1 the sub measured -89 dB against the mains' -39, so "attenuate the
    louder channels down to the quietest" trimmed both mains by 49 dB. Same mistake in the same
    place as the arrival that had no transient and the plot that lifted the sub 44.7 dB -- a
    band-limited output judged by a full-range measure.

    So a band-limited channel is identified (explicitly by `roles[ch] == "sub"` when routing is
    known, or because its mid-band sits far below the loudest channel's) and left alone: its level
    relative to the mains is a CROSSOVER decision, set by the routing's own gain and by what the
    alignment measures in the shared band, not by matching mid-band medians it has no business
    having. Full-range channels are matched to each other exactly as before.
    """
    levels = {ch: c.level_db for ch, c in corrections.items()}
    if not levels:
        return {}
    role_map = {int(k): str(v) for k, v in (roles or {}).items()}
    loudest = max(levels.values())
    full = {
        ch: lv for ch, lv in levels.items()
        if role_map.get(int(ch)) != "sub" and (lv - loudest > BAND_LIMITED_BELOW_DB)
    }
    if not full:                        # every channel is band-limited: nothing to match against
        return {ch: 0.0 for ch in levels}
    ref = min(full.values())
    return {ch: (round(ref - lv, 2) if ch in full else 0.0) for ch, lv in levels.items()}


def inter_channel_align(corrections: dict, fs: int, arrivals: dict | None = None,
                        max_delay_ms: float = 20.0, roles: dict | None = None):
    """Compute per-channel level trims and delays for inter-channel alignment.

    Level: attenuate louder channels down to the quietest (never boost) so L/R
    (and any others) match in the mids. Delay: advance nothing — delay the
    earlier-arriving channels so all direct sounds coincide.

    `arrivals` maps channel -> direct-sound arrival sample (from measurement);
    if omitted, only level trims are returned.
    """
    if not corrections:                 # passthrough / no correction designed
        return {}, {}
    gains = _level_trims(corrections, roles=roles)

    delays = {}
    if arrivals:
        # Only channels whose arrival was actually MEASURED are in here (see
        # sweep.arrival_is_measurable). A missing one must not become 0 by default and must not be
        # invented: the reference is the latest MEASURED arrival, and a channel with none is left
        # alone rather than aligned to a guess. What put the crossover 338 degrees out was the
        # opposite -- an unmeasurable subwoofer arrival that happened to be the largest number, so
        # it became the reference and both mains were delayed 11.7 and 15.4 ms to meet it.
        arrivals = {int(c): int(v) for c, v in arrivals.items() if v is not None}
    if arrivals:
        latest = max(arrivals.values())
        delays = {ch: min(max_delay_ms, round((latest - arrivals[ch]) / fs * 1e3, 3))
                  for ch in arrivals}
    return gains, delays


def _card_out_channels(device: str) -> int:
    """Playback channels the named device reports, or 0 when it cannot be asked.

    Read rather than guessed, because a device that accepts ONLY its exact channel count is the
    common case (cheap USB DACs). Tries the ALSA card list first -- an "hw:Audio" names a card --
    then PortAudio's own device list, which is what a CoreAudio/WASAPI device name resolves through.
    """
    dev = (device or "").strip()
    if not dev:
        return 0
    try:
        from . import devices as _dev
        want = dev.split(":")[-1].split(",")[0]
        for c in _dev.list_cards():
            if c.get("id") == want:
                return int(c.get("out", 0) or 0)
    except Exception:
        pass
    try:
        from .measure import query_devices
        for d in query_devices():
            if d.get("name") == dev:
                return int(d.get("out", 0) or 0)
    except Exception:
        pass
    return 0


def _capture_channels(capture_device, want: int) -> int:
    """How many channels to open the capture with: the DEVICE's count when it has more than the
    routing needs.

    snd-aloop requires both ends of a subdevice to agree, so a fan-out carrying an 8-channel source
    cannot be opened as two channels -- it simply fails, from every engine at once. Extra channels are
    harmless (the mixer ignores them); the routing still decides what is used.
    """
    try:
        from . import devices as _dev
        got = _dev.running(capture_device).channels
        return max(int(want), int(got)) if got else int(want)
    except Exception:
        return int(want)


def build_device_config(cfg, device, corr_files, *, lf_modes=None, cap_sections=None,
                        capture_device,
                        capture_samplerate=None, capture_format="S32_LE",
                        playback_format="F32_LE", backend="Alsa",
                        volume_db=0.0, makeup_db=0.0, loudness=None, out_channels=None,
                        channel_gains=None):
    """One CamillaDSP config for a SINGLE output card, from the patchbay HardwareConfig.

    The strips that play out of `device` are remapped to that card's local channels (out ->
    device_channel) and compiled by exactly the same path that compiles all strips for a single
    device -- so a card is just a smaller instance of the same thing, and the sub is a normal strip
    (L+R sum via its sends, low-pass via its `lowpass`), not a special config. Distinct cards get
    distinct configs and therefore distinct engines, which is what keeps their independent clocks
    from fighting (ALSA `type multi` would not). Captures the card's own loopback-tee fanout at the
    loopback's native rate and resamples up with rate-adjust, so each engine disciplines its own DAC.
    """
    subset, local_ch = cfg.remapped_for_device(device)
    local_strips, local_corr, max_ch = [], {}, -1
    # The design's inter-channel LEVEL TRIMS, keyed by logical channel. Folded into the strip's own
    # gain rather than emitted separately, so there is one gain per output and the two cannot
    # disagree -- the strip's number is the user's, this one is the measurement's.
    #
    # It had no way in at all before. `inter_channel_align` computed the trims, the playback path
    # passed them as `channel_gains`, and this compiler -- which is what the appliance actually
    # plays through -- simply had no such parameter, so they were dropped on the floor. Measured on
    # a 4.1: the rears ran 5.6 and 7.9 dB hot against the fronts, correctly computed by the design and
    # never applied, which reads as a soundstage pulled to the back of the room.
    import dataclasses

    trims = {int(k): float(v) for k, v in (channel_gains or {}).items()}
    # `subset` is already remapped by `remapped_for_device`, which is the single owner of that
    # rewrite -- so each strip's `out` is this card's channel and `logical` is what the design
    # keyed on. Only the trim has to be folded in here, and it is keyed by LOGICAL channel.
    for st in subset:
        ch, logical = int(st.out), st.logical
        local = dataclasses.replace(st, gain_db=float(st.gain_db) + trims.get(logical, 0.0))
        local_strips.append(local)
        if st.source == "corrected" and logical in corr_files:
            local_corr[ch] = corr_files[logical]
        max_ch = max(max_ch, ch)
    # Size to what the CARD actually accepts, not to the highest channel we happen to drive. A sub
    # on channel 0 of a stereo DAC needs a 2-channel stream: cheap USB cards accept EXACTLY their
    # channel count and reject anything narrower (snd_pcm_hw_params_set_channels: Invalid argument),
    # so the unused channels are simply left silent by the route mixer.
    n_out = int(out_channels) if out_channels else max(max_ch + 1, _card_out_channels(device))
    # Only the drives for channels this card actually carries, so an engine never references a
    # filter file for a speaker on another card.
    local_lf = None
    if lf_modes and lf_modes.get("fir_files"):
        mine = {int(c): f for c, f in lf_modes["fir_files"].items()
                if any(s.logical == int(c) for s in local_strips)}
        if mine:
            local_lf = dict(lf_modes, fir_files=mine)
    d = build_config(
        fs=cfg.fs, out_channels=n_out, corr_files=local_corr, lf_modes=local_lf,
        # Only this card's channels, keyed to its LOCAL channel numbers -- the same remap the
        # correction and LF filters get just above, or a 2.1's sub would look for section
        # "cap_2" on a card whose channels are 0 and 1.
        cap_sections={local_ch[int(k)]: v for k, v in (cap_sections or {}).items()
                      if int(k) in local_ch},
        capture_device=capture_device, playback_device=device, backend=backend,
        volume_db=volume_db, makeup_db=makeup_db, loudness=loudness,
        capture_format=capture_format, playback_format=playback_format,
        in_channels=_capture_channels(capture_device, cfg.inputs), strips=local_strips)
    if capture_samplerate and int(capture_samplerate) != cfg.fs:
        d["devices"]["capture_samplerate"] = int(capture_samplerate)
        d["devices"]["resampler"] = {"type": "AsyncSinc", "profile": "Balanced"}
    # rate-adjust follows the resampler rather than being decided again here; see
    # enforce_rate_adjust for why the two can never be set independently.
    return enforce_rate_adjust(d)


def write_config(path: str, config: dict) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(config, fh, sort_keys=False)


# ---- filter export to other ecosystems --------------------------------------

def export_fir_wav(path: str, corrections: dict) -> None:
    """Interleaved multichannel FIR WAV for generic convolution engines."""
    chans = sorted(corrections)
    n = max(len(corrections[ch].fir) for ch in chans)
    data = np.zeros((n, len(chans)), dtype=np.float32)
    for i, ch in enumerate(chans):
        f = corrections[ch].fir
        data[:len(f), i] = f
    sf.write(path, data, corrections[chans[0]].fs, subtype="FLOAT")


def export_equalizer_apo(cfg_path: str, corrections: dict, wav_dir: str) -> None:
    """Per-channel FIR WAVs + an APO-format (Windows) convolution config."""
    os.makedirs(wav_dir, exist_ok=True)
    names = {0: "L", 1: "R"}
    lines = ["# Generated by corrector"]
    for ch, c in sorted(corrections.items()):
        w = os.path.join(wav_dir, f"apo_ch{ch}.wav")
        sf.write(w, c.fir.astype(np.float32), c.fs, subtype="FLOAT")
        lines.append(f"Channel: {names.get(ch, str(ch + 1))}")
        lines.append(f"Convolution: {os.path.basename(w)}")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def enable_resampling(cfg: dict, capture_samplerate: int) -> dict:
    """Enable CamillaDSP's async resampler so a source at `capture_samplerate`
    (e.g. 44100) plays through a pipeline/FIR at a different rate without a
    rate-mismatch error."""
    cfg["devices"]["capture_samplerate"] = capture_samplerate
    cfg["devices"]["resampler"] = {"type": "AsyncSinc", "profile": "Balanced"}
    return cfg


# ---- what a config must never be ---------------------------------------------------------------


def _conv_channels(cfg: dict) -> set:
    """Channels whose pipeline chain includes a Conv filter -- i.e. that are being CORRECTED."""
    filters = cfg.get("filters") or {}
    convs = {k for k, v in filters.items() if (v or {}).get("type") == "Conv"}
    out = set()
    for st in (cfg.get("pipeline") or []):
        if st.get("type") != "Filter":
            continue
        if set(st.get("names") or []) & convs:
            out.update(int(c) for c in (st.get("channels") or []))
    return out


def config_problems(cfg: dict, previous: dict | None = None) -> list:
    """Why this config must not be sent to an engine. [] when it is safe.

    The structural gap this closes: FIVE independent paths build a CamillaDSP config -- the primary
    start, the per-card builder, the measurement hot-swap, the routing follow, and the volume-only
    swap -- and every one of them could emit a config that is missing something essential. Nothing
    checked before it reached the engine, so the failure mode was always the same shape: playback
    continues, no error anywhere, and the room sounds wrong until a person notices.

    It has happened three times. A routing follow that rebuilt the whole processing and dropped
    every Conv filter, so the correction, trims and delays vanished and the fronts went muffled
    with the sub too strong. Before that, the same builder imposing the measurement excitation's
    sends on a routing change. Before that, a secondary engine built with no Conv filters at all,
    so a subwoofer ran uncorrected for a whole session.

    Unit tests did not catch any of them, and could not have: each builder was correct in
    isolation. What was missing is an invariant on the ARTEFACT, checked at the one place every
    path funnels through.

    Two kinds of check:

    * **Self-consistency**, which needs nothing external -- a pipeline step naming a filter or
      mixer that does not exist is a config that cannot do what it says.
    * **Non-regression** against `previous`, when given -- a channel that WAS being corrected and
      now is not. A hot-swap is a modification; silently losing a whole class of processing is
      not a modification anyone asked for. Measurement legitimately replaces processing and says
      so explicitly rather than being exempted by guesswork.

    **What may go in here, and what may not.** This function REFUSES a config, and a refused config
    on a live appliance means the room keeps playing the old one. So a false positive here is worse
    than the bug it was trying to catch: it turns a cosmetic mistake into a system that will not
    take a new correction. Every check below therefore rests on the artefact alone and describes a
    config that cannot do what it says -- an index outside its own declared range, a dest defined
    twice, a channel the stream does not have. Checks that need to know what the user INTENDED
    (is this output supposed to be corrected? is this speaker supposed to be driven?) do not belong
    here, because the legitimate exceptions -- a muted strip, a narrowed programme, the LF fold
    replacing the front pair's per-strip processing -- are exactly the cases that would be refused.
    Those belong to the routing matrix (tests/test_routing_matrix.py), which knows the intent.
    """
    bad = []
    filters = set((cfg.get("filters") or {}).keys())
    mixers = set((cfg.get("mixers") or {}).keys())
    devs = cfg.get("devices") or {}
    n_out = int(((devs.get("playback") or {}).get("channels")) or 0)
    n_in = int(((devs.get("capture") or {}).get("channels")) or 0)

    for i, st in enumerate(cfg.get("pipeline") or []):
        if st.get("type") == "Filter":
            missing = [n for n in (st.get("names") or []) if n not in filters]
            if missing:
                bad.append(f"pipeline step {i} names filters that do not exist: "
                           + ", ".join(missing))
            # A step aimed at a channel the stream does not have. The remap from logical to a
            # card's local channels is where this comes from, and it is the same arithmetic that
            # put one channel's trims on another -- except that here the number is out of range, so
            # the artefact can say so on its own. A 2.1's sub is logical channel 2 and hardware
            # channel 0 on its own card; the version that forgot to remap aimed a filter at
            # channel 2 of a two-channel stream.
            outside = [int(c) for c in (st.get("channels") or [])
                       if n_out and not 0 <= int(c) < n_out]
            if outside:
                bad.append(f"pipeline step {i} filters channel(s) "
                           + ", ".join(str(c) for c in outside)
                           + f", but the playback stream has {n_out}")
        elif st.get("type") == "Mixer" and st.get("name") not in mixers:
            bad.append(f"pipeline step {i} names mixer {st.get('name')!r}, which does not exist")

    for name, mx in (cfg.get("mixers") or {}).items():
        chans = (mx or {}).get("channels") or {}
        m_in, m_out = int(chans.get("in") or 0), int(chans.get("out") or 0)
        seen = set()
        for m in (mx.get("mapping") or []):
            dest = int(m.get("dest", -1))
            # A dest defined twice is a config with two answers for one speaker, and which one
            # wins is not something to leave to the engine.
            if dest in seen:
                bad.append(f"mixer {name!r} maps output {dest} more than once")
            seen.add(dest)
            if m_out and not 0 <= dest < m_out:
                bad.append(f"mixer {name!r} maps output {dest}, but it declares {m_out}")
            for src in (m.get("sources") or []):
                ch = int(src.get("channel", -1))
                if m_in and not 0 <= ch < m_in:
                    bad.append(f"mixer {name!r} takes input {ch} for output {dest}, "
                               f"but it declares {m_in} input(s)")
        # The mixer's own width must be the stream's. These disagreeing is how a routing change
        # built for one layout reached an engine opened for another: every index is individually
        # in range, and the whole thing is still wrong.
        if n_out and m_out and m_out != n_out:
            bad.append(f"mixer {name!r} declares {m_out} output(s) but the playback stream "
                       f"has {n_out}")
        if n_in and m_in and m_in != n_in:
            bad.append(f"mixer {name!r} declares {m_in} input(s) but the capture stream "
                       f"has {n_in}")
    if previous:
        lost = sorted(_conv_channels(previous) - _conv_channels(cfg))
        if lost:
            bad.append("channel(s) " + ", ".join(str(c) for c in lost)
                       + " would lose their correction; a routing or volume change must not "
                         "rebuild the processing")
    return bad
