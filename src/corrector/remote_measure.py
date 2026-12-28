"""Measuring the room through the running engines: sweeps, probes, and putting things back.

Split out of `remote.py`. A measurement is the one thing that deliberately takes the system apart
-- it stops engines, borrows devices, and plays test signals out of the user's speakers -- so the
invariants here are about restoring what it borrowed.

**Both sides of a split measurement build the excitation from the same parameters.** A fix reasoned
from `staggered_excitation` once shipped without checking that `play_sweep_hotswap` writes a
*stereo* excitation, and corrected nothing.

**The watchdog must not fight a sweep.** `_measuring()` is why: the sweep stops the engine on
purpose, and a watchdog resuming underneath it would be inaudible in the logs and obvious in the
measurement.
"""
from __future__ import annotations

import json
import os

from . import plat
from .remote_base import _FANOUTS, _JOBS, _PROD_SOURCE, _local
from .remote_play import _output, _requested_output, _resume_playback
from .service_engine import CAM, PLAY
from .service_state import STATE

#: Silence before the first burst/sweep, seconds. Longer than the normal lead on purpose: each
#: engine's capture latency is whatever its buffer servo (AsyncSinc + rate-adjust) settles to, and
#: that convergence is what makes the cross-card offset repeatable rather than a function of which
#: engine happened to start first. Give the servos time to settle before anything is measured.
MEAS_SETTLE_S = 2.0


def _focus(only_out, corrected: bool = False) -> str:
    """Point every engine at `only_out` -- one output, or a GROUP of them -- by config swap.

    A group, because a correction measurement legitimately excites several outputs together (a
    stereo pair measured as one, which is how the mixed-mode capture works) while alignment excites
    exactly one at a time. Sequential-only meant the correction sweep could not use this path at all,
    so it fell back to playing straight at a device -- and a 2.1's three logical channels do not fit
    a two-channel card: "aplay -D hw:Audio: Channels count non available".
    """
    build = (lambda live, cfg, dev, out: _hotswap_pipeline(live, cfg, dev, out, corrected=True)) \
        if corrected else _hotswap_pipeline
    return PLAY.measure_focus(only_out, build)


def _hotswap_pipeline(live: dict, cfg, dev: str, only_out, corrected: bool = False,
                      excite: bool = True) -> dict:
    """`live` (an engine's RUNNING config) with only its PROCESSING replaced, for measurement.

    The devices section is carried over untouched -- that is the whole point. CamillaDSP only
    hot-swaps seamlessly when devices are unchanged, and an unchanged devices section is also what
    guarantees no cable is reopened. Everything downstream is rebuilt from the routing with every
    output muted except `only_out` (one output, or a group of them), so exactly what is being
    measured is excited through its own real path, crossover, trim and delay included.
    """
    import copy
    import dataclasses
    from . import export, plat
    live_outs = None if only_out is None else {
        int(o) for o in (only_out if isinstance(only_out, (list, tuple, set, frozenset))
                         else [only_out])}
    # Every measured output is driven from the EXCITATION's own channels, not from whatever input
    # the programme routing sends it. `play_sweep_hotswap` writes a STEREO excitation -- the same
    # content on bus channels 0 and 1 for every segment -- and isolates one output at a time purely
    # by this mute pattern. So a strip reaches its speaker only if it takes a send from 0 or 1.
    #
    # That was invisible while every routing was identity (out k <- in k) and broke the moment an
    # input could be ASSIGNED a role: a 4.1 whose rears were wired to ports 4 and 5 and whose LFE
    # was on port 3 took inputs 6, 7 and 5, none of which the excitation ever writes -- so the sweep
    # played the fronts and then went silent for the sub and both rears. Heard before it was
    # measured, which is the whole problem with a silent failure inside a measurement.
    #
    # `out % 2` rather than a fixed channel, so a stereo PAIR measured as one group (which is how
    # the mixed-mode capture works) still gets left on the left and right on the right -- exactly
    # what outputs 0 and 1 did before any of this. Every further output takes a full-level sweep,
    # which is all a single-output segment needs.
    #
    # Only the SENDS are replaced. Crossover, trim, delay and correction stay, because those are
    # deliberately part of the measured path; which channel the excitation arrives on is a property
    # of the measurement rather than of the programme.
    from .hardware import Send
    strips = [dataclasses.replace(s, mute=(live_outs is not None and int(s.out) not in live_outs),
                                  **({"sends": [Send(input=int(s.out) % 2)]} if excite else {}))
              for s in cfg.strips]
    # A DESIGN pass measures the raw speaker and room, so no correction -- designing on top of the
    # correction would be designing on top of itself. A VERIFY pass is the opposite: it exists to
    # measure what the listener actually hears, which is the corrected chain. Same excitation, same
    # isolation, one flag (MeasureParams.include_correction, which until now was declared and never
    # read anywhere).
    corr, makeup = PLAY.corrections() if corrected else ({}, 0.0)
    lf = PLAY.lf_modes() if corrected else None
    caps = PLAY.cap_sections() if corrected else {}
    built = export.build_device_config(
        dataclasses.replace(cfg, strips=strips), dev, corr, lf_modes=lf, cap_sections=caps,
        makeup_db=makeup,
        capture_device=live["devices"]["capture"].get("device", "-"), capture_samplerate=None,
        capture_format=live["devices"]["capture"]["format"],
        playback_format=live["devices"]["playback"]["format"],
        backend=plat.camilla_backend(),
        out_channels=int(live["devices"]["playback"]["channels"]))
    out = copy.deepcopy(live)
    for k in ("filters", "mixers", "pipeline"):
        out[k] = built.get(k, [] if k == "pipeline" else {})
    cap_ch = int((live.get("devices") or {}).get("capture", {}).get("channels") or 0)
    if cap_ch > 0 and (out.get("mixers") or {}).get("route"):
        out["mixers"]["route"].setdefault("channels", {})["in"] = cap_ch
    return out


def _await_program(stop, timeout: float, quiet_db: float = -70.0) -> float:
    """When the program signal actually reached the engines (monotonic), or 0.0 if never.

    Observed, not assumed. The engines report their own CAPTURE level, and the buffer leads in with
    silence, so the first burst's arrival is a thing that can be watched for. It has to be: `aplay`
    spends time writing a temp file, spawning, opening the loopback and prefilling it before a
    single sample moves, which measured ~0.4 s on this appliance -- MORE than the gap between
    bursts. Scheduling the pipeline swaps on the wall clock instead put every swap that far early,
    so each burst was radiated partly by the previous output and partly by its own: the right
    speaker heard the noise twice, the sub heard two signals at two levels.
    """
    import time as _t
    t_end = _t.monotonic() + timeout
    while not stop.is_set() and _t.monotonic() < t_end:
        try:
            lv = (PLAY.primary.levels() or {}).get("capture_rms") or []
        except Exception:
            lv = []
        if lv and max(float(x) for x in lv) > quiet_db:
            return _t.monotonic()
        _t.sleep(0.02)
    return 0.0


def play_noise(params: dict) -> dict:
    """Play one pink burst out of ONE output, blocking. The player half of a level check.

    Only plays. Whoever holds the microphone does the listening and the arithmetic -- which on this
    appliance is usually the laptop, exactly as `play_sweep` works -- so this must not assume the
    mic is here. It reuses the sweep's `_focus` mute isolation, so nothing is opened and the
    production chain is untouched.

    Quiet and short by default, on purpose: the channels are on different amplifiers, which is the
    whole reason for measuring them, so the first sound out of an unknown system must not be the
    loud case. The caller raises the level a step at a time if a reading is too close to the floor.
    """
    import numpy as np
    from . import hardware, pinknoise as pn
    cfg = hardware.load()
    outs = sorted(int(s.out) for s in cfg.strips if s.acoustic)
    ch = int(params.get("output", -1))
    if ch not in outs:
        return {"error": f"output {ch + 1} is not an acoustic output of this routing"}
    fs = int(params.get("fs", 48000))
    st = cfg.strip(ch)
    band = tuple(params.get("band") or pn.band_for(getattr(st, "role", "main")))
    dbfs = min(float(params.get("dbfs", pn.START_DBFS)), pn.MAX_DBFS)
    seconds = float(params.get("seconds", 1.5))
    x = pn.pink(fs, seconds, band=band, dbfs=dbfs)
    # Lead-in silence so the listener can measure the room's own floor from the same recording,
    # and so the mute swap has somewhere quiet to happen.
    lead = np.zeros(int(pn.LEAD_S * fs), dtype="float32")
    mono = np.concatenate([lead, x, lead])
    r = _hotswap_play(np.column_stack([mono, mono]).astype("float32"), fs, [[ch]], [0],
                      guard=0.3, corrected=bool(params.get("include_correction")))
    if r.get("error"):
        return r
    return {"ok": True, "fs": fs, "output": ch, "dbfs": dbfs, "band": list(band),
            "seconds": float(len(mono)) / fs, "lead_s": pn.LEAD_S}


def play_noise_multi(params: dict) -> dict:
    """One pink burst per output, ALL of them in a single buffer. Blocking.

    Identical in signal to `play_noise` -- the same deterministic pink noise, each output's own
    band from its role, the same level -- and different only in that the bursts share one playback
    start instead of one HTTP call and one `aplay` each.

    That is worth an endpoint because of what the silence costs. Measured on this appliance: a
    single burst is 0.5 s of lead, the burst, then 0.5 s of tail, and the round trip around it is
    0.06 s -- 2%. So the level check was not slow because of the network or the process spawn; it
    was slow because 40% of every burst is deliberately quiet, and it paid that fourteen times
    (seven outputs, two stages). Sharing one lead and one tail across the whole pass turns 17.5 s
    into about 12 s per stage.

    The gaps stay. They are not overhead: the room has to decay before the next output is read, and
    the mute swap that isolates each output happens in the middle of one (see `_hotswap_play`).

    Returns `slots` -- {channel: [start, end]} in samples from the top of the buffer. One buffer
    with one start, so those offsets are exact relative to each other however the playback and
    capture clocks differ; the recorder only has to find where the train begins. That is the same
    argument `staggered_excitation` and `measure_split` rest on.
    """
    import numpy as np
    from . import hardware, pinknoise as pn
    cfg = hardware.load()
    acoustic = [int(s.out) for s in cfg.strips if s.acoustic]
    want = params.get("outputs")
    outs = [int(c) for c in want] if want else sorted(acoustic)
    bad = [c for c in outs if c not in acoustic]
    if bad:
        return {"error": f"output(s) {bad} are not acoustic outputs of this routing"}
    if not outs:
        return {"error": "no acoustic outputs to check"}
    fs = int(params.get("fs", 48000))
    seconds = float(params.get("seconds", 1.5))
    gap = float(params.get("gap", pn.LEAD_S))
    lead = float(params.get("lead", pn.LEAD_S))
    dbfs = min(float(params.get("dbfs", pn.START_DBFS)), pn.MAX_DBFS)
    burst_n, gap_n, lead_n = int(seconds * fs), int(gap * fs), int(lead * fs)
    total = lead_n + len(outs) * (burst_n + gap_n) + lead_n
    mono = np.zeros(total, dtype="float32")
    slots, bands = {}, {}
    pos = lead_n
    for ch in outs:
        st = cfg.strip(ch)
        band = tuple(pn.band_for(getattr(st, "role", "main")))
        # The SAME deterministic noise `play_noise` makes, so a level read here and a level read
        # there are comparable -- two stages of one check must not differ by their excitation.
        mono[pos:pos + burst_n] = pn.pink(fs, seconds, band=band, dbfs=dbfs)[:burst_n]
        slots[ch] = [pos, pos + burst_n]
        bands[ch] = list(band)
        pos += burst_n + gap_n
    buf = np.stack([mono, mono], axis=1).astype("float32")
    r = _hotswap_play(buf, fs, outs, [slots[c][0] for c in outs], guard=min(0.3, gap / 2.0))
    if r.get("error"):
        return r
    return {"ok": True, "fs": fs, "dbfs": dbfs, "outputs": outs,
            "slots": {str(c): v for c, v in slots.items()},
            "bands": {str(c): v for c, v in bands.items()},
            "seconds": total / float(fs), "burst_s": seconds, "gap_s": gap, "lead_s": lead,
            "frames": int(total)}


def _hotswap_play(buf, fs: int, outs, switch_at, guard: float = 0.3,
                  corrected: bool = False) -> dict:
    """Play one buffer into the production source, handing each output (or GROUP) the signal in turn.

    `switch_at[i]` is the sample offset at which `outs[i]` should become live -- an output, or a list
    of them to excite together. The swap is done `guard` seconds earlier, inside the silence before
    its segment, and the schedule is anchored on the audio ARRIVING (see _await_program) rather than
    on when this function was called.
    """
    import threading
    import time as _t
    err = _focus(outs[0], corrected)
    if err:
        PLAY.measure_restore()
        return {"error": err}
    stop = threading.Event()
    lead = switch_at[0] / fs if switch_at else 0.0

    def switcher():
        # Anchor: where buffer sample 0 sits on this clock. Measured from the first burst arriving,
        # since the lead before it is silence. If nothing is ever heard -- an engine not reporting
        # levels -- fall back to the wall clock, which is what this did before and is no worse.
        heard = _await_program(stop, timeout=lead + 3.0)
        t0 = (heard - lead) if heard else _t.monotonic()
        for i, out in enumerate(outs[1:], start=1):
            due = t0 + switch_at[i] / fs - guard
            while not stop.is_set() and _t.monotonic() < due:
                _t.sleep(0.02)
            if stop.is_set():
                return
            _focus(out, corrected)

    # The bus has a writer now. Before the source arbiter, nothing fed it unless a hardware input
    # was selected, so a measurement could simply write it; now the feeder is on it whenever
    # anything is playing OR the selected input exists, and an excitation gets EBUSY -- reported as
    # "the program source is busy -- stop AirPlay and try again" with no AirPlay anywhere.
    # measure_prepare already pauses the feeder for a full measurement; a probe or a sweep played
    # on its own has to do it too, and put it back afterwards.
    from . import feeder as _feeder
    paused = _feeder.pause()
    th = threading.Thread(target=switcher, daemon=True)
    try:
        th.start()
        e = _play_buffer_alsa(buf, fs, _PROD_SOURCE)
        if e:
            return {"error": (f"the program source is busy -- stop AirPlay and try again ({e})"
                              if "busy" in e.lower() else e)}
        return {"ok": True}
    finally:
        stop.set()
        th.join(timeout=2.0)
        PLAY.measure_restore()
        if paused:
            _feeder.resume()


def play_probe_hotswap(params: dict) -> dict:
    """The level check, by hot-swap: one band-limited burst per output, isolated by mute."""
    import numpy as np
    from . import hardware, passbands
    from .sweep import level_probe
    cfg = hardware.load()
    outs = sorted(int(s.out) for s in cfg.strips)
    if not outs:
        return {"error": "no outputs are configured"}
    fs = int(params.get("fs", 48000))
    rms = params.get("excitation_dbfs")
    bands = {int(s.out): passbands.strip_passband(s, fs) for s in cfg.strips}
    probe = level_probe(bands, fs=fs,
                        **({"rms_dbfs": float(rms)} if rms is not None else {}))
    # The source is the 2-channel program loopback, so each burst rides both channels and reaches
    # whichever output is unmuted through that output's own sends.
    mono = np.asarray(probe.buffer, dtype="float32").sum(axis=1)
    buf = np.stack([mono, mono], axis=1)
    # Swap in the MIDDLE of the gap: the anchor is only as good as the level report that found it
    # (a poll interval plus the engine's own reporting lag, tens of ms), so the swap wants slack on
    # both sides rather than to sit right against the next burst.
    from .sweep import PROBE_GAP_S
    r = _hotswap_play(buf, fs, outs, [probe.slots[o][0] for o in outs], guard=PROBE_GAP_S / 2.0)
    if r.get("error"):
        return r
    return {"ok": True, "fs": fs, "frames": int(len(buf)), "hotswap": True,
            "slots": {str(c): list(v) for c, v in probe.slots.items()},
            "seconds": len(buf) / fs}


def play_sweep_hotswap(params: dict) -> dict:
    """Excite each output in turn WITHOUT touching any device. Blocking, like play_sweep."""
    import numpy as np
    from . import hardware
    from .sweep import make_sweep, staggered_excitation
    cfg = hardware.load()
    outs = sorted(int(s.out) for s in cfg.strips)
    if not outs:
        return {"error": "no outputs are configured"}
    # The caller's grouping, when it sent one. Alignment wants one output at a time; a correction
    # measurement may want a stereo pair measured together, and the analysis on the other side slices
    # the recording by ITS groups -- so playing a different grouping silently misreads every segment.
    groups = [[int(c) for c in g if int(c) in outs]
              for g in (params.get("groups") or [])]
    groups = [g for g in groups if g] or [[o] for o in outs]
    fs = int(params.get("fs", 48000))
    rms = params.get("excitation_dbfs")
    amp = min(0.9, 10.0 ** ((float(rms) + 3.0) / 20.0)) if rms is not None else 0.5
    from .sweep import usable_f2
    sweep = make_sweep(duration=float(params.get("duration", 4.0)), fs=fs, amplitude=amp,
                       f2=usable_f2(fs, int(params.get("path_fs") or 0)))
    sched = staggered_excitation(sweep, 2, [[0, 1]] * len(groups),
                                 gap=float(params.get("gap", 1.5)),
                                 lead=MEAS_SETTLE_S, tail=1.5)
    buf = np.asarray(sched.buffer, dtype="float32")
    r = _hotswap_play(buf, fs, groups, sched.starts,
                      guard=min(0.5, float(params.get("gap", 1.5)) / 2.0),
                      corrected=bool(params.get("include_correction")))
    if r.get("error"):
        return r
    return {"ok": True, "fs": fs, "frames": int(len(buf)), "seconds": len(buf) / fs,
            "hotswap": True, "groups": groups}


def _write_rate(device: str, fs: int) -> int:
    """The rate a buffer generated at `fs` should be written to `device` at.

    Separate from the check that follows it in _play_buffer_alsa, and deliberately: when the decision
    and the verification came from one lookup, a test that defeated the decision defeated the
    verification too -- so the guard reported success on precisely the case it was written for.
    """
    from . import devices as _dev
    want = _dev.running(device).rate
    return int(want) if want else int(fs)


def _play_buffer_alsa(buf, fs: int, device: str) -> str:
    """Write a float (frames, channels) buffer to an ALSA device, AT THE DEVICE'S OWN RATE. '' or why not.

    Resampled here rather than handed over at whatever rate it was generated at, because a raw `hw:`
    write does not resample and does not complain either: a 48 kHz measurement buffer written to the
    program cable, which snd-aloop had pinned at AirPlay's 44.1 kHz, was simply clocked out 8.8% slow.
    Measured: one second of 48 kHz audio took 1.13 s to play, with aplay returning success.

    Nothing downstream can survive that. Every segment of a staggered sweep lands progressively later
    than the analysis expects -- 0.18 s for the first, 1.15 s for the third, against an extractor that
    searches +/-85 ms -- so each channel's impulse response is taken from the wrong place by a
    different amount. It reads as "FL and FR have a huge discrepancy" and, because the deconvolution
    is against a reference the recording no longer matches, as a subwoofer whose response looks
    full-range.

    The rate comes from the device, so the sound radiated is the sweep the desktop will deconvolve
    with, whatever the cable happens to be carrying. The format is left to the plug layer -- the same
    one shairport writes this cable through -- since a cable pinned to S24_3LE by a hardware source
    would otherwise refuse a 32-bit write for the same silent-mismatch reasons.
    """
    import subprocess
    import tempfile
    import time as _t
    import wave
    import numpy as np
    from . import devices as _dev
    a = np.asarray(buf, dtype="float32")
    if a.ndim == 1:
        a = a[:, None]
    out_fs = _write_rate(device, fs)
    if out_fs != int(fs):
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(out_fs, int(fs))
        a = np.asarray(resample_poly(a, out_fs // g, int(fs) // g, axis=0), dtype="float32")
    pcm = (np.clip(a, -1.0, 1.0) * 2147483647.0).astype("<i4")
    # Through the plug layer for FORMAT only; the rate already matches by construction above.
    dev = device if device.startswith(("plug", "default")) else "plug" + device
    path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fh:
            path = fh.name
        with wave.open(path, "wb") as w:
            w.setnchannels(a.shape[1])
            w.setsampwidth(4)
            w.setframerate(out_fs)
            w.writeframes(pcm.tobytes())
        # A wrong rate is SILENT -- aplay returns success and simply clocks the samples out at
        # whatever the device is pinned to -- so it is checked against the device rather than
        # inferred. Timing was the first attempt and it does not work: aplay's own ~0.4 s startup
        # swamps an 8.8% error on any buffer short enough to be convenient, so the check passed on
        # exactly the case it was written for. /proc says what the device negotiated, which is the
        # fact itself; it is read a moment after the stream is up and again nothing is assumed.
        proc = subprocess.Popen(["aplay", "-q", "-D", dev, path],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = _t.monotonic() + min(1.5, max(0.3, len(a) / out_fs / 4.0))
        actual = None
        while _t.monotonic() < deadline and proc.poll() is None:
            actual = _dev.running(device).rate
            if actual:
                break
            _t.sleep(0.05)
        if actual and int(actual) != out_fs:
            proc.kill()
            proc.wait(timeout=5)
            return (f"the excitation would have played at {int(actual)} Hz while it was written for "
                    f"{out_fs} Hz. Every measurement taken through it would be time-scaled by "
                    f"{out_fs / int(actual):.3f}x and unusable, so it was stopped instead.")
        try:
            _out, errtxt = proc.communicate(timeout=len(a) / out_fs + 120.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            return f"aplay -D {dev} did not finish"
        if proc.returncode != 0:
            return f"aplay -D {dev}: {(errtxt or '').strip()[:300]}"
        return ""
    except Exception as e:
        return str(e)
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def measure_prepare(_params: dict | None = None) -> dict:
    """Give the excitation the bus, and report the rate it will be clocked out at.

    The excitation is written to the bus, which the tee always reads -- so this is now just a matter
    of making sure nothing else is writing it. When the program comes from a hardware input a feeder
    is copying it there, and one snd-aloop cable admits one writer, so the feeder is paused for the
    duration and resumed by measure_release. Nothing else moves: the tee does not restart, the
    fan-outs keep their parameters, and the engines are not touched. Measurement is still a config
    hot-swap on the standing chain.

    It used to REFUSE here instead, because the tee followed the routing's capture device and a
    hardware source left the excitation writing a cable nobody read. Fixing that meant inverting the
    dependency (see feeder.py), not switching the tee mid-measurement -- which was tried three times
    and silenced every output each time.
    """
    from . import devices as _dev, direct as _direct, feeder, hardware, plat
    from .remote_play import _group_reconcile, _output, _restore_volume, passthrough_params
    note = feeder.pause() if plat.IS_LINUX else ""
    if note:
        print(f"  {note}", flush=True)
    # Measurement sweeps are injected onto the bus (STATE.capture = hw:Loopback,1,1) and hot-swapped
    # through the running engine. Two situations leave the engine unable to hear the bus:
    #   1. The engine is stopped (e.g. a brand-new speaker like Center was just added, so the old
    #      profile is refused by _correction_gaps -- which is the whole reason to measure now!).
    #   2. The engine is in analog_direct / toslink_direct, capturing the ADC/optical directly.
    # In either case, start passthrough on the measurement bus with the current routing's strips so
    # every speaker (including newly added ones) can be swept with its crossovers intact.
    need_bus = (
        plat.IS_LINUX
        and bool(STATE.capture)
        and (
            not PLAY.primary.running()
            or (STATE.direct_capture and STATE.direct_capture != STATE.capture)
        )
    )
    if need_bus:
        want_corr = bool((_params or {}).get("include_correction"))
        prev_corr, prev_makeup = PLAY.corrections() if want_corr else ({}, 0.0)
        prev_lf = PLAY.lf_modes() if want_corr else None
        prev_caps = PLAY.cap_sections() if want_corr else {}
        cfg = hardware.load()
        _out = _output(getattr(cfg, "playback_device", "") or "")
        _fs, _oc, _ic = passthrough_params(_out)
        strips = cfg.strips if getattr(cfg, "enabled", False) else None
        if want_corr and prev_corr:
            print(f"  measure_prepare: preserving {len(prev_corr)} corrected FIRs on bus", flush=True)
            PLAY.primary.start("corrected", _fs, _oc, prev_corr, STATE.capture, _out,
                               makeup_db=prev_makeup, lf_modes=prev_lf,
                               in_channels=_ic, strips=strips, cap_sections=prev_caps)
        else:
            if want_corr:
                print("  measure_prepare: WARNING include_correction=True but PLAY.corrections() was empty!", flush=True)
            PLAY.primary.start("passthrough", _fs, _oc, {}, STATE.capture, _out,
                               in_channels=_ic, strips=strips)
        _restore_volume()
        _group_reconcile(bool(PLAY.primary.running()), STATE.volume_db)
        if not PLAY.primary.running():
            return {"ok": False,
                    "error": f"could not start engine on measurement bus: {PLAY.error() or 'failed'}"}
        STATE.direct_capture = STATE.capture
    rate = int(_dev.running(_PROD_SOURCE).rate or _dev.running(_FANOUTS[0]).rate or 0)
    return {"ok": True, "source": _PROD_SOURCE, "hotswap": True, "fs": rate}


def measure_release(_params: dict | None = None) -> dict:
    """Put the engines back on their own configs, and the program back on the bus."""
    from . import direct as _direct, feeder, plat
    PLAY.measure_restore()
    if plat.IS_LINUX:
        note = feeder.resume()
        if note:
            print(f"  {note}", flush=True)
        if STATE.want_playback and STATE.capture and _direct.engine_capture(STATE.capture) != STATE.direct_capture:
            _resume_playback()
    return {"ok": True}


def play_probe(params: dict) -> dict:
    """Play the per-output level bursts through the engines (step 1 of alignment).

    Band-limited per channel, from each strip's own passband, so a subwoofer is probed with bass
    rather than with energy it cannot reproduce. Blocking, like play_sweep.
    """
    return play_probe_hotswap(params)


def play_sweep(params: dict) -> dict:
    """Play the staggered measurement excitation and capture NOTHING.

    The other half of a split measurement: the speakers are here, the microphone is on the
    machine driving us. Both sides build the excitation from the same parameters, so the
    schedule is identical without sending the buffer over the network -- make_sweep and
    staggered_excitation are deterministic given (duration, fs, n_channels, groups).

    Blocking, and that is deliberate: the caller has a capture stream open the whole time and
    needs to know when the sound stopped, not when a job was accepted.
    """
    from .measure import find_device
    from .sweep import make_sweep, staggered_excitation
    import numpy as np
    import sounddevice as sd
    # THROUGH the engines when asked: excite each output in turn by hot-swapping the standing
    # chain's config, so every crossover, trim and delay is in the measured path, all cards share
    # one source, and no cable is ever built. Decided FIRST because that path builds its own
    # 2-channel bus buffer and needs none of what follows -- and because what follows sized its
    # buffer from an `n_channels` that defaults to 2, so a 2.1's third output crashed here before
    # ever reaching the branch that would have handled it correctly.
    if params.get("through_engines"):
        return play_sweep_hotswap(params)

    # The sweep runs at the level the level-check settled on, so the whole measurement is
    # consistent. A sine sweep's RMS is ~3 dB below its peak, so convert back to a peak amplitude.
    _rms = params.get("excitation_dbfs")
    _amp = min(0.9, 10.0 ** ((float(_rms) + 3.0) / 20.0)) if _rms is not None else 0.5
    _fs = int(params.get("fs", 48000))
    from .sweep import usable_f2
    sweep = make_sweep(duration=float(params.get("duration", 4.0)), fs=_fs, amplitude=_amp,
                       f2=usable_f2(_fs, int(params.get("path_fs") or 0)))
    groups = params.get("groups") or [[0], [1]]
    # Never narrower than the groups need. The default is a guess about a stereo system and the
    # groups are a fact about what is being measured, so the groups win.
    n_ch = max(int(params.get("n_channels", 2)),
               max((max(g) for g in groups if g), default=-1) + 1)
    sched = staggered_excitation(sweep, n_ch, groups,
                                 gap=float(params.get("gap", 1.5)),
                                 tail=float(params.get("tail", 1.5)))
    dev = _output(_requested_output(params.get("out_device")))
    buf = np.asarray(sched.buffer, dtype="float32")

    # Step aside from the appliance's continuous playback for the sweep: the engine holds the
    # output device, and the sweep needs it. Remember it was playing so it resumes right
    # after -- "always playing unless doing something else" is exactly this.
    _was_playing = bool(PLAY.primary.running())
    if _was_playing:
        PLAY.stop()                    # every card: the sweep needs them all released

    # On Linux, play through aplay rather than PortAudio. PortAudio enumerates only hw:
    # devices plus default/pulse, so it cannot address an ALSA *plugin* -- which is exactly
    # what a merged multi-card device is (`antinode4`), and what the appliance most wants to
    # sweep. aplay talks ALSA directly and accepts any name in asound.conf. This endpoint only
    # plays, so none of PortAudio's callback machinery is needed to give it up.
    try:
        if plat.IS_LINUX:
            import subprocess
            import tempfile
            import wave
            pcm = (np.clip(buf, -1.0, 1.0) * 32767).astype("<i2")
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fh:
                path = fh.name
            try:
                with wave.open(path, "wb") as w:
                    w.setnchannels(int(n_ch))
                    w.setsampwidth(2)
                    w.setframerate(int(sweep.fs))
                    w.writeframes(pcm.tobytes())
                r = subprocess.run(["aplay", "-q", "-D", str(dev), path],
                                   capture_output=True, text=True,
                                   timeout=len(buf) / sweep.fs + 120.0)
                if r.returncode != 0:
                    return {"error": f"aplay -D {dev} failed: "
                                     f"{(r.stderr or r.stdout).strip()[:300]}"}
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        else:
            try:
                idx = find_device(dev, "output") if isinstance(dev, str) and dev else dev
            except Exception:
                idx = dev
            sd.play(buf, samplerate=sweep.fs, device=idx, blocking=True)
        return {"ok": True, "fs": sweep.fs, "frames": int(len(buf)),
                "seconds": len(buf) / sweep.fs}
    finally:
        # Back to the appliance's continuous playback, whatever happened above.
        if _was_playing:
            _resume_playback()


def measure_start(params: dict) -> dict:
    """Begin a measurement and return its id, rather than holding the connection open.

    A five-position sweep runs for minutes. As a blocking POST that is minutes with no
    progress, no cancel, and total loss if the wifi hiccups -- which on a laptop that sleeps
    its radio is not hypothetical.
    """
    from .runtime import MeasureParams
    p = MeasureParams(
        out_device=params["out_device"], in_device=params["in_device"],
        n_channels=int(params.get("n_channels", 2)),
        groups=params.get("groups") or [[0], [1]],
        fs=int(params.get("fs", 48000)), duration=float(params.get("duration", 4.0)),
        ir_seconds=float(params.get("ir_seconds", 1.0)),
        arrivals=bool(params.get("arrivals", False)))
    jid = _local().start_measure(p)
    _JOBS[jid] = True
    return {"id": jid}


def measure_job(job_id: str) -> dict:
    return _local().job(job_id).as_dict()


def measure_cancel(job_id: str) -> dict:
    err = _local().cancel(job_id)
    return {"error": err} if err else {"ok": True}


def _agent_measure(params: dict) -> dict:
    """Run one measurement locally (on the agent host) and return the IRs so a
    remote GUI can drive a headless Pi's audio devices."""
    import base64
    from .measure import measure
    from .sweep import make_sweep
    sweep = make_sweep(duration=params.get("duration", 4.0), fs=params.get("fs", 48000))
    want_arr = params.get("arrivals", False)
    if want_arr:
        irs, arr, lat = measure(sweep, params["out_device"], params["in_device"],
                                params["n_channels"], params["groups"],
                                ir_seconds=params.get("ir_seconds", 1.0), return_arrivals=True)
    else:
        irs, arr, lat = (measure(sweep, params["out_device"], params["in_device"],
                                 params["n_channels"], params["groups"],
                                 ir_seconds=params.get("ir_seconds", 1.0)), {}, None)
    return {"fs": sweep.fs,
            "irs": {str(gi): base64.b64encode(ir.astype("<f4").tobytes()).decode()
                    for gi, ir in irs.items()},
            "arrivals": {str(k): int(v) for k, v in arr.items()},
            "latency_s": lat}


def agent_measure(host: str, params: dict):
    import urllib.request
    import base64
    import numpy as np
    req = urllib.request.Request(f"http://{host}/agent/measure",
                                 data=json.dumps(params).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    irs = {int(gi): np.frombuffer(base64.b64decode(b), dtype="<f4").astype(np.float64)
           for gi, b in d["irs"].items()}
    arr = {int(k): v for k, v in d["arrivals"].items()}
    return irs, arr, d["fs"], d.get("latency_s")

