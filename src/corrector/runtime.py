"""The boundary between the user interface and whatever is actually making sound.

Antinode runs in two shapes. Everything on one machine, or a desktop that measures and
designs against a headless Pi that plays. Those were not two paths through one design — they
were two designs. The GUI held fourteen `if U.remote_host:` forks, thirty-four direct calls
into a `Camilla` instance it owned, and forty-two into `store`; `remote.py` held a *second*
`Camilla` and a second view of the profile library. Every feature added had to be written
twice, and the remote half — being the one nobody runs day to day — was the half that rotted.

So: one `Runtime` interface, two implementations, and a UI that cannot tell them apart.

* `LocalRuntime` calls this process's own engine, devices and store. It is **in-process, not
  HTTP to localhost** — the live meters want low latency, a laptop-only user should not need
  a network stack to hear music, and a loopback server is one more thing to fail.
* `RemoteRuntime` speaks to `remote.py` on another machine.

Two rules keep the pair honest, both learned from the code this replaces:

**Errors are returned, not raised.** Every remote call can fail in ways a local one cannot —
the Pi rebooted, the wifi dropped, the engine died. Making failure a value rather than an
exception means the local implementation cannot quietly get away with a contract the remote
one is unable to keep. `Transport.error` and the `ok`/`error` fields exist for this.

**One conformance suite runs against both** (`tests/test_runtime.py`). A narrow interface is
cheap to test twice, and testing it twice is the only thing that stops the two from drifting.

⚠️ Known limitation, stated rather than hidden: `measure()` blocks. On a Pi sweeping five
positions that is minutes with no progress and no cancel, and a dropped connection loses the
lot. The fix is a job API (`start_measure` -> poll -> fetch) and it is the next thing to
build here; it is not in this version because it changes the GUI's measurement flow too, and
that is a separate change from establishing the boundary.
"""

from __future__ import annotations

import json

#: `runtime.py` is now the FACADE. The vocabulary lives in `runtime_types`, the two implementations
#: in `runtime_local` and `runtime_remote`, and everything below is the measurement flow that uses
#: them. Re-exported here because every caller in the repository says `from .runtime import X`, and
#: a split that made seventy call sites move would be a rename dressed up as a refactor.
from .runtime_types import (  # noqa: F401
    PROTOCOL, WIRE_BANDS, Device, JobState, MeasureParams, MeasureResult, Playback, ProfileRef,
    Runtime, RuntimeInfo, Tap, Transport, _hash_bytes, _log10, _safe_size, log_grid)
from .runtime_local import LocalRuntime  # noqa: F401
from .runtime_remote import RemoteRuntime, RemoteTap  # noqa: F401


#: How far below the loudest channel's IR ENERGY a channel has to be before it counts as having
#: nothing on it. Wide, deliberately: this is a backstop behind the level check, which measures each
#: output inside its own passband and so is the test that should catch a silent channel. A backstop
#: that fires on healthy hardware is worse than one that occasionally does not fire.
DEAD_IR_DB = -60.0



#: What `sync_profiles` will do with each comparison state. Additive by construction: nothing here
#: deletes, and nothing overwrites a profile the appliance has that the desktop does not.
SYNC_SENDS = ("a", "differ")



def _group_name(params, gi: int) -> str:
    """How to refer to a measured group in an error -- by the OUTPUT it drives, 1-based.

    "channel(s) 2" was a group index, which is neither the output number the rest of the UI uses nor
    a speaker anyone can identify. Asked as "no signal from channel 2. Is this the sub?".
    """
    try:
        g = (params.groups or [])[gi]
    except (IndexError, TypeError):
        g = None
    if not g:
        return f"group {gi}"
    return "output " + "+".join(str(int(c) + 1) for c in g)


class _NoBatch(Exception):
    """This player cannot play a staggered level-check pass, so use one burst per output.

    Not an error to report: an appliance running code older than `/agent/play_noise_multi` is a
    perfectly good appliance, and a level check that refuses to run against one is a worse outcome
    than a level check that takes a few seconds longer.
    """


def find_burst_train(x, fs: int, starts, burst_n: int, hop_s: float = 0.01) -> int:
    """Where the burst train begins in `x`, in samples. The one unknown a split level check has.

    The bursts share a single playback start, so their offsets RELATIVE to each other are exact --
    that is the whole reason for putting them in one buffer. Only the global start instant is
    unknown, because the recorder here and the player there began independently: capture starts
    first and runs long, and somewhere inside it the train arrives.

    Found by matching the ENVELOPE against the pattern the schedule predicts -- loud where a burst
    is, quiet where a gap is -- rather than by looking for the first thing above a threshold. The
    difference matters for exactly the case this check exists to catch: an output whose amplifier
    is off radiates nothing, and a first-loud-thing search would then lock onto the second burst
    and read every channel one slot late, silently. Matching the whole pattern only needs SOME of
    the bursts to be audible, and every one that is audible votes.
    """
    import numpy as np
    import numpy as np
    starts = [int(v) for v in (starts or [])]
    hop = max(1, int(hop_s * fs))
    n = len(x) // hop
    if n < 4 or not starts:
        return 0
    frames = np.asarray(x[:n * hop], dtype=float).reshape(n, hop)
    # A LOG envelope. In linear terms the loudest speaker dominates the correlation and a channel
    # 20 dB quieter contributes almost nothing -- and a system whose outputs differ by 20 dB is
    # exactly what this check is run to find. In dB every audible burst carries similar weight.
    env = 10.0 * np.log10(np.maximum((frames ** 2).mean(axis=1), 1e-20))
    env = env - env.mean()
    span = max(starts) + burst_n
    tmpl = np.zeros(span // hop + 1)
    for st in starts:
        tmpl[st // hop:(st + burst_n) // hop] = 1.0
    tmpl = tmpl - tmpl.mean()
    if len(tmpl) >= len(env) or not np.any(tmpl):
        return 0
    return int(np.argmax(np.correlate(env, tmpl, mode="valid")) * hop)


def level_match(player: Runtime, cfg, in_device, fs: int = 48000, seconds: float = 1.5,
                apply=None, monitor: dict | None = None) -> dict:
    """The two-stage level check, with the SPEAKERS on `player` and the MICROPHONE here.

    Same split as `measure_split` and for the same reason: the mic is a USB device on the laptop
    you are sitting with. `player` plays one quiet pink burst per output while this machine
    records, so the arithmetic happens where the microphone is.

    `apply(trims_db)` puts the trims somewhere they take effect and returns "" or why not -- the
    caller's job, because what a trim MEANS depends on where it is stored. Called between the two
    stages; stage two then re-reads and reports anything that did not land.

    Returns pinknoise's state dict plus `applied` and `error`. `verified` False with a non-empty
    `gaps` is the case worth stopping on: a sweep run after a trim that silently failed measures a
    system nobody has.
    """
    import numpy as np
    import sounddevice as sd
    from . import pinknoise as pn
    from .measure import find_device

    outs = sorted(int(st.out) for st in cfg.strips if st.acoustic and not st.mute)
    if not outs:
        return {"error": "no acoustic outputs to check"}
    roles = {int(st.out): getattr(st, "role", "main") for st in cfg.strips}
    dev = find_device(in_device, "input") if isinstance(in_device, str) else in_device
    heard: dict = {}

    done: dict = {}          # (ch, dbfs) already read, so a batched pass is used once
    batch_off: list = []     # set once a player has shown it cannot play a staggered pass

    def _sweep_all(dbfs):
        """One pass: every output's burst in ONE buffer, recorded once and sliced.

        Fourteen separate plays (seven outputs, two stages) each carried 0.5 s of lead and 0.5 s
        of tail around a 1.5 s burst -- 40% silence -- while the round trip around each was 0.06 s.
        The silence was the cost, not the network, so the pass shares one lead and one tail.
        """
        gap = pn.LEAD_S
        span = pn.LEAD_S + len(outs) * (float(seconds) + gap) + pn.LEAD_S
        # Long enough to contain the train wherever it lands: the player has its own lead, aplay
        # takes about 0.4 s to open the cable, and the HTTP call is in front of both.
        rec = sd.rec(int((span + 3.0) * fs), samplerate=fs, channels=1, device=dev,
                     dtype="float32")
        r = player.play_noise_multi({"outputs": [int(c) for c in outs], "fs": int(fs),
                                     "dbfs": float(dbfs), "seconds": float(seconds),
                                     "gap": gap}) or {}
        sd.wait()
        if r.get("error"):
            raise RuntimeError(r["error"])
        if not r.get("slots"):
            raise _NoBatch(str(r.get("error") or "no slots reported"))
        x = np.asarray(rec, dtype=float).ravel()
        slots = {int(k): v for k, v in (r.get("slots") or {}).items()}
        bands = {int(k): tuple(v) for k, v in (r.get("bands") or {}).items()}
        burst_n = int(float(r.get("burst_s", seconds)) * fs)
        off = find_burst_train(x, fs, [slots[c][0] for c in outs if c in slots], burst_n)
        gap_n = int(gap * fs)
        used = float(r.get("dbfs", dbfs))
        for ch in outs:
            if ch not in slots:
                continue
            a, b = off + int(slots[ch][0]), off + int(slots[ch][1])
            band = bands.get(ch, pn.band_for(roles.get(ch, "main")))
            # The floor comes from the SECOND HALF of the gap before this burst, not from the top
            # of the recording: the room is still decaying from the previous output at the start
            # of a gap, and a floor read during that decay makes the next channel look worse than
            # it is. With one burst per recording there was only ever the lead to use.
            f0 = max(0, a - gap_n // 2)
            heard[int(ch)] = (pn.band_level_db(x[a:b], fs, band),
                              pn.band_level_db(x[f0:a], fs, band))
            done[(int(ch), round(used, 3))] = True
            if monitor is not None:
                monitor["level_out"] = int(ch)
        return used

    def play(ch, dbfs, band):
        # Capture starts FIRST and runs long, exactly as the sweep path does: the burst's own
        # lead-in silence is what the floor is read from, and starting the recorder afterwards
        # would clip the very thing the SNR check needs.
        key = (int(ch), round(float(dbfs), 3))
        if key in done:
            return float(dbfs)                 # already read by a batched pass
        if not done and not batch_off:
            # The FIRST call of a stage reads every output at once. Later calls are the ladder --
            # one output that needed more level -- and stay single, exactly as before.
            #
            # A player that cannot do it falls back to one burst per output for the whole run. An
            # appliance running older code has no `/agent/play_noise_multi`, and a level check that
            # ERRORS against one is far worse than a level check that takes 2.5 s longer.
            try:
                return _sweep_all(float(dbfs))
            except (_NoBatch, AttributeError, NotImplementedError):
                batch_off.append(True)
        spec = {"output": int(ch), "fs": int(fs), "dbfs": float(dbfs),
                "band": [float(band[0]), float(band[1])], "seconds": float(seconds)}
        total = float(seconds) + 2 * pn.LEAD_S + 1.5
        rec = sd.rec(int(total * fs), samplerate=fs, channels=1, device=dev, dtype="float32")
        r = player.play_noise(spec) or {}
        sd.wait()
        if r.get("error"):
            raise RuntimeError(r["error"])
        x = np.asarray(rec, dtype=float).ravel()
        lead = int(pn.LEAD_S * fs)
        heard[int(ch)] = (pn.band_level_db(x[lead:lead + int(seconds * fs)], fs, band),
                          pn.band_level_db(x[: lead], fs, band))
        if monitor is not None:
            monitor["level_out"] = int(ch)
        return float(r.get("dbfs", dbfs))

    def record(ch):
        return heard[int(ch)]

    try:
        state = pn.run_level_match(outs, play, record, roles=roles)
    except Exception as e:
        return {"error": str(e)}
    if not apply:
        return {**state, "applied": {}}
    err = apply(state["trims_db"])
    if err:
        return {**state, "applied": state["trims_db"], "error": err}
    try:
        done.clear()               # stage two is its own pass, not stage one's readings
        state = pn.verify_level_match(state, outs, play, record, roles=roles)
    except Exception as e:
        return {**state, "applied": state["trims_db"], "error": str(e)}
    return {**state, "applied": state["trims_db"]}


def measure_split(player: Runtime, params: MeasureParams, in_device,
                  monitor: dict | None = None, pad_s: float = 3.0) -> MeasureResult:
    """Measure with the SPEAKERS on `player` and the MICROPHONE on this machine.

    The natural arrangement once the Pi is wired to the system: the mic is a USB device on the
    laptop you are sitting with, and moving it to the Pi to measure would mean moving the Pi.

    Why this is sound despite two machines and two clocks:

    * **Inter-channel timing survives.** Every channel is played from ONE output stream on the
      player's own clock, with sample-accurate gaps, so the true relative arrival times are
      preserved. Only the *global* start instant is unknown -- and nothing downstream uses it
      (arrivals are reported relative to each group's scheduled start; absolute distance comes
      from a user-set anchor). A per-channel trigger over HTTP would have destroyed this, which
      is why the player plays the whole staggered buffer in one go.
    * **Clock drift is already handled.** `correct_clock_drift` estimates DAC-vs-ADC drift from
      the spread of the staggered arrivals and resamples onto the playback clock -- built for a
      mic and an interface with independent crystals, which is exactly this case.
    * **The trigger offset is measured, not assumed.** Capture starts first and runs long; the
      recording is then aligned by finding the first group's actual arrival and shifting so the
      schedule's nominal positions line up. After that the ordinary per-group search takes
      over, so the pipeline is the same one the single-machine path uses.
    """
    import threading
    import numpy as np
    try:
        import sounddevice as sd
        from .measure import find_device
        from .sweep import (correct_clock_drift, deconvolve, extract_scheduled, make_sweep,
                            staggered_excitation)
    except Exception as e:
        return MeasureResult(error=f"local capture unavailable: {e}")

    try:
        # Measurement mode FIRST -- before the excitation exists. Two reasons, and the second is why
        # it moved: entering it is slow and must happen before the recorder opens (or the capture
        # window closes before the sweep arrives), AND it is what reports the rate the excitation will
        # actually be clocked out at. Built the other way round, the desktop's reference swept to
        # 21.6 kHz while the cable ran at 44.1 kHz, and the top eighth of every measurement came back
        # at 19 dB SNR against 52-68 dB across the rest -- audible as noise on the sweep.
        prepared = False
        if getattr(params, "through_engines", False):
            if monitor is not None:
                monitor["stage"] = "preparing"
            perr = player.measure_prepare(params)          # sets params.path_fs
            if perr:
                return MeasureResult(error=f"could not prepare the host to measure: {perr}")
            prepared = True
        sweep = make_sweep(duration=params.duration, fs=params.fs, f2=params.usable_f2())
        sched = staggered_excitation(sweep, params.n_channels, params.groups)
        fs = sweep.fs
        n_play = len(sched.buffer)
        n_rec = n_play + int(pad_s * 2 * fs)
        rec = np.zeros(n_rec, dtype=np.float32)
        pos = {"i": 0}
        try:
            in_idx = find_device(in_device, "input") if isinstance(in_device, str) else in_device
        except Exception:
            in_idx = in_device

        def cb(indata, frames, t, status):
            i = pos["i"]
            k = min(frames, n_rec - i)
            if k > 0:
                rec[i:i + k] = indata[:k, 0]
                pos["i"] = i + k
            if monitor is not None and k:
                monitor["in_peak"] = float(np.max(np.abs(indata[:k, 0])))
                monitor["play_frac"] = min(1.0, pos["i"] / max(1, n_play))

        err = {"e": ""}

        def play():
            err["e"] = player.play_sweep(params)

        if monitor is not None:
            monitor["stage"] = "playing"
        stream = sd.InputStream(samplerate=fs, device=in_idx, channels=1,
                               dtype="float32", callback=cb)
        try:
            with stream:
                time_pad = pad_s
                th = threading.Thread(target=play, daemon=True)
                import time as _t
                _t.sleep(0.4)                   # capture rolling before the first sample
                th.start()
                th.join(timeout=n_play / fs + 120.0)
                _t.sleep(min(time_pad, 2.0))    # let the tail land
        finally:
            if prepared:
                player.measure_release()
        if err["e"]:
            return MeasureResult(error=f"the player would not sweep: {err['e']}")
        rec = rec[:pos["i"]].astype(np.float64)
        if pos["i"] < n_play // 2:
            return MeasureResult(error="capture ended before the sweep finished")

        # Did the microphone hear ANYTHING? Without this the deconvolution happily locks onto
        # the noise floor and returns four plausible-looking impulse responses with peaks
        # around 1e-5 and arrival times that are pure chance -- which is exactly what the
        # first real run of this produced, with the speakers not connected. A measurement that
        # says "silence" is worth far more than one that invents numbers.
        peak = float(np.max(np.abs(rec))) if len(rec) else 0.0
        rms = float(np.sqrt(np.mean(rec ** 2))) if len(rec) else 0.0
        if peak < 1e-3:
            return MeasureResult(error=(
                f"the microphone heard nothing (peak {20 * np.log10(max(peak, 1e-12)):.0f} "
                f"dBFS). Check that the speakers are connected to the player and turned up, "
                f"that '{in_device}' is the right input, and that its gain is not muted"))

        # Coarse alignment: where did the FIRST group actually arrive? Everything after this
        # is the single-machine pipeline unchanged.
        y = np.abs(deconvolve(rec, sweep))
        nominal0 = sched.starts[0] + sweep.ref_index
        win = min(len(y), nominal0 + int((pad_s * 2 + 1.0) * fs))
        found0 = int(np.argmax(y[:win]))
        shift = found0 - nominal0
        if shift > 0:
            rec = rec[shift:]
        elif shift < 0:
            rec = np.concatenate([np.zeros(-shift), rec])
        rec, ppm = correct_clock_drift(rec, sched, sweep)
        length = int(params.ir_seconds * fs)
        pre = int(5.0e-3 * fs)
        res = extract_scheduled(rec, sched, sweep, length=length, pre=pre,
                                return_arrivals=params.arrivals)
        if params.arrivals:
            irs, arrivals = res
            arr = {gi: arrivals[gi] - sched.starts[gi] for gi in arrivals}
            out = MeasureResult(irs=irs, arrivals=arr, fs=fs, latency_s=None)
        else:
            out = MeasureResult(irs=res, fs=fs)
        # A channel whose IR is at the noise floor while others are not means that speaker is
        # not connected or not driven -- a per-channel version of the check above, and the thing
        # that would otherwise become a correction filter for a silent channel.
        #
        # Judged on ENERGY, not on peak amplitude, because peak amplitude is a measure of
        # BANDWIDTH as much as of level. Deconvolving a full-range sweep gives a sharp impulse;
        # a subwoofer only returns the two octaves it can reproduce, so the same energy is spread
        # over a slow waveform with a far lower peak. Measured on this sweep: a healthy 80 Hz sub
        # peaks 48 dB below a full-range main, and the old test declared anything more than 40 dB
        # down "not connected" -- so it condemned every working subwoofer, while the level check
        # (which band-limits each burst to that output's own passband) passed it. Reported as
        # "the sweep portion complaining about no signal ... the sub passes the volume check".
        #
        # On RMS the same measurement gives -25 dB for a working sub and -95 dB for a channel with
        # nothing on it, so DEAD_IR_DB sits in a 35 dB-wide gap rather than on top of the signal.
        rms = {gi: float(np.sqrt(np.mean(np.square(np.asarray(ir, dtype=float)))))
               for gi, ir in out.irs.items()}
        loud = max(rms.values()) if rms else 0.0
        floor = loud * (10.0 ** (DEAD_IR_DB / 20.0))
        dead = [gi for gi, v in rms.items() if loud > 0 and v < floor]
        if dead:
            out.error = ("no signal from " + ", ".join(_group_name(params, gi)
                                                      for gi in sorted(dead))
                         + " - not connected, or not driven by the player")
        return out
    except Exception as e:
        return MeasureResult(error=str(e))


def run_measurement(r: Runtime, params: MeasureParams, on_progress=None,
                    should_cancel=None, poll: float = 0.15) -> MeasureResult:
    """Drive a measurement job to completion. The blocking convenience over the job API.

    Written once, here, rather than in each implementation: the polling loop, the cancel
    check and the progress callback are identical whether the sweep is happening in this
    process or on a Pi, and that sameness is the point of the job API.
    """
    import time
    jid = r.start_measure(params)
    if not jid:
        return MeasureResult(error="could not start the measurement")
    while True:
        st = r.job(jid)
        if on_progress:
            try:
                on_progress(st)
            except Exception:
                pass
        if should_cancel and should_cancel() and not st.finished:
            r.cancel(jid)
            should_cancel = None          # ask once; then wait for it to wind down
        if st.finished:
            if st.state == "cancelled":
                return MeasureResult(error="cancelled", cancelled=True)
            if st.state == "error":
                return MeasureResult(error=st.error or "measurement failed")
            return st.result or MeasureResult(error="the job finished with no result")
        time.sleep(poll)


def transfer(src: Runtime, dst: Runtime, name: str, play: bool = False) -> str:
    """Copy one profile between runtimes. Returns "" on success, else why not.

    Sending a profile to the Pi is not a special "push" operation — it is
    `dst.put_profile(name, src.get_profile(name))`, and expressing it that way is what makes
    the reverse direction (pulling a profile off the Pi onto the laptop) fall out for free
    rather than needing a second implementation.
    """
    blob = src.get_profile(name)
    if not blob:
        return f"'{name}' could not be read from {src.kind} storage"
    err = dst.put_profile(name, blob, play=play)
    if err:
        return err
    return ""


def compare_libraries(a: Runtime, b: Runtime) -> dict:
    """{name: state} where state is 'a', 'b', 'same' or 'differ'.

    Comparison, deliberately, rather than synchronisation. Sync is distributed state with a
    data-loss failure mode; this is a display problem, and the user decides what moves.
    """
    ap = {p.name: p for p in a.profiles()}
    bp = {p.name: p for p in b.profiles()}
    out = {}
    for name in sorted(set(ap) | set(bp)):
        if name not in bp:
            out[name] = "a"
        elif name not in ap:
            out[name] = "b"
        else:
            ha, hb = ap[name].content_hash, bp[name].content_hash
            # No hash from one side (an older host) means we cannot claim they match.
            out[name] = "same" if (ha and hb and ha == hb) else "differ"
    return out


def sync_profiles(host: str, compare: dict, send=None, dry_run: bool = False) -> dict:
    """Copy the desktop's profiles up to a playback host. {"sent": [...], "failed": {...}, ...}.

    `compare_libraries` deliberately stopped at comparison -- "sync is distributed state with a
    data-loss failure mode" -- and that caution is right, so this is not a two-way sync. It is a
    one-way, additive push:

    * a profile only the DESKTOP has is sent;
    * a profile both have with different contents is sent, because the desktop is where designs are
      made and the appliance is where they are played;
    * a profile only the APPLIANCE has is left alone and reported, never deleted. That is the
      data-loss case, and there is no version of this feature worth having it.

    The failure this exists to fix: profiles are designed on the desktop and pushed to PLAY, and a
    push that plays does not store. So an appliance that had been in use for months held one profile
    from July while the correction it was actually running had no name at all -- the remote's picker
    offered a stale stereo design as the only thing it could see. Reported as "the profile picker
    doesn't seem to work and looks to me like it's hardcoded to an old profile".

    `send` is injected so the decision logic can be tested without a network.
    """
    from . import remote as _remote
    push = send or (lambda name: _remote.push_profile(name, host, play=False))
    out = {"sent": [], "failed": {}, "only_on_host": [], "unchanged": [], "skipped": []}
    for name, state in sorted(compare.items()):
        if name.startswith("~"):
            # Internal working slots -- "~current" is the unsaved design the Correct tab keeps,
            # "~session" the working capture set. They are overwritten by the next design, so
            # copying them to an appliance would put a name on its picker that means something
            # different an hour later.
            out["skipped"].append(name)
        elif state == "b":
            out["only_on_host"].append(name)      # theirs; not ours to remove
        elif state in SYNC_SENDS:
            if dry_run:
                out["sent"].append(name)
                continue
            msg = push(name)
            if "failed" in (msg or "").lower():
                out["failed"][name] = msg
            else:
                out["sent"].append(name)
        else:
            out["unchanged"].append(name)
    return out


def make(address: str = "") -> Runtime:
    """The runtime for an address — blank means this machine.

    The single place that decides local versus remote. Everywhere else just holds a Runtime,
    which is the entire point of the exercise.
    """
    return RemoteRuntime(address) if address.strip() else LocalRuntime()


def measure_levels_split(player: Runtime, params: MeasureParams, in_device,
                         monitor: dict | None = None, pad_s: float = 1.5, cal=None) -> dict:
    """Step 1 of alignment: how loud is each output at the microphone?

    Same split as `measure_split` -- bursts play on `player`, the mic is here -- and deliberately the
    same shape, because the point is to find out whether the SWEEP will work before spending a
    minute on one. Returns {"levels": {out: dBFS}, "error": str}.

    The player builds the bursts itself from the routing's passbands (see remote.play_probe), so the
    two sides must agree on the layout. They do, the same way the sweep path does: both derive it
    deterministically from the same parameters.
    """
    import threading
    import time as _t

    import numpy as np
    try:
        import sounddevice as sd
        from . import hardware, passbands
        from .measure import find_device
        from .sweep import level_probe, probe_levels, probe_noise_floor, probe_offset
    except Exception as e:
        return {"levels": {}, "noise_dbfs": None, "error": f"local capture unavailable: {e}"}
    try:
        # The PLAYER's routing, not this machine's. The probe layout is derived from the strips --
        # one burst per output, in its own passband -- and the player derives the SAME layout from
        # its own config to build what it plays. Reading the local config here made the two
        # disagree: a laptop with a default stereo config analysed 2 slots while the appliance
        # played 3, so the subwoofer's burst was never looked at and it silently vanished from the
        # level report. Both sides must describe the same speakers.
        try:
            cfg = player.get_config()
        except Exception:
            cfg = hardware.load()
        bands = {int(s.out): passbands.strip_passband(s, params.fs) for s in cfg.strips}
        if not bands:
            return {"levels": {}, "error": "no outputs are configured on the playback host"}
        rms = params.excitation_dbfs
        # Default lead: the same one the player builds with, so both sides describe the same
        # layout. (The offset search absorbs a difference, but two sides guessing separately at a
        # shared constant is how they drift apart.)
        probe = level_probe(bands, fs=params.fs,
                            **({"rms_dbfs": float(rms)} if rms is not None else {}))
        fs = probe.fs
        n_play = len(probe.buffer)
        n_rec = n_play + int(pad_s * 2 * fs)
        rec = np.zeros(n_rec, dtype=np.float32)
        pos = {"i": 0}
        try:
            in_idx = find_device(in_device, "input") if isinstance(in_device, str) else in_device
        except Exception:
            in_idx = in_device

        def cb(indata, frames, t, status):
            i = pos["i"]
            k = min(frames, n_rec - i)
            if k > 0:
                rec[i:i + k] = indata[:k, 0]
                pos["i"] = i + k
            if monitor is not None and k:
                monitor["in_peak"] = float(np.max(np.abs(indata[:k, 0])))
                monitor["play_frac"] = min(1.0, pos["i"] / max(1, n_play))

        err = {"e": ""}

        def play():
            err["e"] = player.play_probe(params)

        # Enter measurement mode BEFORE the recorder opens. Entering is slow -- every engine is
        # restarted on a measurement config and polled until it reports Running -- and doing it
        # inside the play call meant the recording buffer was full of silence before a single sample
        # came out. That is what finished the progress bar before any sound and then reported
        # "nothing reached the microphone" on a perfectly healthy system.
        prepared = False
        if getattr(params, "through_engines", False):
            if monitor is not None:
                monitor["stage"] = "preparing"   # several seconds; the bar would look stalled
            perr = player.measure_prepare(params)
            if perr:
                return {"levels": {}, "error": f"could not prepare the host to measure: {perr}"}
            prepared = True
        if monitor is not None:
            monitor["stage"] = "playing"
        try:
            with sd.InputStream(samplerate=fs, device=in_idx, channels=1,
                               dtype="float32", callback=cb):
                th = threading.Thread(target=play, daemon=True)
                _t.sleep(0.4)
                th.start()
                th.join(timeout=n_play / fs + 120.0)
                _t.sleep(1.0)
        finally:
            if prepared:
                player.measure_release()
        if err["e"]:
            return {"levels": {}, "error": err["e"]}
        got = rec[:pos["i"]].astype(np.float64)
        if pos["i"] < n_play // 2:
            return {"levels": {}, "error": "capture ended before the level check finished"}
        # One offset search, shared. It used to run twice -- once here, once inside the noise floor
        # -- and each was a direct O(n*m) np.correlate over the full-rate envelope: about 4.5
        # seconds each on this machine, so ~9 s of analysis per auto-range round, which is where the
        # ~15 s of silence between test bursts came from.
        off = probe_offset(got, probe)
        levels = probe_levels(got, probe, offset=off)
        noise = probe_noise_floor(got, probe, offset=off)
        # Take the MICROPHONE out of the comparison. Each output is probed inside its own passband,
        # so the readings sit on different parts of the mic's response -- and a calibrated mic
        # deviates most at the extremes, which is exactly where a subwoofer's band is. Without this
        # correction "these outputs differ by N dB" is partly describing the microphone.
        if cal is not None:
            from .calibration import band_mean_db
            levels = {c: (v - band_mean_db(cal, *bands[c])) if (v > -900.0 and c in bands) else v
                      for c, v in levels.items()}
        return {"levels": levels, "noise_dbfs": noise, "error": ""}
    except Exception as e:
        return {"levels": {}, "error": str(e)}

