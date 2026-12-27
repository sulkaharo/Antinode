"""Everything the desktop does off the frame thread: measure, design, save, play, discover.

The last and largest module out of `gui_imgui.py`, and the third name its `__getattr__` has listed
since the feature tabs were extracted. 46 definitions, and the reason they are one module rather
than five is worth stating, because `docs/agent-todo.md` D6 recorded the opposite for months.

**The cycle is not a problem here.** `_apply_profile` -> `_rebuild_worker` -> `_camilla_worker` ->
`_apply_profile` is a genuine three-function ring, and it blocked nothing: a cycle only obstructs a
split if its members must land in DIFFERENT modules. All three are workers. Together they are
ordinary code that happens to call in a ring -- no import ordering, no lazy imports, no redesign.

**Why a worker exists at all.** ImGui redraws at 60 Hz and every one of these takes long enough to
be seen: a sweep is seconds, a design is FFTs, `store.list_profiles` reads the disk. They run on
`_bg` threads and report through `U`, which is why `U.busy` and `U.status` are written from here and
read by the frame.

**What a worker may not do.** Rendering is an observation; ACTING is what these are for, and the
line between them is the one this project keeps having to redraw. `_load_profile_worker` carries the
note in full: a hot-swap is right when the USER picks a profile and never as a side effect of
drawing. Every entry point here is reached from a click or from startup, never from a frame.
"""
from __future__ import annotations

import dataclasses
import math
import os
import time

import numpy as np

from .analyze import next_pow2, reference_level, smooth_variable_octave
from .design import design_channel
from .gui_core import (
    CAM, HW_RT, RT, U, _RT_CACHE, _bg, _cam_error, _running, _split_measurement,
    _start_transport_poller, _tport, engine_out_channels, engine_routing)
from .gui_data import (
    _AUTOSAVE, _AUTOSAVE_PROFILE, _SIG_CACHE, _autosave_positions, _card_gains, _code_stamp,
    _db_to_frac, _design_settings, _design_signature, _filter_signature, _lab_key,
    _load_alignment, _profile_sig, _profile_stale, _profile_twins, _recipe_summary,
    _refresh_store, _restore_design_settings, _save_alignment, _save_settings, _source_ref,
    _suite_name, alignment_age, perm_repr, store_load_meta, targets_name)
from .gui_hardware import (
    _cap_sos_for, _channels_the_engine_actually_has, _driver_ceiling, _engine_out_channels,
    _lf_source_channels, lf_source_ceiling)
from .gui_plots import (
    _compute_fr, _etc, _fill_seat_graphs, _populate_graphs, _refresh_ba_from_corrections,
    _result_from_ba, _result_from_profile)
from .gui_util import _group_label, _layout, _load_cal

_MUTE_DB = -120.0                # effective silence for the Main fader

def _adopt_engine_layout(n_out: int) -> None:
    """Make the DESIGN describe the system that was just measured.

    Sizing the measurement from the engine was only half of it: the design's own idea of the
    system -- how many channels, which one is the sub, whether there is bass management -- still came
    from U.layout, which follows the Routing tab. So a 2.1 measured into a 2.0 design produced a third
    channel that had no name (it rendered as the bare index "2") and no role, so it was drawn and
    corrected as a full-range main rather than as a subwoofer.

    The roles come from the engine's own strips, not from guessing which index a sub usually is.

    Called whenever the engine is known, not only from a measurement. It used to run in exactly one
    place -- inside the measurement worker -- so on startup `U.layout` was simply whatever was last
    SAVED, which is a fact about the tab that happened to be open when the app last closed. With
    that stale value reading "2.0" on a 2.1 appliance, `_layout().has_sub` is False, bass management
    forces itself off, and the crossover control is not drawn at all: "looks like I can't even
    configure the bass crossover frequency". The same staleness relabelled the subwoofer "2".

    Idempotent, because it now runs from the poller: it writes and saves only when the answer
    actually changes, so it costs nothing on a system already describing itself correctly.
    """
    if n_out <= 0:
        return
    cfg = engine_routing()
    sub = None
    if cfg is not None:
        try:
            sub = next((int(st.out) for st in sorted(cfg.strips, key=lambda s: s.out)
                        if getattr(st, "role", "") == "sub"), None)
        except Exception:
            sub = None
    from . import layouts
    want = layouts.infer(int(n_out), sub is not None, int(sub) if sub is not None else 2)
    if (want == U.layout and int(n_out) == int(U.n_channels)
            and bool(sub is not None) == bool(U.bass_enabled)):
        return                      # already describes the engine; say nothing, save nothing
    U.n_channels = int(n_out)
    U.bass_enabled = sub is not None
    if sub is not None:
        U.sub_channel = int(sub)
    U.layout = want
    U.status = (f"{n_out} outputs -- the playback host's setup "
                f"({layouts.get(U.layout).title if layouts.get(U.layout) else 'custom'})")
    _save_settings()


def _load_measurement(name: str) -> None:
    from . import store
    pos, groups, arr, fs, cal, latency_s = store.load_measurement(name)
    # Adopt the layout the measurement was TAKEN with, before anything derived from it is computed.
    # The channels in this file mean what they meant when they were captured, and labelling them
    # from whatever the UI is currently showing is how a 2.1 measurement's subwoofer came back as
    # "2" after a restart had left the layout at stereo.
    lay = store.measurement_layout(name)
    if lay:
        U.layout = lay
    U.positions = {i: irs for i, irs in enumerate(pos)}     # slot-keyed
    U.groups, U.arrivals, U.fs = groups, arr, fs
    U.latency_s = latency_s
    if cal:
        U.cal_path = cal
    U.ba, U.etc = {}, {}
    _compute_fr()
    U.meas_name = "" if name == _AUTOSAVE else name
    _autosave_positions()          # loaded set becomes the new working set
    U.status = (f"restored {len(pos)} captured positions from your last session"
                if name == _AUTOSAVE
                else f"loaded measurement '{name}' ({len(pos)} positions)")


def _save_measurement_worker() -> None:
    from . import store
    try:
        name = U.meas_name.strip()
        if not name:
            U.status = "name the measurement first"
            return
        if not U.positions:
            U.status = "capture at least one position first"
            return
        pos_list = [U.positions[s] for s in sorted(U.positions)]
        store.save_measurement(name, pos_list, U.groups, U.arrivals, U.fs,
                               U.cal_path or None, U.latency_s, layout=U.layout or "")
        _refresh_store()
        U.status = f"saved measurement '{name}'"
    finally:
        U.busy = ""


def _delete_measurement_worker(name: str) -> None:
    from . import store
    try:
        store.delete_measurement(name)
        _refresh_store()
        U.status = f"deleted measurement '{name}'"
    finally:
        U.busy = ""


#: How far above the level check's settled level the sweep is played.
#:
#: The pink-noise stage ladders up until each output is `MIN_SNR_DB` clear of the room's noise
#: floor, so its answer already means "this is loud enough to measure here". A swept sine then gets
#: a large processing gain from deconvolution on top -- roughly 10*log10(bandwidth * duration),
#: about 49 dB for a 4 s sweep to 20 kHz -- so the same level gives a far better impulse response
#: than the noise burst it was chosen for. This margin is for the DECAY TAIL, which is much quieter
#: than the direct sound the probe measured, not for the direct arrival.
SWEEP_OVER_PROBE_DB = 12.0
#: Never louder than the level the sweep used before any of this existed, so this can only ever
#: make a measurement quieter. A probe forced high by a quiet amplifier or a low volume setting
#: stops here rather than driving the excitation past where it already was.
SWEEP_CEIL_DBFS = -9.0
#: And never so quiet that the measurement is noise. A pathological probe reading must not produce
#: an unusable sweep in silence.
SWEEP_FLOOR_DBFS = -45.0


def sweep_level_dbfs(probe_dbfs: float) -> float:
    """The sweep's RMS level, dBFS, given the level the pink-noise stage settled on.

    Reported: "after measuring the pink noise the sweep volume was excessively high".

    It was, by about 31 dB. `_do_measure` never set `excitation_dbfs`, so the appliance fell back
    to a fixed `amplitude = 0.5` -- roughly -9 dBFS RMS -- while the probe normally settles at
    -40 dBFS. The two stages of one measurement had unrelated levels, and the quieter one had just
    finished measuring exactly how loud this room needs to be driven.

    Also why "the playback volume affects the calibration" was true in a way it should not be: the
    probe adapts to whatever the master gain is and the sweep did not, so the gap between them was
    whatever the knob happened to be set to.
    """
    return max(SWEEP_FLOOR_DBFS, min(SWEEP_CEIL_DBFS, probe_dbfs + SWEEP_OVER_PROBE_DB))


def _levels_before_sweep():
    """Match the channels with pink noise, then PROVE it, before any sweep runs.

    Raises if a trim did not land. That is the whole point of the second stage: a trim can fail to
    apply in ways that all look like success from here -- a gain the engine never read, a config
    that did not hot-swap, an amplifier already clipping so attenuating the digital side moves the
    acoustic level by less than asked -- and a sweep run afterwards measures a system nobody has.
    """
    from . import hardware
    from .runtime import level_match
    cfg = HW_RT().get_config()

    def apply(trims):
        # Into the routing's own per-strip gain, which is where a level the USER can see and undo
        # lives. Pushed to the instance that owns the routing, then read back by the engine.
        for ch, g in (trims or {}).items():
            st = cfg.strip(int(ch))
            if st is not None:
                st.gain_db = round(float(st.gain_db) + float(g), 2)
        return HW_RT().put_config(cfg) or ""

    U.status = "matching channel levels with pink noise..."
    r = level_match(RT(), cfg, in_device=U.in_map[U.in_sel], fs=U.fs,
                    apply=apply, monitor=U.meas_monitor)
    if r.get("error"):
        raise RuntimeError(f"level check failed: {r['error']}")
    if r.get("weak"):
        chans = ", ".join(str(c + 1) for c in r["weak"])
        raise RuntimeError(f"output(s) {chans} never rose clearly above the noise floor - check "
                           f"the amplifier is on and the microphone is in the room")
    if not r.get("verified"):
        gaps = "; ".join(f"output {c + 1} wanted {e:.1f} dB, reads {a:.1f}"
                         for c, (e, a) in (r.get("gaps") or {}).items())
        raise RuntimeError(f"the level trims did not land, so the sweep would measure a system "
                           f"this app does not know about: {gaps}")
    moved = ", ".join(f"{c + 1}:{g:+.1f}" for c, g in sorted((r.get("trims_db") or {}).items())
                      if abs(g) > 0.1)
    # Said, not swallowed: a channel the room's own noise covered was not checked, and a status
    # line claiming "levels matched" over the top of that is the silent success this stage exists
    # to prevent. It does not block the sweep -- an unverifiable channel is a quiet room problem,
    # not a broken system.
    unver = r.get("unverified") or []
    if unver:
        chans = ", ".join(str(c + 1) for c in unver)
        print(f"  levels: output(s) {chans} sit too close to the room's noise floor to verify "
              f"their trim - the reading stopped following the level", flush=True)
    U.status = (f"levels matched ({moved or 'already matched'})"
                + (f"; {len(unver)} unverifiable in this room" if unver else "") + " - sweeping")
    return r.get("probe_dbfs")


def mixed_sum_applies(n_out: int) -> bool:
    """Is the FL+FR sum worth measuring on a system with `n_out` outputs?

    Only on a plain stereo pair. The sum exists for the stereo path's inter-channel checks, which
    is what `layouts.Layout.measure_groups` says it is for; nothing designs a correction from it.
    Beyond two outputs it is a sweep per position spent measuring something that is not a speaker,
    and an entry in the measurement set that later stages can mistake for one.
    """
    return int(n_out) == 2


def _do_measure(groups, want_arrivals, corrected: bool = False):
    """Run one measurement wherever the runtime lives. With want_arrivals, returns
    (irs, arrivals, latency_s); otherwise just irs.

    Note ir_seconds: this used to be 1.0 locally and 0.5 remotely, so the same room measured
    through a Pi produced a shorter impulse response -- less room decay captured, and a
    different correction from identical inputs. Now one value for both.
    """
    from .runtime import MeasureParams, run_measurement
    # No out_device in a SPLIT measurement: the speakers are on the other machine, and U.out_map
    # holds indices into THIS one's PortAudio enumeration -- meaningless there, and the appliance
    # put it straight into an aplay command line ("aplay -D 1: Unknown PCM 1"). Which device the
    # player uses is the player's own routing, the only thing that has decided it since the playback
    # picker went away.
    out_dev = "" if _split_measurement() else U.out_map[U.out_sel]
    params = MeasureParams(out_device=out_dev, in_device=U.in_map[U.in_sel],
                           n_channels=max(_engine_out_channels(),
                                          max((max(g) for g in groups), default=0) + 1),
                           groups=groups, fs=U.fs,
                           duration=U.duration, ir_seconds=1.0, arrivals=want_arrivals,
                           # THROUGH the engines when the speakers are elsewhere. Playing straight at
                           # a device cannot express a routing: a 2.1's three logical channels do not
                           # fit a two-channel card ("Channels count non available"), and even where
                           # they fit, the crossover and trims would not be in the measured path.
                           through_engines=_split_measurement() or corrected,
                           # Verification measures the system AS IT PLAYS -- correction, trims,
                           # crossovers and all -- which means the excitation has to go through the
                           # engines with the pipeline left in place rather than swapped for a bare
                           # one. That is the whole difference between this and a design sweep.
                           include_correction=corrected)

    def progress(st):
        # Feed the same dict the local path always wrote, so the progress bar and input
        # meter work identically against a Pi. Previously a remote sweep showed nothing at
        # all: the call simply blocked until it returned.
        U.meas_monitor["play_frac"] = st.progress
        if st.peak_db is not None:
            U.meas_monitor["in_peak"] = 10.0 ** (st.peak_db / 20.0)

    if _split_measurement():
        # LEVEL FIRST, then the sweeps. The channels are on different amplifiers, so the gain in
        # front of each speaker is a knob nobody recorded: measured on this appliance's 4.1 the
        # rears were 5.6 and 7.9 dB hot, which is both unpleasant at sweep level and a waste of
        # the converter's range (one excitation level has to suit the loudest channel, so every
        # quieter one is measured that much further into the noise). Refuses to sweep on a trim
        # that did not land -- measuring a system whose levels are not what the app believes is
        # worse than not measuring.
        if U.level_match:
            probe_dbfs = _levels_before_sweep()
            if probe_dbfs is not None:
                params = dataclasses.replace(
                    params, excitation_dbfs=sweep_level_dbfs(float(probe_dbfs)))
        # Speakers there, microphone here. One output stream on the player's clock keeps the
        # inter-channel timing exact; the unknown trigger offset is measured, not assumed.
        from .runtime import measure_split
        res = measure_split(RT(), params, in_device=U.in_map[U.in_sel],
                            monitor=U.meas_monitor)
    else:
        res = run_measurement(RT(), params, on_progress=progress,
                              should_cancel=lambda: bool(U.meas_cancel))
    if not res.ok:
        raise RuntimeError(res.error or "measurement produced no impulse responses")
    return (res.irs, res.arrivals, res.latency_s) if want_arrivals else res.irs


def _capture_worker(slot=None) -> None:
    """Capture position `slot` (append if new, re-measure if it exists). Slot 0
    also captures the inter-channel arrival reference."""
    try:
        # How many outputs to measure comes from the machine that will PLAY, not from whichever
        # instance the Routing tab happens to be showing. U.n_channels follows that tab, so with the
        # Mac's 2.0 on screen a 2.1 appliance was measured as two channels and the sub was never
        # swept -- and you had to remember to switch the tab to the Pi first, which is a thing to
        # remember rather than a thing that works. _sync_worker already reads the engine for exactly
        # this reason; the correction path did not.
        n_out = _engine_out_channels()
        _adopt_engine_layout(n_out)
        groups = [[c] for c in range(n_out)]            # each output incl. any sub
        # The FL+FR SUM is a measurement of two speakers radiating together, and its own definition
        # (`layouts.Layout.measure_groups`) scopes it to the stereo path's inter-channel checks. On
        # a system with discrete surrounds and a dedicated subwoofer nothing designs a correction
        # from it -- it becomes one more curve on the response plot and one more sweep per position.
        #
        # Reported while measuring a seven-speaker room: "when measuring, we need to measure just
        # the actual speakers - measuring the mixed logical speaker will produce wrong results".
        # A summed pair is not a speaker, and a set that contains one invites every later stage to
        # treat it as though it were.
        if U.measure_mixed and mixed_sum_applies(n_out):
            groups.append([0, 1])
        U.groups = groups
        U.meas_monitor = {"play_frac": 0.0, "in_peak": 0.0}
        U.meas_cancel = False          # or a previous cancel would kill this sweep too
        if slot is None:
            slot = next((s for s in range(U.n_plan) if s not in U.positions),
                        len(U.positions))
        # the first captured slot also establishes the arrival reference
        if not U.positions or slot == min(U.positions.keys()):
            irs, arr, lat = _do_measure(groups, True)
            U.arrivals = {g[0]: arr[gi] for gi, g in enumerate(groups)
                          if len(g) == 1 and gi in arr}
            # An output with no transient to time -- a subwoofer -- reports no arrival at all now
            # rather than a meaningless one. Recover its delay the way it can be measured: against a
            # full-range output, inside the band the two share. Without this the sub simply gets no
            # delay, which is far better than the 11.7 ms of nonsense that used to come out of
            # peak-picking, but still leaves the crossover un-aligned.
            try:
                from . import passbands, sync
                cfg_eng = engine_routing()
                if cfg_eng is not None:
                    single = {g[0]: irs[gi] for gi, g in enumerate(groups)
                              if len(g) == 1 and gi in irs}
                    bands = {int(st.out): passbands.strip_passband(st, U.fs)
                             for st in cfg_eng.strips}
                    filled, notes = sync.arrivals_in_band(single, U.arrivals, U.fs, bands)
                    U.arrivals = filled
                    U.arrival_notes = notes
                    for nt in notes:
                        print(f"  arrival: {nt}", flush=True)
            except Exception as e:
                U.arrival_notes = [f"could not time the band-limited outputs: {e}"]
            U.latency_s = lat            # buffering delay -> absolute distances
        else:
            irs = _do_measure(groups, False)
        U.positions[slot] = irs        # slot-keyed: no gap-filling, clean re-capture
        U.capture_count += 1
        _compute_fr()
        U.diag, U.room = None, None    # measurement changed -> diagnosis/map are stale
        _autosave_positions()          # survive a restart without an explicit Save
        # per-position QA: SNR (peak vs noise tail) + mic clip check
        mono = irs[0]
        sig = float(np.max(np.abs(mono)))
        noise = float(np.sqrt(np.mean(mono[int(0.75 * len(mono)):] ** 2))) + 1e-9
        snr = 20.0 * np.log10(sig / noise)
        pk = U.meas_monitor.get("in_peak", 0.0)
        verdict = f"position {slot + 1} captured - SNR ~ {snr:.0f} dB"
        clipped = pk > 0.9
        if clipped:
            verdict += "  ! mic clipped, redo"
        elif snr < 20:
            verdict += "  ! low SNR - raise level or shorten room"
        else:
            verdict += "  ok"
        # A polarity finding belongs in the line the user actually reads. On a 2.1 an inverted sub
        # cancels through the crossover rather than summing, so no amount of timing or EQ makes the
        # bass right until it is fixed -- and nothing else in the app can see it.
        inverted = [nt for nt in (U.arrival_notes or []) if "POLARITY" in nt]
        if inverted:
            verdict += "  !! " + " ".join(nt.split("--")[0].strip() for nt in inverted) \
                       + " POLARITY INVERTED -- check the wiring on that output"
        U.status = verdict
        # archive every take (incl. recaptures) append-only - nothing overwritten
        try:
            from . import store
            store.archive_capture(irs, groups, U.arrivals, U.fs, slot,
                                  {"snr_db": round(snr, 1), "mic_peak": round(pk, 3),
                                   "clipped": bool(clipped), "sweep_s": U.duration,
                                   "cal": U.cal_path or "", "n_channels": U.n_channels})
        except Exception:
            pass
    except Exception as e:
        U.status = f"error: {e}"
    finally:
        U.busy = ""
        U.meas_monitor = {}


def _measure_corrected() -> dict:
    """Sweep the system AS IT PLAYS and return {channel: (freqs, dB)}. Also fills U.verify.

    Factored out of `_verify_worker` so the button and the automatic loop measure the same way and
    score the same number -- a loop that judged itself by a different metric than the one on screen
    would be impossible to argue with.
    """
    from . import targets
    from .analyze import smooth_erb
    from .design import spatial_stats
    from .tune import deviation_db
    # The SAME path as a design sweep, with the correction left in. This used to play into
    # BlackHole via find_device() and cap the channel count at two, both of which are facts
    # about a Mac measuring itself -- so with the Pi driving the speakers there was no device
    # to play into and Verify did nothing at all, silently. Reported twice: "I pressed the
    # Verify button in Correct and no sweeps happened".
    # Per channel AND everything together. The sum is not a nicety: it is the only thing a
    # listener is ever exposed to, and it is the only measurement in which several sources sharing
    # a band can be seen interacting at all. Below the crossover a 2.1 has THREE radiators in the
    # room -- both mains and the sub -- and what they do to each other, and to the room's modes, is
    # invisible in any per-channel sweep however carefully it is done. Asked as: "shouldn't the
    # verifier also play the full 2.1 at the same time to see what really happens ... how do you
    # know if that's working without measuring".
    n = _engine_out_channels()
    groups = [[c] for c in range(n)]
    if n > 1:
        groups.append(list(range(n)))
    U.meas_cancel = 0
    irs = _do_measure(groups, want_arrivals=False, corrected=True)
    sum_gi = len(groups) - 1 if n > 1 else None
    cal = _load_cal(U.cal_path)
    tfn = targets.target_fn(targets.names()[U.target_sel])
    devs, resid = [], []
    sum_dev = float("nan")
    U.verified, U.verify_sum = {}, None
    for gi, ir in irs.items():
        nfft = 1 << 16
        f, db, _ = spatial_stats([ir], U.fs, nfft)
        if cal:
            db = cal.correct_magnitude_db(f, db)
        db = db - reference_level(f, db)
        m = f > 0
        db_s = smooth_variable_octave(f[m], db[m], frac_lo=12.0, frac_hi=3.0,
                                      f_hi=2000.0, domain="db")   # match before/after
        U.verified[gi] = (f[m].astype(np.float32), db_s.astype(np.float32))
        # ONE definition of "how far from target", shared with the automatic loop's
        # accept/reject and its convergence test -- see tune.deviation_db.
        if gi == sum_gi:
            U.verify_sum = (f[m].astype(np.float32), db_s.astype(np.float32))
            sum_dev = deviation_db(f[m], db_s, tfn)
            continue                      # scored separately; it is not one channel among many
        devs.append(deviation_db(f[m], db_s, tfn))
        # achieved vs PREDICTED: the model error. Everything the design could not
        # know - engine gain/latency, nonlinearity, convolution differences. This
        # is the number no in-sample metric can produce.
        corrs = getattr(_design_worker, "corrections", {})
        if gi in corrs and corrs[gi].predicted_db is not None:
            cf = np.asarray(corrs[gi].freqs, float)
            pred = np.interp(f[m], cf, np.asarray(corrs[gi].predicted_db, float))
            r = smooth_erb(f[m], db_s - pred, "db")
            r = r - np.median(r[(f[m] >= 200) & (f[m] <= 2000)])
            mb = (f[m] >= 40) & (f[m] <= 16000)
            resid.append(float(np.sqrt(np.mean(r[mb] ** 2))))
    U.verify = {"dev_target": round(float(np.mean(devs)), 2) if devs else float("nan"),
                "residual": round(float(np.mean(resid)), 2) if resid else None,
                "dev_sum": round(float(sum_dev), 2) if sum_dev == sum_dev else None,
                "n": len(devs),
                # Decay, which no magnitude number can stand in for -- see _decay_check.
                "decay": _decay_check(irs, sum_gi)}
    return {gi: v for gi, v in U.verified.items() if gi != sum_gi}


def _decay_check(verify_irs: dict, sum_gi) -> dict:
    """Per-mode T20 before and after, in ms, measured at the seat. {} when it cannot be answered.

    The verification this app never had. `dev_target` scores deviation from a target curve, which
    is a MAGNITUDE metric -- and a mode flattened in magnitude can still ring for a second. Decay
    is a different axis, so a correction could make the room ring LONGER while every number on the
    screen improved. Measured on this system it does exactly that: the magnitude correction alone
    took a 36 Hz mode from 703 ms to 1694 ms. Nothing reported it, because nothing looked.

    "Before" is the ORIGINAL uncorrected measurement, which is already on disk -- no extra sweep,
    and it is the same room, mic and position by construction. "After" is the verification sweep
    that has just run.
    """
    from .modal import Mode, estimate_common_poles, modal_decay_report
    if not U.positions:
        return {}
    # The SUM if it was measured: below the crossover a 2.1 has three radiators driving the room,
    # and modal behaviour is a claim about what they do TOGETHER.
    gi = sum_gi if (sum_gi is not None and sum_gi in verify_irs) else next(iter(verify_irs), None)
    if gi is None:
        return {}
    before_irs = [U.positions[s][gi] for s in sorted(U.positions)
                  if gi in U.positions[s]]
    if not before_irs:
        # The sum was not part of the design measurement (it is a verify-only group). Pool the
        # per-channel captures instead: the modes are the room's, not any one speaker's.
        before_irs = [ir for s in sorted(U.positions) for ir in U.positions[s].values()]
    if not before_irs:
        return {}

    # The modes the design AIMED at, when the profile recorded them. Re-estimating from the
    # corrected room would be circular: a mode the correction had already killed would not be
    # found, so the report would silently omit its own successes.
    saved = getattr(_design_worker, "modes", None)
    if not saved:
        try:
            modes = estimate_common_poles(
                {i: [ir] for i, ir in enumerate(before_irs[:4])}, U.fs)
        except Exception:
            return {}
    else:
        modes = saved
    if not modes:
        return {}
    try:
        before = modal_decay_report(before_irs, U.fs, modes)
        after = modal_decay_report([verify_irs[gi]], U.fs, modes)
    except Exception:
        return {}
    # LEVEL as well as decay, at the same frequencies, from the same two measurements.
    # Judging either alone is exactly how a stage that shortened decay 15% while removing
    # 11 dB of deep bass passed every check the app had: the decay number was good, the
    # level number was never computed, and the only detector was comparing against another
    # product by ear.
    def band_db(irs, f):
        import numpy as _np
        vals = []
        for ir in irs:
            x = _np.asarray(ir, float)
            nfft = 1 << 16
            F = _np.abs(_np.fft.rfft(x, nfft))
            fr = _np.fft.rfftfreq(nfft, 1.0 / U.fs)
            m = (fr >= f / 2 ** (1 / 6)) & (fr <= f * 2 ** (1 / 6))
            ref = (fr >= 200) & (fr <= 400)
            if m.any() and ref.any():
                vals.append(10 * _np.log10(_np.mean(F[m] ** 2) + 1e-30)
                            - 10 * _np.log10(_np.mean(F[ref] ** 2) + 1e-30))
        return float(sum(vals) / len(vals)) if vals else float("nan")

    out = {}
    for f, b in before.items():
        a = after.get(f)
        if a:
            out[f] = (round(b["t20_s"] * 1000.0), round(a["t20_s"] * 1000.0),
                      round(band_db(before_irs, f), 1),
                      round(band_db([verify_irs[gi]], f), 1))
    return out


def _verify_worker() -> None:
    """Re-measure THROUGH the running correction and overlay the result: what the listener
    actually gets, as opposed to what the design predicted they would."""
    try:
        if _running() != "corrected":
            U.status = "start corrected playback first, then Verify"
            return
        _measure_corrected()
        msg = f"verified: {U.verify['dev_target']:.1f} dB RMS from target"
        if U.verify["residual"] is not None:
            msg += f", {U.verify['residual']:.1f} dB vs predicted"
        d = U.verify.get("decay") or {}
        if d:
            # Reported as the MEDIAN across modes and, separately, the worst one. An average
            # alone hides the case that matters: one mode ringing half a second longer is
            # audible however well the others behaved.
            ch = sorted((v[1] - v[0]) / v[0] * 100.0 for v in d.values())
            worst_f = max(d, key=lambda f: (d[f][1] - d[f][0]) / d[f][0])
            wb, wa = d[worst_f][0], d[worst_f][1]
            mid = ch[len(ch) // 2]
            msg += (f"; modal decay {mid:+.0f}% median over {len(d)} mode(s), "
                    f"worst {worst_f:.0f} Hz {wb}->{wa} ms")
            lost = [(f, v[3] - v[2]) for f, v in d.items() if len(v) > 3
                    and v[2] == v[2] and v[3] == v[3]]
            if lost:
                f_worst, dl = min(lost, key=lambda t: t[1])
                msg += f"; level {dl:+.1f} dB at {f_worst:.0f} Hz"
        U.status = msg + " (green overlay on before/after)"
    except Exception as e:
        U.status = f"verify error: {e}"
    finally:
        U.busy = ""


def _push_saved_profile(name: str) -> str:
    """Send a just-saved profile to the configured appliance. A suffix for the status line.

    Saving used to be purely local, and Sync was a button on another tab that nobody has a reason
    to press after designing something -- so the appliance simply did not have the correction you
    had just made, and the phone remote went on offering the older ones. "The latest created
    profile is not synced to the Pi."

    Deliberately narrow: this ONE profile, only when an appliance is configured, and never fatal.
    A design that exists locally is still a design; failing to copy it must not lose it, so the
    outcome is reported rather than raised. The Profiles tab's Sync still exists for the
    library-wide case, which is a different job.
    """
    host = (U.remote_host or "").strip()
    if not host:
        return ""
    try:
        from .runtime import LocalRuntime, transfer
        err = transfer(LocalRuntime(cam=CAM), RT(), name)
        return "" if not err else f" (not sent to the appliance: {err})"
    except Exception as e:
        return f" (not sent to the appliance: {e})"


def _save_profile_worker() -> None:
    from . import store, targets
    from .export import inter_channel_align
    try:
        corrs = getattr(_design_worker, "corrections", {})
        if not corrs:
            U.status = "design a correction first"
            return
        name = (U.profile_name.strip() or U.meas_name.strip() or "profile")
        sig = _filter_signature(corrs, getattr(_design_worker, "lf_modes", None))
        if _design_is_stale():
            # A warning was not enough: four profiles got saved from one design because the
            # warning is advisory and Save stayed live. Refuse, and say what to press.
            U.status = ("NOT saved: the controls have changed since these filters were "
                        "designed, so this would store the PREVIOUS design under a new "
                        "name. Press 'Design correction' first.")
            return
        gains, delays = inter_channel_align(corrs, U.fs, U.arrivals or None)
        meta = {"target": targets.names()[U.target_sel],
                "n_channels": U.n_channels, "delays": delays,
                "design": _design_settings(), "code": _code_stamp(),
                # What the LF and modal stages actually decided. Without this a profile that
                # silently lacks mode-nulling cannot say WHY, and the only way to find out is to
                # re-run the design by hand against the same measurement -- which is how three
                # rounds of "restart and try again" went by with the answer sitting in a variable.
                "lfmode_note": U.lfmode_note, "modal_note": U.modal_note,
                # The modes this design was AIMED at, as data rather than as prose in
                # `modal_note`. What it buys: a verification pass can measure decay at exactly
                # these frequencies instead of re-estimating them from the corrected room (which
                # is circular -- a mode the correction killed would not be found, so the report
                # would quietly omit its own successes), and a seat that has since moved shows up
                # as a mismatch instead of as a stage that appears to do nothing.
                # The shaping itself, as coefficients. A profile that carries its modes
                # but not the filter built from them cannot be re-engaged without re-designing.
                "cap": {str(c): v for c, v in
                        (getattr(_design_worker, "cap", None) or {}).items()},
                "modes": [{"f_hz": round(float(m.f_hz), 2),
                           "t60_s": round(float(m.t60_s), 4),
                           "q": round(float(m.q), 2),
                           "t60_target_s": round(float(getattr(m, "t60_target_s", 0.0) or 0.0), 4)}
                          for m in (getattr(_design_worker, "modes", None) or [])],
                "recipe": _recipe_summary(), "filter_sig": sig,
                **_source_ref(),
                "loudness": U.loudness, "loudness_ref": U.loudness_ref, "result": U.result,
                "realization": U.realization}
        store.save_profile(name, corrs, meta, lf_modes=getattr(_design_worker, "lf_modes", None))
        _refresh_store()
        # Adopt it. These corrections ARE this profile now, so leaving active_profile at
        # "" (fresh design) or the on-the-fly autosave meant the Playback picker had
        # nothing in its list to select and rendered blank right after a save. Match the
        # name store.save_profile actually used, or the lookup misses.
        U.active_profile = store.safe_name(name)
        _SIG_CACHE.clear()
        twins = _profile_twins(sig, exclude=store.safe_name(name))
        U.status = (f"saved profile '{name}'" if not twins else
                    f"saved '{name}' - WARNING: byte-identical filters to "
                    f"{', '.join(repr(t) for t in twins[:3])}. Nothing was re-designed, so "
                    f"switching between them will sound the same.")
        U.status += _push_saved_profile(store.safe_name(name))
    finally:
        U.busy = ""


def _delete_profile_worker(name: str, remote_too: bool = True) -> None:
    """Delete a profile here and, when an appliance is configured, there as well.

    Both sides on purpose. A library split across two machines that only deletes on one grows a
    second copy of everything you have thrown away, and the appliance's picker -- which is what a
    phone shows -- keeps offering designs that no longer exist anywhere you can see them. Deleting
    what you are looking at, by name, is a different act from a sync that deletes on its own; the
    latter still does not exist (see runtime.sync_profiles).
    """
    from . import store
    note = ""
    try:
        if remote_too and (U.remote_host or "").strip():
            try:
                err = RT().delete_profile(name)
                note = f" (appliance: {err})" if err else " (and on the appliance)"
            except Exception as e:
                note = f" (but not on the appliance: {e})"
        store.delete_profile(name)
        if U.active_profile == name:
            # Cleared AND saved. Clearing only the in-memory pointer left the deleted name in
            # settings.json, so the next launch loaded it, failed, and reported "profile could not
            # be loaded" for something the user had deleted and could no longer see anywhere.
            U.active_profile = ""
            _save_settings()
        _refresh_store()
        U.profile_cmp = {}                 # the comparison is stale the moment either side changes
        U.status = f"deleted profile '{name}'" + note
    finally:
        U.busy = ""


def _apply_profile(name: str, auto_rebuild: bool = True) -> dict:
    """Load a profile's corrections into the live design slot and mark it active.
    Pure state update when `auto_rebuild=False` (used when reflecting an appliance's
    engaged profile on connect) so connecting never silently rebuilds and pushes."""
    from . import store
    corrs, meta = store.load_profile(name)
    _design_worker.corrections = corrs
    _design_worker.lf_design = None
    _design_worker.lf_modes = meta.get("lf_modes")   # LF drive filters ride with the profile
    U.lfmode_enabled = bool(meta.get("lf_modes"))
    U.active_profile = name
    U.profile_delays = {int(k): v for k, v in (meta.get("delays") or {}).items()}
    U.loudness = bool(meta.get("loudness", U.loudness))
    U.loudness_ref = float(meta.get("loudness_ref", U.loudness_ref))
    # before/after + score for the hero: stored with the profile, or reconstructed
    # from its FIRs + source measurement for profiles saved before it was stored.
    U.result = meta.get("result") or _result_from_profile(corrs, meta, name)
    if U.result:
        # Stamp the source so the graph can name what it is showing. Without this, two
        # profiles with identical filters draw an identical curve and there is no way to
        # tell "the same correction twice" from "the view failed to update".
        U.result = {**U.result, "profile": name,
                    "realization": meta.get("realization", "fir")}
    # Filters are stored, not the recipe for making them, so design-code changes leave a
    # profile holding output the same measurement would no longer produce. Rebuild it from
    # its own measurement and settings rather than serving something stale in silence.
    stale = _profile_stale(meta)
    if stale and name != _AUTOSAVE_PROFILE and U.auto_rebuild and auto_rebuild:
        U.stale_note = (name, stale)
        _bg(_rebuild_worker, name)
    elif stale:
        U.stale_note = (name, stale)
    else:
        U.stale_note = None
    return corrs


def _rebuild_worker(name: str, force: bool = False,
                    source: str | None = None) -> None:
    """Re-design a profile from its own source measurement and settings, in place.

    Only ever called for a profile whose stored code fingerprint no longer matches, and
    only when its source measurement is still on disk — the measurement is the input, and
    without it a profile's filters cannot be reproduced by anything.
    """
    from . import store, targets
    from .export import inter_channel_align
    try:
        corrs, meta = store.load_profile(name)
        # An explicit source overrides the recorded one. Profiles saved before profiles
        # recorded their measurement have none at all, and the app cannot guess which of
        # several captures made them -- but the user can.
        src = source or meta.get("source") or ""
        if source:
            force = True                # a chosen measurement is an accepted difference
        if not src or src not in store.list_measurements():
            U.status = (f"'{name}' was built by older design code, but its source "
                        f"measurement ('{src or 'unknown'}') is gone - keeping the "
                        f"existing filters. Re-measure to rebuild it.")
            return
        want = None if force else meta.get("source_fingerprint")
        if want and store.measurement_fingerprint(src) != want:
            # Most often the hidden session slot, overwritten by a later capture. Designing
            # from different data under this profile's name would be a silent substitution.
            U.status = (f"'{name}' was built by older design code, but '{src}' no longer "
                        f"holds the same measurement - keeping the existing filters. "
                        f"Re-design it from the capture you want.")
            return
        # Always restore the profile's OWN parameters when it has them -- a chosen capture
        # changes the measurement, not the design. `force` only waives the requirement that
        # they exist, and the source-fingerprint check.
        had_settings = _restore_design_settings(meta)
        if not had_settings and not force:
            U.status = (f"'{name}' predates stored design settings, so an automatic "
                        f"rebuild could change the correction - left alone. Re-design it "
                        f"by hand if you want it refreshed.")
            return
        _load_measurement(src)
        _design_worker()                       # the real pipeline, the profile's settings
        fresh = getattr(_design_worker, "corrections", {})
        if not fresh:
            U.status = f"rebuild of '{name}' produced nothing - kept the old filters"
            return
        gains, delays = inter_channel_align(fresh, U.fs, U.arrivals or None)
        sig = _filter_signature(fresh, getattr(_design_worker, "lf_modes", None))
        # Whether these parameters are the profile's OWN or were taken from the UI because it
        # had none. Without the flag, a regeneration silently promotes the settings that
        # happened to be showing into the profile's recorded history, and it then reads as
        # authoritative and up to date forever -- which is how two profiles named "Pole
        # Phase" ended up permanently recording realization=fir.
        meta2 = {**meta, "target": targets_name(), "filter_sig": sig,
                 "design_inferred": not had_settings,
                 "n_channels": U.n_channels, "delays": delays,
                 "design": _design_settings(), "code": _code_stamp(),
                 "lfmode_note": U.lfmode_note, "modal_note": U.modal_note,
                 "cap": {str(c): v for c, v in
                         (getattr(_design_worker, "cap", None) or {}).items()},
                 "modes": [{"f_hz": round(float(m.f_hz), 2),
                            "t60_s": round(float(m.t60_s), 4),
                            "q": round(float(m.q), 2),
                            "t60_target_s": round(float(getattr(m, "t60_target_s", 0.0) or 0.0), 4)}
                           for m in (getattr(_design_worker, "modes", None) or [])],
                 # A rebuild must write the SAME metadata a fresh save does, or it leaves
                 # the profile half-migrated -- the first version omitted the recipe, so a
                 # rebuilt profile still read "(pre-registry profile)" in Profiles, which is
                 # the exact bug the rebuild was meant to clear.
                 "recipe": _recipe_summary(),
                 "source": src, "source_live": src == _AUTOSAVE,
                 "source_fingerprint": store.measurement_fingerprint(src),
                 "result": U.result, "realization": U.realization,
                 "rebuilt_from": meta.get("code", {}).get("fingerprint", "unknown")}
        store.save_profile(name, fresh, meta2,
                           lf_modes=getattr(_design_worker, "lf_modes", None))
        U.active_profile = name                # _design_worker cleared it (fresh design)
        if U.stale_note and U.stale_note[0] == name:
            U.stale_note = None
        U.prof_curve_cache.pop(name, None)
        U.profile_cmp = {}                     # force Pi comparison refresh
        _SIG_CACHE.clear()
        _refresh_store()
        twins = _profile_twins(sig, exclude=store.safe_name(name))
        # Regenerating SEVERAL settings-less profiles from one capture makes them identical
        # by construction -- they all get the settings currently showing in Correct. That is
        # unavoidable (their own settings were never recorded) but it must not be silent,
        # which is exactly how four identical profiles went unnoticed the first time.
        U.status = (f"regenerated '{name}'" if not twins else
                    f"regenerated '{name}' - WARNING: now byte-identical to "
                    f"{', '.join(repr(t) for t in twins[:3])}. Profiles with no stored "
                    f"settings all take the CURRENT ones, so regenerating several from the "
                    f"same capture gives one correction under several names. Re-design each "
                    f"deliberately in Correct and save it instead.")
        if _running() == "corrected":        # hot-swap the new filters into the stream
            _camilla_worker("corrected")
    except Exception as e:
        U.status = f"could not rebuild '{name}': {e}"
    finally:
        U.busy = ""


def _save_autosave_profile(corrs: dict) -> None:
    """Persist an unsaved (e.g. on-the-fly) correction to a hidden profile slot so
    corrected playback can resume after a restart - otherwise it lives only in
    memory and is lost on quit."""
    from . import store, targets
    from .export import inter_channel_align
    try:
        _, delays = inter_channel_align(corrs, U.fs, U.arrivals or None)
        if U.profile_delays is not None:
            delays = U.profile_delays
        # Computed, not referenced: this said `"filter_sig": sig` with no `sig` in scope, so the
        # whole body raised NameError into the bare `except` below and the autosave never happened
        # -- exactly the loss the docstring above says it exists to prevent.
        sig = _filter_signature(corrs, getattr(_design_worker, "lf_modes", None))
        meta = {"target": targets.names()[U.target_sel],
                "n_channels": U.n_channels, "delays": delays,
                "design": _design_settings(), "code": _code_stamp(),
                "recipe": _recipe_summary(), "filter_sig": sig,
                **_source_ref(),
                "loudness": U.loudness, "loudness_ref": U.loudness_ref, "result": U.result,
                "realization": U.realization}
        store.save_profile(_AUTOSAVE_PROFILE, corrs, meta,
                           lf_modes=getattr(_design_worker, "lf_modes", None))
    except Exception:
        pass


def _load_profile_worker(name: str, engage: bool = True) -> None:
    """Load `name` into THIS app. `engage=False` loads it locally and touches no engine.

    `engage` exists because opening a view must never write. The Playback tab adopts the profile
    the engine is playing so its own tabs have something to show, and that adopt used to fall
    through to the hot-swap below: merely opening the tab rebuilt a Playback from this machine's
    local state, restarted the engine with it, and then re-asserted this machine's fader -- so the
    Pi's volume jumped to the desktop's saved value, discarding whatever the volume knob had set.
    Reported as "I just opened the view and it changed the volume".

    A hot-swap is right when the USER picks a profile; it is never right as a side effect of
    rendering.
    """
    try:
        corrs = _apply_profile(name)
        U.status = f"loaded profile '{name}'"
        # Reconstruct the analysis graphs so a saved profile can be examined exactly like a
        # fresh design. Costs a few FFTs; it is why this runs in a worker.
        try:
            _, _meta = store_load_meta(name)
            U.ba, U.etc, U.gd, U.csd, U.ph, U.seats = {}, {}, {}, {}, {}, {}
            _populate_graphs(corrs, _meta)
        except Exception:
            pass
        if engage and _running():             # hot-swap into the live stream
            _camilla_worker("corrected")
    except Exception as e:
        U.status = f"could not load profile '{name}': {e}"
    finally:
        U.busy = ""


def _design_worker() -> None:
    try:
        chans = sorted({g[0] for g in U.groups if len(g) == 1})
        if not chans:
            U.status = "measure at least one position first"
            return
        chans, layout_note = _channels_the_engine_actually_has(chans)
        if not chans:
            U.status = layout_note
            return
        from . import targets
        U.ba, U.etc, U.gd, U.verified, U.csd = {}, {}, {}, {}, {}
        U.ph, U.seats = {}, {}
        U.active_profile = ""              # fresh design, not a loaded profile
        U.profile_delays = None            # fresh design uses live arrivals
        cal = _load_cal(U.cal_path)
        tname = targets.names()[U.target_sel]
        tfn = targets.target_fn(tname)
        corrections = {}
        n = len(chans)
        # CAP modal decay control: estimate the room's common ringing modes once
        # from all channels, then hand each channel its min-phase decay-shortening
        # prefilter (composes cleanly with the per-channel inversion).
        cap_by_ch, mask_by_ch = {}, {}
        modes_for_null = []
        # The mode-null LF stage needs the room's poles too, so estimate them whenever
        # either stage wants them - the estimate is shared, not duplicated.
        want_modes = (U.modal_enabled or U.realization.startswith("parallel")
                      or (U.lfmode_enabled and U.lf_algo == "mode-null"))
        if want_modes:
            from .modal import (estimate_common_poles, cap_sections, cap_no_boost_mask,
                                cap_sos)
            U.progress = ("modal analysis", 0.02)
            irs_by_ch = {}
            for ch in chans:
                gi = next(i for i, g in enumerate(U.groups) if g == [ch])
                irs_by_ch[ch] = [U.positions[s][gi] for s in sorted(U.positions)
                                 if gi in U.positions[s]]
            modes = estimate_common_poles(irs_by_ch, U.fs)
            modes_for_null = modes
            # Kept so it can be SAVED with the profile. Without it a finished correction cannot
            # say which frequencies it was aiming at, so nobody can check afterwards whether the
            # room it was designed for is the room it is playing in -- and a mode that moved is
            # indistinguishable from a stage that did nothing.
            _design_worker.modes = modes
        if U.modal_enabled and want_modes:
            U.modal_note = (f"modal control: shortening {len(modes)} ringing mode(s) - "
                            + ", ".join(f"{m.f_hz:.0f} Hz ({m.t60_s*1000:.0f}->"
                                        f"{m.t60_target_s*1000:.0f} ms)" for m in modes[:4])
                            if modes else "modal control: no strong ringing modes found")
        # Low-frequency mode control (mono bass below the crossover).
        # Computed before the mains so they can be designed to hand the bass over.
        _design_worker.lf_design = None
        # EVERY output that radiates below the crossover is a source, not just the front pair.
        # This is the difference between the stage working and not working: with two sources there
        # is one degree of freedom, and on both of this room's real multi-position measurements
        # design_mode_null_lf returned None -- "the honest outcome in a symmetric room with two
        # sources", as it says itself. A subwoofer is a third source in a different part of the
        # room, and modenull.plan_nulls has always said what that buys: "with N >= 3 sources most
        # nulls are cheap ... the concrete benefit of running a subwoofer as its own corrected
        # source rather than a summed low-pass". It was written for this and was never handed it.
        lf_srcs = _lf_source_channels(chans)
        # ...and the sub must still exist. Designing mode nulling around a source the system no
        # longer has produces a drive filter for nothing and counts a degree of freedom that is
        # not there -- which is worse than declining, because it looks like it worked.
        sub_present = (not U.bass_enabled) or (int(U.sub_channel) in chans)
        if U.lfmode_enabled and sub_present and len(lf_srcs) >= 2 and len(U.positions) >= 3:
            gidx = {}
            for c in lf_srcs:
                i = next((i for i, g in enumerate(U.groups) if g == [c]), None)
                if i is not None:
                    gidx[c] = i
            lf_srcs = tuple(c for c in lf_srcs if c in gidx)
            pos_irs = [{c: p[gidx[c]] for c in lf_srcs} for p in
                       (U.positions[s] for s in sorted(U.positions))
                       if all(gidx[c] in p for c in lf_srcs)]
            U.progress = ("low-frequency spatial control", 0.05)
            if U.lf_algo == "mode-null":
                # experimental: refuse to excite classified modes instead of fitting
                # measured seats. Needs the modal stage's poles.
                from .modenull import design_mode_null_lf
                nulls = design_mode_null_lf(pos_irs, modes_for_null, U.fs,
                                            sources=lf_srcs, f_xo=U.lfmode_xo)
                lf = nulls
                _design_worker.lf_design = nulls
                if nulls is not None:
                    r = nulls.report
                    U.lfmode_note = (f"mode-null: {r['n_nullable']} of {r['n_total']} modes "
                                   f"nullable, effort +{nulls.effort_db:.1f} dB")
                    U.modenull_report = r
                    U.place_advice = r.get("advice") or []
                    warn = lf_source_ceiling(U.lfmode_xo, U.bass_enabled, U.crossover)
                    if warn:
                        U.lfmode_note += " - " + warn
                else:
                    U.lfmode_note = (
                        f"mode-null: no mode confidently nullable from {len(lf_srcs)} source(s)"
                        + (" - expected with 2 sources in a symmetric room; a subwoofer used as "
                           "its own source is what makes most nulls cheap"
                           if len(lf_srcs) < 3 else " - this room's modes are driven by the same "
                           "component the seat needs"))
                    U.modenull_report = None
            else:
                from .algorithms import get as _get_algo
                try:
                    # (position_irs, modes, fs) -- this used to pass (pos_irs, fs) and drop
                    # `modes` entirely, so U.fs landed in the modes slot and `fs` was missing:
                    # selecting "mode-null-lf" raised TypeError and the design died. It also
                    # never passed `sources`, so even had it run it would have defaulted to the
                    # front pair -- two sources, which is the case that nulls nothing.
                    lf = _get_algo("lf_multisource", U.lf_algo, "1").fn(
                        pos_irs, modes_for_null, U.fs, sources=lf_srcs, f_xo=U.lfmode_xo)
                except KeyError as e:
                    lf = None
                    U.lfmode_note = (f"LF algorithm '{U.lf_algo}' is not installed "
                                   f"- select another. ({e})")
                _design_worker.lf_design = lf
            # Each branch above has already said what happened in its own vocabulary. This line
            # used to overwrite both with a seat-variance summary -- which only the seat-fitting
            # algorithm produces. A mode-null design has no `seat_std_before_db`, so the moment the
            # stage SUCCEEDED the whole design raised AttributeError and produced nothing: the
            # failure path was the only one that worked. It is now written only where the fields
            # exist, and it appends rather than replaces.
            if lf is not None and hasattr(lf, "seat_std_before_db"):
                U.lfmode_note = (f"LF mode control: seat variance {lf.seat_std_before_db:.1f}->"
                                 f"{lf.seat_std_after_db:.1f} dB (mono bass < {lf.f_xo:.0f} Hz)")
            elif lf is None and not U.lfmode_note:
                U.lfmode_note = "LF mode control: no useful gain in this room - left off"
        elif U.lfmode_enabled:
            U.lfmode_note = (
                f"LF mode control: needs >=2 low-frequency sources (found {len(lf_srcs)}) and "
                f">=3 measured positions (found {len(U.positions)}). One seat cannot tell a room "
                f"mode from the speaker's own response -- that is what moving the mic reveals.")
        # Decay shaping is built AFTER the null, and only for the modes the null DECLINED.
        #
        # Both stages used to receive the same mode list, so a mode could be nulled and shaped:
        # two corrections for one problem, each unaware of the other, and the level cost of the
        # pair falling on the bass. The split follows the feasibility the null already computes --
        # a null survives when enough drive is left after projecting the mode out (retained_db)
        # and when the mode is not driven by the very component the seat needs (alignment). Where
        # that holds, nulling is close to free and is the better tool: it removes the excitation
        # rather than damping the resonance. Where it does not -- and below ~50 Hz in a small room
        # it usually does not, because the mode dominates the seat for every source at once -- the
        # honest answer is to shape the decay and leave the level alone.
        if U.modal_enabled and want_modes and modes:
            taken = set(getattr(_design_worker, "lf_design", None).admitted_hz
                        if getattr(getattr(_design_worker, "lf_design", None),
                                   "admitted_hz", None) else ())
            for_cap = [m for m in modes if round(float(m.f_hz), 1) not in taken]
            for ch in chans:
                cap_by_ch[ch] = cap_sections(for_cap, ch, U.fs)
                # 65536 = next_pow2(taps * 4), the grid design.build works on -- the same one
                # design_cap_fir used, so the mask lands where the inversion reads it.
                mask_by_ch[ch] = cap_no_boost_mask(cap_by_ch[ch], U.fs, 1 << 16)
            if taken:
                U.modal_note += (f" ({len(taken)} mode(s) left to the LF null: "
                                 + ", ".join(f"{f:.0f} Hz" for f in sorted(taken)[:4]) + ")")

        for idx, ch in enumerate(chans):
            gi = next(i for i, g in enumerate(U.groups) if g == [ch])
            slots = [s for s in sorted(U.positions) if gi in U.positions[s]]
            irs = [U.positions[s][gi] for s in slots]
            # main-seat priority: weight the first (reference) seat higher so the
            # correction is best at the main chair while still robust elsewhere.
            w = None
            if U.main_seat_boost > 1.0 and slots:
                w = [U.main_seat_boost if s == slots[0] else 1.0 for s in slots]

            def prog(stage, frac, _ch=ch, _i=idx):
                U.progress = (f"{_group_label([_ch])}: {stage}", (_i + frac) / n)

            if U.realization in ("parallel", "parallel-phase"):
                # Fixed-pole parallel bank: same guards, convex fit, zero latency.
                from .parallel import design_channel_parallel
                mf = [m.f_hz for m in modes_for_null] if modes_for_null else None
                t60h = (float(np.median([m.t60_s for m in modes_for_null]))
                        if modes_for_null else 0.45)
                # measured early-reflection arrivals size the latency budget the
                # phase correction is allowed to spend
                refl_ms = None
                if U.realization == "parallel-phase":
                    from .diagnose import _reflections_list
                    a = np.asarray(irs[0], dtype=float)
                    rl = _reflections_list(a, U.fs, int(np.argmax(np.abs(a))))
                    refl_ms = [r[0] for r in rl] or None
                exc_g = np.geomspace(15.0, min(20000.0, 0.47 * U.fs), 400)
                exc_c = _driver_ceiling(exc_g)
                corr = design_channel_parallel(
                    irs, U.fs, target_fn=tfn, taps=16384, cal=cal,
                    excursion_ceiling_db=(exc_g, exc_c) if exc_c is not None else None,
                    max_boost_db=U.max_boost, protect_f=35.0,
                    mode_freqs=mf, t60_hint=max(t60h, 0.15), weights=w,
                    phase_strength=(U.par_phase if U.realization == "parallel-phase"
                                    else 0.0),
                    reflections_ms=refl_ms, excess_f_hi=U.excess_fhi,
                    prefilter_sos=_cap_sos_for(cap_by_ch, ch),
                    no_boost_mask=mask_by_ch.get(ch),
                    strength=U.strength, f_hi=U.curtain)
            else:
                exc_c = None
                if _driver_ceiling(np.array([40.0])) is not None:
                    _ff = np.fft.rfftfreq(next_pow2(16384 * 4), 1.0 / U.fs)
                    exc_c = _driver_ceiling(_ff)
                kw = dict(taps=16384, excess_f_hi=U.excess_fhi,
                          excess_fdw_rule=U.excess_fdw,
                          weights=w, excursion_ceiling_db=exc_c,
                          cal=cal, target_fn=tfn, progress=prog,
                          strength=U.strength, f_hi=U.curtain, max_boost_db=U.max_boost,
                          prefilter_sos=_cap_sos_for(cap_by_ch, ch),
                          no_boost_mask=mask_by_ch.get(ch),
                          inversion=((U.algo_sel["inversion"], "1")
                                     if U.algo_sel.get("inversion") else None))
                # Which measured magnitude the inversion is asked to flatten. This stage
                # kind was registered, documented and measured, and then never referenced
                # from the app at all - so direct-field could not be selected, let alone
                # compared. design_channel_directfield is a drop-in for design_channel
                # (it substitutes the measurement and forwards everything else), which is
                # why this is a dispatch and not a second pipeline.
                sd = U.algo_sel.get("source_domain") or "steady-state"
                if sd == "steady-state":
                    corr = design_channel(irs, U.fs, **kw)
                else:
                    from .algorithms import get as _get_algo
                    kw.pop("progress", None)      # not part of the source_domain contract
                    corr = _get_algo("source_domain", sd, "1").fn(irs, U.fs, **kw)
            corrections[ch] = corr
            f = corr.freqs
            m = f > 0
            fm = f[m]
            # Display smoothing for the before/after curves: fine (1/12-oct) in the
            # bass so room modes read at true depth, broadening to ~1/3-oct above
            # 2 kHz so the raw-FFT HF grass doesn't bury the trend. db-domain (for
            # viewing) - the correction itself uses the unsmoothed data.
            def _disp(db):
                return smooth_variable_octave(fm, db, frac_lo=12.0, frac_hi=3.0,
                                              f_hi=2000.0, domain="db").astype(np.float32)
            U.ba[ch] = (fm.astype(np.float32), _disp(corr.measured_db[m]),
                        _disp(corr.predicted_db[m]),
                        targets.build(tname, f)[m].astype(np.float32))
            U.etc[ch] = _etc(irs[-1], U.fs)
            # group delay before/after (relative, LF band) for the plot
            from scipy.signal import fftconvolve
            from .analyze import group_delay_ms
            rep = irs[0]        # the reference seat, as everywhere else
            fg, gm = group_delay_ms(rep, U.fs, nfft=1 << 15)
            _, gc = group_delay_ms(fftconvolve(rep, corr.fir), U.fs, nfft=1 << 15)
            mg = (fg >= 20) & (fg <= 1000)
            U.gd[ch] = (fg[mg].astype(np.float32),
                        (gm - np.median(gm[mg]))[mg].astype(np.float32),
                        (gc - np.median(gc[mg]))[mg].astype(np.float32))
            # Coherent excess phase before/after — the quantity the excess-phase stage
            # actually targets. The group-delay plot above cannot show this: single-seat
            # group delay is dominated by modal delay the stage deliberately leaves alone,
            # so it barely moves even when the correction works.
            try:
                from .design import excess_phase_report
                pf, pb, pc = excess_phase_report(irs, U.fs)
                _pf2, pa, _pc2 = excess_phase_report(irs, U.fs, fir=corr.fir)
                U.ph[ch] = (pf.astype(np.float32), pb.astype(np.float32),
                            pa.astype(np.float32), pc.astype(np.float32))
            except Exception:
                U.ph.pop(ch, None)          # a diagnostic must never fail a design
            _fill_seat_graphs(ch, irs, corr.fir, U.fs)
            # cumulative spectral decay, measured vs corrected
            from .analyze import csd
            fc, meas_sl, tms = csd(rep, U.fs)
            _, corr_sl, _ = csd(fftconvolve(rep, corr.fir), U.fs)
            U.csd[ch] = (fc, meas_sl, corr_sl, tms)
        # Auditory L/R matching: correct the *difference* between the channels
        # harder than either channel's absolute flatness (an interaural level
        # difference is audible from ~0.5-1 dB, a shared deviation is just tonal
        # balance). Applied symmetrically, so it costs no level.
        if (U.pair_match and U.algo_sel.get("pair_match") != "off"
                and {0, 1} <= set(corrections)):
            from .design import (align_interaural_phase, match_channel_group,
                                 match_channel_pair)
            from .layouts import get as _layout_get
            matched = match_channel_pair(corrections, max_boost_db=U.max_boost,
                                         no_boost_mask=mask_by_ch or None)
            # Multichannel timbre matching: match Center to L/R above 80 Hz and
            # symmetric surround pairs to each other (only when a named layout
            # identifies those roles; never include LFE/SUB or guess on custom).
            lay = _layout_get(U.layout)
            if lay is not None:
                non_sub = {ch for ch in matched if lay.role(ch) != "sub"}
                if {0, 1, 2} <= non_sub and lay.label(2) == "C":
                    matched = match_channel_group(matched, (0, 1, 2), f_lo=80.0,
                                                  max_boost_db=U.max_boost,
                                                  no_boost_mask=mask_by_ch or None)
                for sl, sr in ((2, 3), (4, 5), (6, 7)):
                    if ({sl, sr} <= non_sub
                            and (lay.label(sl), lay.label(sr)) in (("RL", "RR"), ("SL", "SR"))):
                        matched = match_channel_pair(matched, left=sl, right=sr,
                                                     max_boost_db=U.max_boost,
                                                     no_boost_mask=mask_by_ch or None)
            # ITD-band (100-800 Hz) interaural phase alignment (<= 2 ms all-pass).
            matched = align_interaural_phase(matched, left=0, right=1,
                                             max_latency_ms=2.0)
            # Sub-to-mains crossover-band causal all-pass phase alignment (<= 2 ms).
            sub_ch = None
            if U.bass_enabled and int(U.sub_channel) in matched:
                sub_ch = int(U.sub_channel)
            elif lay is not None and lay.sub_channel is not None and int(lay.sub_channel) in matched:
                sub_ch = int(lay.sub_channel)
            if sub_ch is not None and U.positions:
                from .design import align_crossover_phase
                from .export import inter_channel_align
                irs_xo = {}
                for ch_x in matched:
                    gi_x = next((i for i, g in enumerate(U.groups) if g == [ch_x]), None)
                    if gi_x is not None:
                        lst = [U.positions[s][gi_x] for s in sorted(U.positions)
                               if gi_x in U.positions[s]]
                        if lst:
                            irs_xo[ch_x] = lst
                if sub_ch in irs_xo and ({0, 1} & set(irs_xo)):
                    _, dlys = inter_channel_align(matched, U.fs, U.arrivals or None)
                    xo_hz = float(getattr(U, "crossover", 80.0) or 80.0)
                    matched = align_crossover_phase(
                        matched, main_channels=(0, 1), sub_channel=sub_ch,
                        irs_by_ch=irs_xo, fs=U.fs, crossover_hz=xo_hz,
                        delays_ms=dlys, max_latency_ms=2.0)
            for ch, c in matched.items():
                if ch in U.ba and c.predicted_db is not None:
                    fm2, me2, _pr, tg2 = U.ba[ch]
                    pr2 = np.interp(fm2, np.asarray(c.freqs, float),
                                    np.asarray(c.predicted_db, float))
                    U.ba[ch] = (fm2, me2,
                                smooth_variable_octave(fm2, pr2, frac_lo=12.0, frac_hi=3.0,
                                                       f_hi=2000.0,
                                                       domain="db").astype(np.float32), tg2)
            corrections = matched
        _design_worker.corrections = corrections
        _design_worker.no_boost_mask = mask_by_ch or None
        # Align the LF drive path to the mains through the crossover (delay/polarity),
        # then keep it only if the summed field is clean.
        _design_worker.lf_modes = None
        _design_worker.modes = getattr(_design_worker, "modes", None)
        _design_worker.cap = {c: v for c, v in cap_by_ch.items() if v}
        lf = _design_worker.lf_design
        if lf is not None and 0 in corrections and 1 in corrections:
            from .lfalign import align_crossover
            first = U.positions[sorted(U.positions)[0]]
            # EVERY low-frequency source, not just the front pair. The sub is usually the
            # strongest contributor down here -- on this room it couples 6.4x harder to the worst
            # mode than either main -- so leaving it out means judging the summed field of a
            # system that does not exist, and then vetoing the design over the difference.
            seat_irs, main_firs = {}, {}
            for c in getattr(lf, "firs", {}):
                g = next((i for i, gg in enumerate(U.groups) if gg == [c]), None)
                if g is None or g not in first:
                    continue
                seat_irs[c] = first[g]
                if c in corrections:
                    main_firs[c] = corrections[c].fir
            # A sub has no high-passed branch, so it contributes to the LF path only: it is in
            # seat_irs and deliberately not in main_firs.
            lay_roles = _layout()
            for c in list(main_firs):
                if lay_roles is not None and lay_roles.role(c) == "sub":
                    main_firs.pop(c, None)
            delay_ms, invert, ok, _detail = align_crossover(
                seat_irs, main_firs, lf.firs, U.fs, lf.f_xo, sources=tuple(sorted(seat_irs)))
            if ok:
                _design_worker.lf_modes = {"crossover_hz": lf.f_xo, "firs": lf.firs, "fs": U.fs,
                                          "delay_ms": delay_ms, "invert": invert}
                U.lfmode_note += f" - aligned +{delay_ms:.1f} ms{' (inverted)' if invert else ''}"
            else:
                U.lfmode_note = "LF stage: crossover would suck out - left off"
        U.result = _result_from_ba(U.ba)   # before/after + flatness score for Playback
        _design_worker.signature = _design_signature()
        U.status = f"designed {len(chans)} channel(s)"
        # Loudest warning this stage can raise, because it is the one failure that every other
        # number reported as healthy: a design that ends BELOW the untreated room in a band where
        # the target asked for more. Found last time by comparing against another product by ear.
        gave = max((float(getattr(c, "bass_given_away_db", 0.0) or 0.0)
                    for c in corrections.values()), default=0.0)
        if gave > 1.0:
            U.status = (f"designed {len(chans)} channel(s) - WARNING: this correction gives away "
                        f"up to {gave:.1f} dB of bass. Below 120 Hz it predicts LESS output than "
                        f"no correction at all, in a band where your target asks for more. "
                        f"Check the modal stages before trusting it.")
    except Exception as e:
        U.status = f"design error: {e}"
    finally:
        U.busy = ""
        U.progress = None


def _design_is_stale() -> bool:
    return (bool(getattr(_design_worker, "corrections", {}))
            and getattr(_design_worker, "signature", None) != _design_signature())


def _align_crossover_from_measurement() -> str:
    """Time and polarity the band-limited outputs against the mains, from the IRs already measured.

    Computed rather than swept for: summing two measured impulse responses at a trial delay is
    arithmetic, so a few hundred candidates cost less than one sweep. The result is applied to the
    routing's own delay/invert, so it survives into every future playback rather than living inside
    a filter.
    """
    from . import layouts, tune
    lay = layouts.get(U.layout)
    if lay is None or not lay.has_sub or not U.positions:
        return ""
    sub, mains = lay.sub_channel, lay.mains()
    first = U.positions[sorted(U.positions)[0]]
    gi_of = {tuple(g): i for i, g in enumerate(U.groups or [])}
    i_sub = gi_of.get((sub,))
    i_main = next((gi_of.get((m,)) for m in mains if gi_of.get((m,)) is not None), None)
    if i_sub is None or i_main is None or i_sub not in first or i_main not in first:
        return ""
    xo = float((getattr(U, "bass", None) or {}).get("crossover_hz") or 80.0)
    al = tune.align_crossover(first[i_main], first[i_sub], U.fs, xo)
    if al.improvement_db < 0.5:
        return f"crossover already summing well ({al.improvement_db:+.2f} dB available, left alone)"
    U.tune_alignment = {"channel": sub, "delay_ms": round(al.delay_ms, 3),
                        "invert": al.invert, "gain_db": round(al.improvement_db, 2)}
    return (f"crossover: {al.delay_ms:+.2f} ms"
            + (" and a polarity flip" if al.invert else "")
            + f" on channel {sub} sums {al.improvement_db:+.1f} dB better through {xo:.0f} Hz")


def _tune_worker(max_passes: int = 5) -> None:
    """Measure -> refine -> re-engage -> measure again, until it stops getting better.

    The manual sequence (Verify, then Refine, then re-engage, then Verify again) has existed for a
    while and nobody should have to drive it by hand -- but automating it needs the two things it
    never had: a rule for what counts as better, and permission to throw a pass away. Without them a
    run ships whatever it happened to end on, which is strictly worse than not iterating at all.
    Here the best pass is kept, a regression ends the run, and it stops as soon as the gain drops
    inside what simply re-measuring the same room would move. See `tune.decide`.

    Before the passes, the crossover is aligned. That is the part no per-channel design can do: the
    design measures each speaker ALONE, and what the listener hears through a crossover is the
    acoustic SUM of two of them, which depends on their relative delay and polarity at the seat.
    Mains and sub can each be flat alone and still cancel where they meet -- "I have hard time
    believing a single measure & correction calculation can fix issues optimally".
    """
    import copy
    from . import targets, tune
    from .algorithms import get as _get_algo
    try:
        corrs = getattr(_design_worker, "corrections", {})
        if not corrs:
            U.status = "design a correction first - tuning refines one, it does not invent one"
            return
        if _running() != "corrected":
            U.status = "start corrected playback first, then Auto-tune"
            return
        tfn = targets.target_fn(targets.names()[U.target_sel])
        run = tune.Run()
        best = copy.deepcopy(corrs)
        notes = []

        note = _align_crossover_from_measurement()
        if note:
            notes.append(note)

        for i in range(int(max_passes)):
            if U.meas_cancel:
                notes.append("cancelled")
                break
            U.status = f"auto-tune: measuring pass {i + 1} of {max_passes}..."
            achieved = _measure_corrected()
            # Scored on the SUM where there is one. The filters are refined per channel, because
            # that is what a filter can act on, but whether a pass was an improvement is a question
            # about what came out of the room -- and in the bass, where every driver overlaps, the
            # sum is the only measurement in which they are even visible to each other.
            score = float(U.verify.get("dev_sum") if U.verify.get("dev_sum") is not None
                          else (U.verify.get("dev_target") or float("nan")))
            keep, stop = tune.decide(run, score, int(max_passes))
            if keep:
                best = copy.deepcopy(getattr(_design_worker, "corrections", corrs))
            notes.append(f"pass {i + 1}: {run.passes[-1].note}")
            if stop:
                notes.append(stop)
                break
            # Fold in a damped, seat-weighted fraction of what is left, then re-engage so the next
            # pass measures the filters we just wrote rather than the ones before them.
            U.status = f"auto-tune: refining after pass {i + 1}..."
            refined = _get_algo("refine", U.algo_sel.get("refine") or "erb-bounded", "1").fn(
                corrs, achieved, tfn, max_boost_db=U.max_boost,
                no_boost_mask=getattr(_design_worker, "no_boost_mask", None),
                damping=tune.DAMPING, seat_weighted=True)
            corrs = refined
            _design_worker.corrections = refined
            _camilla_worker("corrected")

        # Whatever happens, what SHIPS is the best pass -- not the last one.
        _design_worker.corrections = best
        _refresh_ba_from_corrections(best)
        U.result = _result_from_ba(U.ba)
        U.refined = True
        U.verified, U.verify = {}, None      # stale: the filters changed under them
        _camilla_worker("corrected")
        U.tune_log = notes
        U.status = ("auto-tune finished - " + (notes[-1] if notes else "nothing to do")
                    + f"; best {run.best_score:.2f} dB from target (pass {run.best_index + 1})"
                    + " - Verify to confirm")
    except Exception as e:
        U.status = f"auto-tune error: {e}"
    finally:
        U.busy = ""


def _refine_worker() -> None:
    """Fold the verification measurement's remaining error back into the filters,
    then re-engage. The closed loop: measure -> correct -> verify -> refine."""
    from .algorithms import get as _get_algo
    from . import targets
    try:
        corrs = getattr(_design_worker, "corrections", {})
        if not corrs or not U.verified:
            U.status = "verify first - refinement needs a measurement through the chain"
            return
        tfn = targets.target_fn(targets.names()[U.target_sel])
        before = U.verify.get("dev_target") if U.verify else None
        # Honour the picker. Selecting refine/off used to still refine, because this
        # called refine_from_measured directly and never looked at the selection.
        _rv = U.algo_sel.get("refine") or "erb-bounded"
        if _rv == "off":
            U.status = ("refinement is set to 'off' in Algorithms - nothing applied "
                        "(select erb-bounded to enable it)")
            return
        refined = _get_algo("refine", _rv, "1").fn(
            corrs, U.verified, tfn, max_boost_db=U.max_boost,
            no_boost_mask=getattr(_design_worker, "no_boost_mask", None))
        _design_worker.corrections = refined
        # refresh the before/after curves so the UI reflects the refined filters
        for ch, c in refined.items():
            if ch in U.ba and c.predicted_db is not None:
                fm, me, _pr, tg = U.ba[ch]
                pr = np.interp(fm, np.asarray(c.freqs, float), np.asarray(c.predicted_db, float))
                U.ba[ch] = (fm, me, smooth_variable_octave(fm, pr, frac_lo=12.0, frac_hi=3.0,
                                                           f_hi=2000.0,
                                                           domain="db").astype(np.float32), tg)
        U.result = _result_from_ba(U.ba)
        U.refined = True
        U.verified = {}                 # stale now: the filters changed under it
        U.verify = None
        U.status = (f"refined from the measurement (was {before:.1f} dB from target) - "
                    "re-engaging, then Verify again to confirm"
                    if before is not None else "refined from the measurement")
        _camilla_worker("corrected")
    except Exception as e:
        U.status = f"refine error: {e}"
    finally:
        U.busy = ""


def _test_worker(channel: int) -> None:
    try:
        # No local device index when the engine is elsewhere -- an index is a position in THIS
        # machine's enumeration, and the appliance put one straight into an aplay command line
        # ("aplay -D 1: Unknown PCM 1"). Its own routing decides where the tone comes out.
        remote = bool((U.remote_host or "").strip())
        dev = "" if remote else U.out_map[U.out_sel]
        err = RT().test_tone(dev, engine_out_channels(U.n_channels), channel, fs=U.fs)
        if err:
            raise RuntimeError(err)
        U.status = f"tested channel {channel}"
    except Exception as e:
        U.status = f"error: {e}"
    finally:
        U.busy = ""


def _apply_volume() -> None:
    """Push the effective master level to CamillaDSP's Main fader (no-op if not
    running - set_volume guards on the WebSocket)."""
    RT().set_volume(_MUTE_DB if U.muted else U.volume)


def _stop_spectrum() -> None:
    if U.spectrum:
        U.spectrum.stop()
        U.spectrum = None


def _camilla_worker(mode: str) -> None:
    try:
        if mode == "stop":
            RT().stop()
            _stop_spectrum()
            U.play_mode = ""                      # deliberate stop - don't resume
            _save_settings()
            U.status = "playback stopped"
            return
        corrs = getattr(_design_worker, "corrections", {})
        if mode == "corrected" and not corrs and U.active_profile:
            try:                                  # highlighted profile isn't loaded yet
                corrs = _apply_profile(U.active_profile)
            except Exception as e:
                U.status = f"could not load profile '{U.active_profile}': {e}"
                return
        # Routing travels WITH the request rather than being read off the playing host, so an
        # unsaved edit plays immediately -- but it must be the routing of the machine that will
        # PLAY. Reading the open tab's sent the Mac's 2.0 to a 2.1 appliance: wrong outputs, no
        # sub, and a config its cards could not run. engine_routing() prefers U.hw exactly when
        # the tab IS the engine's machine, which is the case that wanted "what is on screen".
        _hw_load()
        hw = engine_routing()
        hw = hw if (hw is not None and hw.enabled and hw.valid) else None
        if mode == "corrected" and not corrs:
            # With routing on and nothing following the correction, there is nothing to
            # design -- this is the no-microphone case, and refusing it would make the whole
            # manual path unreachable.
            if hw is not None and not hw.corrected_outputs():
                pass
            else:
                U.status = "design a correction, or select a saved profile first"
                return
        # Capture is the PROGRAM SOURCE on the machine that plays. When that machine is a
        # remote engine (a Pi), its source is its own AirPlay loopback, which the Pi knows and
        # this laptop does not -- so prefer the device the engine tagged as a source rather
        # than a name chosen here that would mean nothing there. Empty string tells the engine
        # to use whatever it was configured with (`remote --capture`), the safest fallback.
        cap = U.in_names[U.pcap_sel] if U.in_names else "BlackHole 2ch"
        if (U.remote_host or "").strip():
            src = next((d for d in U.devices if d.get("source_label")), None)
            # source_device is the ALSA capture string the engine gave us
            # ("plughw:Loopback,1,0"), NOT the PortAudio display name ("Loopback: PCM
            # (hw:2,1)") -- which the engine's Alsa backend cannot open, and which is not the
            # plughw the loopback needs to resample. Empty falls back to `remote --capture`.
            cap = (src.get("source_device") or src.get("name") or "") if src else ""
        out = U.out_names[U.pout_sel] if U.out_names else "MacBook Pro Speakers"
        # Driving a REMOTE engine, the output is a device on THAT host, which this laptop's
        # device list does not contain -- pushing a Mac name ("BlackHole 2ch", "MacBook Pro
        # Speakers") made the Pi's snd_pcm_open fail 'No such file or directory', which stopped
        # playback and left the graphs dark. Empty tells the engine to use its OWN configured
        # output (Routing / --playback / _output()); Routing's stored device still wins below.
        if (U.remote_host or "").strip():
            out = ""
        # Routing owns device selection: when it is engaged, its stored devices win over the
        # fallbacks above. Empty means "use the engine's own configured device", safest for an
        # appliance.
        if hw is not None:
            cap = hw.capture_device or cap
            out = hw.playback_device or out
        from .export import inter_channel_align
        gains, delays = inter_channel_align(corrs, U.fs, U.arrivals or None)
        if U.profile_delays is not None:        # a loaded profile carries its own delays
            delays = U.profile_delays
        from . import loudness as _loud
        loud = (_loud.params(U.loudness_ref)
                if U.loudness else None)
        bass = None
        if U.bass_enabled and U.n_channels >= 3:
            mains = [c for c in range(U.n_channels) if c != U.sub_channel]
            bass = {"crossover_hz": U.crossover, "sub_channel": U.sub_channel,
                    "main_channels": mains, "sub_from": mains,
                    "sub_gain_db": U.sub_gain, "sub_delay_ms": U.sub_delay}
        # LF mode control (mono bass < crossover) - from a fresh design or a profile.
        # The FIRs travel as data, not as the paths save_lf_firs would produce: whichever
        # runtime is playing writes them where its own engine will look.
        lf = None
        lfm = getattr(_design_worker, "lf_modes", None)
        if mode == "corrected" and lfm is not None and not bass:
            lf = {"crossover_hz": lfm["crossover_hz"], "firs": lfm["firs"],
                  "delay_ms": lfm["delay_ms"], "invert": lfm["invert"]}
        from .runtime import Playback
        pb = Playback(
            mode=mode, fs=U.fs, n_channels=hw.outputs if hw else U.n_channels,
            capture=cap, output=out,
            channel_gains=gains, channel_delays=delays, loudness=loud, bass=bass,
            makeup_db=U.makeup, capture_loopback=U.win_loopback, lf=lf,
            firs={ch: (c.fir, c.taps, c.latency_samples) for ch, c in corrs.items()},
            hw=hw.as_dict() if hw else None,
            in_channels=hw.inputs if hw else 2,
            # Name the correction, so the appliance can say what is engaged once this app is
            # closed -- see Playback.profile.
            profile=(U.active_profile or "") if mode == "corrected" else "",
            cap=(getattr(_design_worker, "cap", None) or {}) if mode == "corrected" else {})
        t = RT().start(pb)
        run = t.running
        if run:
            U.play_mode = mode                    # remember for resume-on-launch
            if mode == "corrected" and not U.active_profile:
                _save_autosave_profile(corrs)     # unsaved correction -> survive restart
                U.active_profile = _AUTOSAVE_PROFILE
        _save_settings()
        if run:
            # ADOPT the engine's own level; only assert ours if it has none.
            #
            # CamillaDSP does reset its fader on a fresh spawn, which is what this used to be for --
            # but the APPLIANCE remembers its master level, re-asserts it as its control socket
            # comes up, and has a physical knob on it. Pushing this machine's value after every
            # rebuild overwrote all of that: editing the makeup gain by 1 dB restarted playback and
            # slammed the fader from -10.5 dB to this desktop's stale 0.0, which is what "+1 dB
            # caused a huge boost" actually was. The engine owns the level; see CLAUDE.md.
            _t = _tport()
            _eng_db = getattr(_t, "volume_db", None)
            if _eng_db is not None:
                U.volume = float(_eng_db)         # reflect, do not impose
                _save_settings()
            else:
                _apply_volume()                   # nothing to adopt: our fader is the only one
            # The makeup gain is the other half of the same level, and the appliance persists it
            # too. Reflect it for the same reason and by the same rule -- a desktop restoring its
            # own stale slider would move the level of a room it has just connected to, which is
            # the complaint this whole ownership model exists to answer.
            _eng_mk = getattr(_t, "makeup_db", None)
            if _eng_mk is not None and float(_eng_mk) != float(U.makeup):
                U.makeup = float(_eng_mk)
                _save_settings()
            # Pin the output device's hardware volume to unity so Antinode's master
            # (a digital fader that also drives dynamic loudness) is the single
            # authoritative level control - otherwise a device left at, e.g., 20%
            # silently swallows the output (the menu-bar keys drive BlackHole here).
            from . import coreaudio_vol
            coreaudio_vol.set_output_volume(out, 1.0)
            if not U.headless:                    # the live-spectrum tap is GUI-only
                _stop_spectrum()                  # (re)start the parallel program tap
                # The tap follows the engine that is PLAYING -- which is now the runtime's,
                # so pointing at RT() is finally the correct thing rather than the plausible
                # one. On a Pi the meters read the Pi's audio; locally they read this
                # machine's, as before.
                U.spectrum = RT().spectrum(cap, U.fs)
                if U.spectrum is not None:
                    U.spectrum.start()
        if run and not _cam_error():
            U.status = f"playback: {run}"
        elif run:
            U.status = f"playback: {run} - {_cam_error()}"
        else:
            # Name the log file. "No errors logged" was a real debugging session: the
            # engine's own reason lived in a pipe that was read only on exit and then
            # trimmed to its headline, so a fatal config mismatch surfaced as nothing.
            U.status = (f"playback failed: {_cam_error() or 'no reason reported'}"
                        f"  (engine log: {getattr(CAM, '_logpath', 'n/a')})")
            print(f"[antinode] playback failed: {_cam_error()}", flush=True)
    finally:
        U.busy = ""


def _meters_loop() -> None:
    """Drive the VU meters from the transport snapshot.

    Reads the poller's cached Transport rather than the engine directly, so the meters show
    the Pi's levels when the Pi is playing. The poller sets its own rate: 15 Hz locally,
    4 Hz over the network.
    """
    while True:
        try:
            _start_transport_poller()
            lv = _tport()
            if lv.running or lv.peak_db is not None:
                U.level = _db_to_frac(lv.capture_db if lv.capture_db is not None else -100.0)
                U.play_level = _db_to_frac(lv.peak_db if lv.peak_db is not None else -100.0)
                U.clipped = int(lv.clipped or 0)
            else:
                U.level = U.play_level = 0.0
        except Exception:
            pass
        time.sleep(0.07)


def _diagnose_worker() -> None:
    try:
        from .diagnose import diagnose, room_geometry
        if not U.positions:
            U.status = "capture or load a measurement first (Measure tab)"
            return
        pos = [U.positions[s] for s in sorted(U.positions)]
        U.diag = diagnose(pos, U.groups, U.fs)
        U.room = room_geometry(pos, U.groups, U.fs, listen_m=U.listen_m,
                               arrivals=U.arrivals or None, latency_s=U.latency_s,
                               dist_override=U.dist_override or None)
        U.status = "diagnosis: " + U.diag.summary
    except Exception as e:
        U.status = f"diagnosis error: {e}"
    finally:
        U.busy = ""


def _cards_worker() -> None:
    """Open the instance being configured: its routing config, its devices, and its cards --
    ALL in one background worker.

    One worker on purpose. _bg runs a single background op at a time (it refuses re-entry while
    busy), so splitting the config fetch and the device/card fetch into two _bg calls made them
    fight for that one slot: whichever lost simply did nothing, which is why against the Pi the
    view loaded slowly and the card list never appeared. Fetching all three here, in order,
    means one round of round-trips and no contention.
    """
    try:
        cfg = HW_RT().get_config()
        U.hw, U.hw_note = cfg, ""
    except Exception as e:
        from .hardware import HardwareConfig
        U.hw, U.hw_note = HardwareConfig.stereo(), f"could not read the routing config: {e}"
    # Keep the speaker-setup picker in sync with the config just loaded. U.layout is a separate
    # UI value; a stale one ("2.0" from a past session) sitting next to a freshly loaded 4-channel
    # config is what made Routing warn "2.0 needs 4 output channels" and treat the layout as owning
    # a count it did not. Derive it from the config's actual shape so the two cannot disagree; an
    # unrecognised shape becomes `custom`, where the device defines the count.
    try:
        if (U.hw_host or "").strip() == (U.remote_host or "").strip():
            from . import layouts
            subs = [i for i, s in enumerate(U.hw.strips) if getattr(s, "role", "") == "sub"]
            U.layout = layouts.infer(U.hw.outputs, bool(subs), subs[0] if subs else 2)
            U.n_channels = U.hw.outputs
    except Exception:
        pass
    try:
        # The DEVICE list must come from the instance being configured, not the shared
        # U.devices (which follows the audio engine) -- otherwise configuring "this computer"
        # showed the Pi's devices, because the engine was the Pi.
        U.hw_devices = [d.as_dict() for d in HW_RT().devices()]
    except Exception:
        U.hw_devices = []
    try:
        U.cards = HW_RT().cards()
        err = U.cards.get("error")
        U.cards_msg = f"could not read the cards: {err}" if err else ""
    except Exception as e:
        U.cards, U.cards_msg = None, f"could not read the cards: {e}"


#: How often the Routing tab re-reads the instance it is showing, seconds. Slow on purpose: this
#: is three HTTP round trips against a Pi, and the facts it carries change when a person does
#: something, not continuously. Long enough to cost nothing, short enough that a change made
#: elsewhere appears while you are still looking at the screen.
HW_REFRESH_S = 5.0
_HW_SEEN: dict = {}


def _hw_load(force: bool = False) -> None:
    """Open the instance being configured -- routing config, devices and cards -- OFF the
    render thread, in one worker (_cards_worker).

    Against a remote instance these are HTTP round trips; doing them inline hung the UI every
    time you opened Routing or switched instance. One worker rather than several _bg calls,
    because _bg runs a single op at a time -- two competing calls left one doing nothing, which
    is why the devices and the card list failed to appear. The view shows a "loading" line
    until U.hw arrives.
    """
    if U.busy:
        return
    if U.hw is None or force:
        _HW_SEEN["at"] = time.monotonic()
        _bg(_cards_worker)
        return
    # PERIODIC RE-READ, because the appliance's routing is the appliance's, not this tab's copy of
    # it. Once loaded, this never looked again -- so a change made anywhere else was invisible
    # here indefinitely: another client, a measurement writing its level trims, or a strip switched
    # from `manual` to `corrected` after it was finally measured. Reported as "Routing now still
    # shows SL/SR as uncorrected" when the appliance had had them corrected for some minutes.
    #
    # A READ on the render path, never a write -- the rule this file has a scar about. And skipped
    # while the tab is DIRTY, because re-reading under unsaved edits would throw them away, which
    # is the same disrespect in the other direction.
    if U.hw_dirty:
        return
    now = time.monotonic()
    if "at" not in _HW_SEEN:
        # No timestamp means the routing arrived some way other than through this loader -- a test
        # setting `U.hw` directly, or any caller assigning it. Treat that as JUST LOADED rather
        # than as infinitely stale, or the next frame silently replaces it.
        #
        # Read as stale it was, and the refresh fetched THIS machine's real routing over the top:
        # `test_routing_view_renders_a_default_config` set a stereo config, drew a frame, and
        # counted nine strips instead of four -- 4 inputs and 5 outputs, which is the Mac's own
        # hardware.json. It passed alone and failed in the suite, the signature of a frame that
        # mutates state somebody else owns.
        _HW_SEEN["at"] = now
        return
    if now - float(_HW_SEEN["at"]) >= HW_REFRESH_S:
        _HW_SEEN["at"] = now
        _bg(_cards_worker)


def _hw_apply_worker() -> None:
    try:
        err = HW_RT().put_config(U.hw)
        U.hw_note = err or "routing saved"
        if not err:
            U.hw_dirty = False
    except Exception as e:
        U.hw_note = f"could not save: {e}"


def _discover_worker() -> None:
    """Search the network for playback hosts. On a background thread because the broadcast probe
    waits a full second for stragglers, and a second of frozen window reads as a crash.

    Two phases, so a remembered Pi appears INSTANTLY rather than after that 1 s wait: confirm
    the remembered host first (one ~50 ms HTTP call) and show it, THEN run the full broadcast
    for anything else and merge. On boot the Pi is usable in a blink; the scan for others
    catches up on its own.
    """
    U.hosts_busy = True
    try:
        from .discover import describe, find_agents
        remembered = (U.remote_host or "").strip()
        if remembered and not U.hosts_found:
            host, _, p = remembered.partition(":")
            d = describe(host, int(p) if p.isdigit() else 8080)
            if d:                                 # shown NOW; the broadcast below refines it
                U.hosts_found = [d]
                U.hosts_msg = f"found {d.get('hostname') or d['address']} - already selected"
        found = find_agents(remembered=remembered)
        U.hosts_found = found
        if not found:
            U.hosts_msg = ("nothing found - is 'corrector remote' running on the Pi, and is "
                           "it on this same network? Broadcasts do not cross routers.")
        else:
            # One unambiguous answer is not a choice worth making the user make -- but it must
            # SAY it selected one, or a successful search looks like a failed one.
            if len(found) == 1 and not (U.remote_host or "").strip():
                # Through the setter so it PERSISTS. Setting U.remote_host directly here was
                # why a restart forgot the connection: this is the path a first scan takes,
                # and it saved nothing.
                _set_engine_host(found[0]["address"])
                U.hosts_msg = (f"found {found[0].get('hostname') or found[0]['address']} "
                               f"and selected it")
            elif len(found) == 1:
                same = found[0]["address"] == (U.remote_host or "").strip()
                U.hosts_msg = (f"found {found[0]['address']}"
                               + (" - already selected" if same
                                  else " - click it above to switch"))
            else:
                U.hosts_msg = f"found {len(found)} hosts"
    except Exception as e:
        U.hosts_found = []
        U.hosts_msg = f"search failed: {e}"
    finally:
        U.hosts_busy = False


def _set_engine_host(addr: str) -> None:
    """Point the audio engine at a host (or "" for this computer) and refresh what follows.

    The refresh is a NETWORK round trip -- the new host is asked for its device list -- so it runs
    on a worker. On the render thread it froze the window for as long as the host took to answer,
    and an unreachable `.local` name is the slow case: mDNS has nobody to answer it, so the wait is
    the full resolver timeout, seconds at a time.
    """
    addr = (addr or "").strip()
    if addr == (U.remote_host or "").strip():
        return
    U.remote_host = addr
    if not addr:
        U.mic_on_player = False      # nothing else to put the mic on
    _RT_CACHE.clear()
    U.host_info = None
    _save_settings()
    _bg(_engine_host_worker)


def _engine_host_worker() -> None:
    """After a host change: its devices, its ROUTING, then who it says it is."""
    try:
        U.refresh()
    except Exception:
        pass
    try:
        engine_routing()          # caches it, so render paths have a real answer to draw
    except Exception:
        U.engine_hw = None
    _host_info_worker()


def _host_info_worker() -> None:
    """Ask the engine host what it is and what it can do, for the Connection panel."""
    try:
        i = RT().hello()
        U.host_info = {"reachable": i.reachable, "error": i.error, "hostname": i.hostname,
                       "protocol": i.protocol, "features": sorted(i.features),
                       "version": i.version}
    except Exception as e:
        U.host_info = {"reachable": False, "error": str(e), "features": []}


def _push_worker(name: str) -> None:
    """Send a saved profile to the configured playback host and engage it.

    A transfer between two runtimes rather than a bespoke "push": the laptop's library is
    the source, the Pi is the destination. Written this way, pulling a profile back off the
    Pi is the same call with the arguments swapped.
    """
    U.push_msg = f"sending '{name}'..."
    try:
        from .runtime import LocalRuntime, transfer
        err = transfer(LocalRuntime(cam=CAM), RT(), name, play=True)
        U.push_msg = err if err else f"sent '{name}' - now playing on {U.remote_host}"
        if not err:
            U.profile_cmp = {}             # refresh Mac vs Pi sync badges immediately
    except Exception as e:
        U.push_msg = f"send failed: {e}"


def _profile_compare_worker() -> None:
    """Which profiles this machine has that the appliance does not, by content hash."""
    try:
        from .runtime import LocalRuntime, compare_libraries
        U.profile_cmp = compare_libraries(LocalRuntime(cam=CAM), RT())
        n = sum(1 for st in U.profile_cmp.values() if st in ("a", "differ"))
        U.profile_sync_msg = ("every profile is already on the appliance" if not n
                              else f"{n} profile(s) would be sent")
    except Exception as e:
        U.profile_cmp, U.profile_sync_msg = {}, f"could not compare: {e}"
    finally:
        U.busy = ""


def _profile_sync_worker() -> None:
    """Send them. Additive: nothing on the appliance is removed, whatever the comparison said."""
    try:
        from .runtime import sync_profiles
        host = (U.remote_host or "").strip()
        res = sync_profiles(host, U.profile_cmp or {})
        parts = []
        if res["sent"]:
            parts.append(f"sent {len(res['sent'])}: " + ", ".join(res["sent"][:6])
                         + ("..." if len(res["sent"]) > 6 else ""))
        if res["failed"]:
            parts.append("failed: " + "; ".join(f"{k} ({v})" for k, v in res["failed"].items()))
        if res["only_on_host"]:
            parts.append(f"{len(res['only_on_host'])} left untouched on the appliance")
        U.profile_sync_msg = " - ".join(parts) or "nothing to send"
        _profile_compare_worker()          # refresh, so the panel shows the new state
    except Exception as e:
        U.profile_sync_msg = f"send failed: {e}"
    finally:
        U.busy = ""


def _bt_forget_worker(mac: str) -> None:
    """Unpair a device, then refresh so the list reflects it rather than waiting for a poll."""
    try:
        err = HW_RT().bt_forget(mac)
        U.status = f"could not forget {mac}: {err}" if err else f"forgot {mac}"
    except Exception as e:
        U.status = f"could not forget {mac}: {e}"
    finally:
        try:
            U.bt_state = HW_RT().bluetooth() or {}
        except Exception:
            pass
        U.busy = ""


def _bt_discoverable_worker(on: bool) -> None:
    try:
        err = HW_RT().bt_discoverable(bool(on))
        U.status = (f"could not change pairing: {err}" if err else
                    ("open for pairing" if on else "pairing closed - paired devices still work"))
    except Exception as e:
        U.status = f"could not change pairing: {e}"
    finally:
        try:
            U.bt_state = HW_RT().bluetooth() or {}
        except Exception:
            pass
        U.busy = ""


def _sync_worker() -> None:
    """Drive a full alignment: level check, sweep, solve, then VERIFY by measuring again.

    The flow itself lives in sync.run_alignment (pure, tested against fake measurements); this
    supplies the three pieces of real I/O -- play bursts and listen, play sweeps and listen, write
    delays to the engine -- and reports progress into U for the wizard to draw.
    """
    from .runtime import MeasureParams, measure_split, measure_levels_split
    from . import sync
    try:
        # The ENGINE's routing, always -- the machine that drives the speakers -- regardless of
        # which instance the Routing tab happens to be showing. Taking U.hw meant a desktop viewing
        # its OWN 2-channel config while aligning a 2.1 appliance: the measurement was sized for two
        # outputs, so the sub's send referenced an input that did not exist and its engine refused
        # the config ("Invalid mixer 'route'. Reason: Invalid source channel 2, max is 1").
        # _sync_apply_worker already reads the engine's config for exactly this reason.
        eng = RT()
        cfg = eng.get_config()
        chans = sorted(int(s.out) for s in cfg.strips)
        U.sync_channels = chans
        U.meas_monitor = {"play_frac": 0.0, "in_peak": 0.0}
        U.sync_progress, U.sync_result, U.sync_record = "", None, None
        base = dict(out_device="",          # the player's routing decides; see _do_measure
                    in_device=U.in_map[U.in_sel] if U.in_map else "",
                    n_channels=max(chans) + 1 if chans else 2,
                    groups=sync.groups_for(chans), fs=U.fs,
                    through_engines=True)

        def levels(level_dbfs):
            p = MeasureParams(duration=U.duration, ir_seconds=0.5,
                              excitation_dbfs=level_dbfs, **base)
            # The mic calibration is applied to the LEVEL readings (see measure_levels_split), but
            # deliberately NOT to the timing: the same mic filters every channel identically, and a
            # common filter cannot change the RELATIVE lag between two of them.
            r = measure_levels_split(eng, p, in_device=p.in_device, monitor=U.meas_monitor,
                                     cal=_load_cal(U.cal_path))
            if r.get("error"):
                raise RuntimeError(r["error"])
            return r

        def irs(level_dbfs):
            p = MeasureParams(duration=U.duration, ir_seconds=0.5, arrivals=True,
                              excitation_dbfs=level_dbfs, **base)
            res = measure_split(eng, p, in_device=p.in_device, monitor=U.meas_monitor)
            if not res.ok:
                raise RuntimeError(res.error or "the measurement produced nothing")
            # measure_split keys by GROUP; one output per group (sync.groups_for), so map back.
            return {int(chans[gi]): ir for gi, ir in sorted(res.irs.items())
                    if gi < len(chans)}

        def apply_delays(d):
            c = eng.get_config()
            sync.apply_to_config(c, d)
            err = eng.put_config(c)
            if err:
                raise RuntimeError(f"could not write the delays: {err}")

        def progress(step, msg=""):
            U.sync_step_name = step
            U.sync_progress = msg
            U.meas_monitor["play_frac"] = 0.0

        rec = sync.run_alignment(cfg.strips, U.fs, levels, irs, apply_delays,
                                 progress=progress, card_gains=_card_gains(eng, cfg),
                                 set_card_gain=eng.set_card_gain,
                                 max_dbfs=U.probe_max_dbfs)
        U.sync_record = rec
        U.sync_result = rec.get("solve")
        U.sync_msg = rec.get("message", "")
        U.sync_step = 3
        if rec.get("ok"):
            _save_alignment(rec)
            U.alignment = _load_alignment()
    except Exception as e:
        U.sync_msg = f"alignment failed: {e}"
        U.sync_step = 3


def _sync_apply_worker() -> None:
    """Write the measured delays into the host's routing and apply them."""
    from . import sync
    try:
        # Always the ENGINE host -- the machine that plays -- regardless of which instance
        # Routing happens to be showing. Read its own stored config fresh so the delays land
        # in the config that is actually driving the speakers.
        eng = RT()
        cfg = eng.get_config()
        n = sync.apply_to_config(cfg, U.sync_result["delays_ms"])
        err = eng.put_config(cfg)
        if err:
            U.sync_msg = f"could not apply: {err}"
        else:
            U.sync_msg = f"applied {n} delay(s) to {U.remote_host}"
            if U.hw is not None and (U.hw_host or "").strip() == (U.remote_host or "").strip():
                U.hw = cfg          # reflect it if we are also viewing that instance
    except Exception as e:
        U.sync_msg = f"could not apply: {e}"


def _lab_build(perm: dict) -> dict:
    """Design ONE candidate and score it. Returns the cache entry.

    Drives the real design worker with the real settings, exactly as the old
    run-everything suite did, so what is measured is what you would get by setting those
    controls by hand. The difference is that it is one combination at a time and the
    result stays in memory instead of being written to disk as a profile you did not ask
    for.
    """
    from . import targets
    from . import metrics as M
    saved = {k: getattr(U, k) for k in ("realization", "pair_match", "modal_enabled",
                                        "algo_sel", "excess_fdw", "target_sel")}
    try:
        U.realization = perm.get("realization", "fir")
        U.pair_match = bool(perm.get("pair_match", True))
        U.modal_enabled = bool(perm.get("modal_enabled", True))
        U.algo_sel = dict(saved["algo_sel"] or {})
        U.excess_fdw = perm.get("excess_fdw", saved["excess_fdw"])
        if perm.get("target") in targets.names():
            U.target_sel = targets.names().index(perm["target"])
        inv = perm.get("inversion", "")
        if inv:
            U.algo_sel["inversion"] = inv
        else:
            U.algo_sel.pop("inversion", None)
        for k in ("source_domain", "refine"):
            if k in perm:
                U.algo_sel[k] = perm[k]
            else:
                U.algo_sel.pop(k, None)
        _design_worker()
        corrs = getattr(_design_worker, "corrections", {})
        if not corrs:
            return {"perm": perm, "error": U.status or "design produced nothing"}
        tfn = targets.target_fn(targets_name())
        irs_by_ch = {}
        for ch in sorted(corrs):
            gi = next((i for i, g in enumerate(U.groups) if g == [ch]), None)
            if gi is None:
                continue
            got = [U.positions[t][gi] for t in sorted(U.positions) if gi in U.positions[t]]
            if got:
                irs_by_ch[ch] = got
        met = M.evaluate(corrs, tfn, irs_by_ch=irs_by_ch or None, fs=U.fs)
        met["name"] = _suite_name(perm)
        met["latency_ms"] = round(max(c.latency_samples for c in corrs.values())
                                  / U.fs * 1e3, 1)
        met["taps"] = max(c.taps for c in corrs.values())
        par = getattr(next(iter(corrs.values())), "parallel", None)
        met["sections"] = int(par.info["n_poles"]) if par is not None else 0
        return {"perm": perm, "met": met, "corrs": corrs,
                "lf_modes": getattr(_design_worker, "lf_modes", None),
                "design": _design_settings(), "result": U.result}
    finally:
        for k, v in saved.items():
            setattr(U, k, v)


def _lab_build_worker(perms: list) -> None:
    """Build the candidates that are not cached yet."""
    try:
        todo = [p for p in perms if _lab_key(p) not in U.lab]
        if not todo:
            U.status = "every combination is already built"
            return
        for i, perm in enumerate(todo):
            name = _lab_key(perm)
            U.progress = (f"building {i + 1}/{len(todo)}: {name}", (i + 0.5) / len(todo))
            U.lab[name] = _lab_build(perm)
        ok = sum(1 for p in todo if "error" not in U.lab[_lab_key(p)])
        U.status = f"built {ok}/{len(todo)} combination(s) - nothing saved yet"
    except Exception as e:
        U.status = f"lab error: {e}"
    finally:
        U.busy = ""
        U.progress = None


def _lab_play_worker(name: str) -> None:
    """Engage a cached candidate without saving it as a profile."""
    try:
        entry = U.lab.get(name) or {}
        corrs = entry.get("corrs")
        if not corrs:
            U.status = f"'{name}' is not built yet"
            return
        _design_worker.corrections = corrs
        _design_worker.lf_modes = entry.get("lf_modes")
        _restore_design_settings({"design": entry.get("design") or {}})
        U.result = entry.get("result") or U.result
        U.active_profile = ""            # a candidate, not a saved profile
        U.lab_playing = name
        _camilla_worker("corrected")
    except Exception as e:
        U.status = f"could not play '{name}': {e}"
    finally:
        U.busy = ""


def _lab_save_worker(name: str) -> None:
    """Persist one cached candidate as a normal profile."""
    from . import store
    from .export import inter_channel_align
    try:
        entry = U.lab.get(name) or {}
        corrs = entry.get("corrs")
        if not corrs:
            U.status = f"'{name}' is not built yet"
            return
        gains, delays = inter_channel_align(corrs, U.fs, U.arrivals or None)
        pname = f"lab: {(entry.get('met') or {}).get('name') or name}"
        meta = {"target": targets_name(),
                "n_channels": U.n_channels, "delays": delays,
                "design": entry.get("design") or _design_settings(),
                "code": _code_stamp(), "recipe": _recipe_summary(), **_source_ref(),
                "loudness": U.loudness, "loudness_ref": U.loudness_ref,
                "result": entry.get("result"),
                "realization": (entry.get("design") or {}).get("realization", "fir"),
                "lab": perm_repr(entry.get("perm") or {})}
        store.save_profile(pname, corrs, meta, lf_modes=entry.get("lf_modes"))
        entry["saved"] = store.safe_name(pname)
        _refresh_store()
        U.status = f"saved '{pname}'"
    except Exception as e:
        U.status = f"could not save '{name}': {e}"
    finally:
        U.busy = ""

