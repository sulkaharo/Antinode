"""Pure DSP & calibration orchestration pipeline (UI- and HTTP-agnostic).

Single owner for the multi-stage workflows that previously lived duplicated
inside UI adapters (`web_app.py` and `gui_workers.py`):

* `design_profile`: CAP modal decay analysis -> multicore per-channel design
  (Fixed-Pole Parallel 0 ms or Mixed-Phase FIR) -> L/R, surround & L-C-R timbre
  matching -> ITD & crossover phase alignment -> inter-channel delays/trims.
* `score_verification`: score a corrected verification sweep (per speaker plus
  full-system acoustic sum) against target and predicted response.
* `refine_profile`: damped, seat-weighted closed-loop residual refinement.
* `analyze_sweep_recording`: trigger alignment, clock-drift compensation, IR
  extraction, and schedule-start subtraction.
* `analyze_level_recording`: burst-train alignment, noise-floor subtraction,
  +6 dB SNR ladder decision, and role-separated level-match trims.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing as _mp
import os
import time
from typing import Any, Callable

import numpy as np

from . import targets as _targets
from .analyze import smooth_erb
from .design import default_target, design_channel


ProgressFn = Callable[[float, str, str], None]


def build_before_after(corrs: dict, tgt_fn, role_by_ch: dict | None = None) -> dict | None:
    """Build averaged Before / Predicted / Target response curves on a 220-point log grid."""
    roles = role_by_ch or {}
    grid = np.geomspace(20.0, 20000.0, 220)
    before_mags, after_mags = [], []
    plot_chans = [ch for ch in corrs if roles.get(ch) != "sub"] or list(corrs)
    for ch in plot_chans:
        c = corrs[ch]
        if getattr(c, "freqs", None) is not None:
            if getattr(c, "measured_db", None) is not None:
                before_mags.append(np.interp(grid, c.freqs, c.measured_db))
            if getattr(c, "predicted_db", None) is not None:
                after_mags.append(np.interp(grid, c.freqs, c.predicted_db))
    tgt_db = np.asarray(tgt_fn(grid), float)
    if not (before_mags and after_mags):
        return None
    b_avg = smooth_erb(grid, np.mean(before_mags, axis=0), "db")
    a_avg = smooth_erb(grid, np.mean(after_mags, axis=0), "db")
    return {
        "f": [round(float(x), 1) for x in grid],
        "before": [round(float(x), 2) for x in b_avg],
        "after": [round(float(x), 2) for x in a_avg],
        "target": [round(float(x), 2) for x in tgt_db],
    }


def _init_design_worker() -> None:
    """Keep BLAS single-threaded per worker and move heavy math off Linux audio cores (2-3)."""
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
    if hasattr(os, "sched_setaffinity") and (os.cpu_count() or 0) >= 4:
        try:
            os.sched_setaffinity(0, {0, 1})
        except OSError:
            pass


def _design_channel_worker(args: tuple) -> tuple[int, Any]:
    """Top-level picklable worker for per-channel Parallel or FIR design."""
    (
        ch, irs, fs, target_name, taps, cal_path, max_boost_db,
        mode_freqs, t60_hint, sos, mask, strength, realization,
    ) = args
    tgt_fn = _targets.target_fn(target_name) if target_name in _targets.TARGETS else default_target
    cal = None
    if cal_path and os.path.isfile(cal_path):
        try:
            from .calibration import load_umik
            cal = load_umik(cal_path)
        except Exception:
            cal = None
    if realization in ("parallel", "parallel-phase"):
        from .parallel import design_channel_parallel
        return ch, design_channel_parallel(
            irs, fs, target_fn=tgt_fn, taps=taps, cal=cal,
            max_boost_db=max_boost_db, protect_f=35.0,
            mode_freqs=mode_freqs, t60_hint=t60_hint,
            prefilter_sos=sos,
            no_boost_mask=mask,
            strength=strength,
        )
    return ch, design_channel(
        irs, fs, taps=taps, cal=cal, target_fn=tgt_fn,
        max_boost_db=max_boost_db, strength=strength,
        prefilter_sos=sos,
        no_boost_mask=mask,
    )


def design_profile(
    positions: list,
    groups: list,
    arrivals: dict | None,
    fs: int,
    *,
    cal_path: str = "",
    target_name: str = "Vocal clarity",
    strength: float = 1.0,
    max_boost_db: float = 6.0,
    realization: str = "parallel",
    role_by_ch: dict[int, str] | None = None,
    name_by_ch: dict[int, str] | None = None,
    crossover_hz_by_ch: dict[int, float] | None = None,
    lf_mode_control: bool = False,
    lf_xo_hz: float = 120.0,
    taps: int = 16384,
    on_progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """Run the full 5-stage room-correction design pipeline.

    Returns a dict with:
      corrs, delays, gains, cap_by_ch, mask_by_ch, lf_modes, lf_report,
      before_after, target_name, fs, n_positions, elapsed_s.
    """
    t0 = time.monotonic()

    def _tick(pct: float, stage: str, msg: str) -> None:
        if on_progress is not None:
            on_progress(round(float(pct), 3), stage, msg)

    roles = dict(role_by_ch or {})
    names = dict(name_by_ch or {})
    xo_map = dict(crossover_hz_by_ch or {})
    tgt_fn = _targets.target_fn(target_name) if target_name in _targets.TARGETS else default_target

    # 1. Optional microphone calibration
    cal = None
    if cal_path and os.path.isfile(cal_path):
        try:
            from .calibration import load_umik
            cal = load_umik(cal_path)
        except Exception:
            cal = None

    # Map group index -> logical channel id and gather per-channel IR lists
    ch_to_irs: dict[int, list] = {}
    for gi, g in enumerate(groups):
        ch = int(g[0]) if isinstance(g, (list, tuple)) and g else int(gi)
        irs = [pos[gi] for pos in positions if gi in pos and pos[gi] is not None]
        if irs:
            ch_to_irs[ch] = irs
    chans = sorted(ch_to_irs)

    # 2. Common-pole modal decay control (CAP biquads) + optional multi-source LF mode nulling
    cap_by_ch: dict[int, list] = {}
    mask_by_ch: dict[int, Any] = {}
    cap_sos_by_ch: dict[int, Any] = {}
    mode_freqs = None
    t60_hint = 0.45
    lf_modes: dict[str, Any] | None = None
    lf_report: dict[str, Any] | None = None
    try:
        from .modal import cap_no_boost_mask, cap_sections, cap_sos, estimate_common_poles
        _tick(0.10, "cap", "Analysing room modes (CAP)...")
        modes = estimate_common_poles(ch_to_irs, fs)
        if modes:
            mode_freqs = [m.f_hz for m in modes]
            t60_hint = max(float(np.median([m.t60_s for m in modes])), 0.15)
            # Optional multi-source LF spatial mode nulling (modenull): runs BEFORE CAP so modes
            # nulled spatially are not double-corrected by per-channel CAP decay sections.
            cap_modes = list(modes)
            if lf_mode_control:
                try:
                    from .modenull import design_mode_null_lf
                    _tick(0.12, "lf_modes", "Designing spatial LF mode nulling...")
                    # LF-capable sources: L, R, plus any subwoofer channels present in capture
                    lf_srcs = [c for c in chans if c in (0, 1) or roles.get(c) == "sub"]
                    pos_irs = []
                    for pos in positions:
                        row = {}
                        for gi, g in enumerate(groups):
                            ch = int(g[0]) if isinstance(g, (list, tuple)) and g else int(gi)
                            if ch in lf_srcs and gi in pos and pos[gi] is not None:
                                row[ch] = pos[gi]
                        if len(row) == len(lf_srcs):
                            pos_irs.append(row)
                    if len(lf_srcs) >= 2 and pos_irs:
                        nulls = design_mode_null_lf(
                            pos_irs, modes, fs,
                            sources=tuple(lf_srcs),
                            f_xo=float(lf_xo_hz),
                            max_boost_db=float(max_boost_db),
                        )
                        if nulls is not None:
                            lf_modes = {
                                "crossover_hz": float(nulls.f_xo),
                                "fs": int(nulls.fs),
                                "delay_ms": round(float(nulls.latency_samples) * 1000.0 / float(nulls.fs), 3),
                                "invert": False,
                                "firs": nulls.firs,
                            }
                            lf_report = dict(nulls.report)
                            lf_report["effort_db"] = round(float(nulls.effort_db), 1)
                            lf_report["sources"] = list(lf_srcs)
                            admitted = set(nulls.admitted_hz or ())
                            cap_modes = [
                                m for m in modes
                                if not any(abs(m.f_hz - af) <= 2.5 for af in admitted)
                            ]
                        else:
                            lf_report = {
                                "n_nullable": 0,
                                "n_total": len(modes),
                                "sources": list(lf_srcs),
                                "note": (
                                    f"No modes confidently nullable from {len(lf_srcs)} source(s) "
                                    "(expected with 2 symmetric mains; 2+ subs or mains + sub give more freedom)."
                                ),
                            }
                    else:
                        lf_report = {
                            "n_nullable": 0,
                            "n_total": len(modes),
                            "note": "Need at least 2 LF-capable sources measured to compute spatial mode nulling.",
                        }
                except Exception as e:
                    lf_report = {"n_nullable": 0, "note": f"Spatial LF skipped: {e}"}
            for ch in chans:
                secs = cap_sections(cap_modes, ch, fs) if cap_modes else []
                if secs:
                    cap_by_ch[ch] = secs
                    cap_sos_by_ch[ch] = cap_sos(secs)
                    mask_by_ch[ch] = cap_no_boost_mask(secs, fs, 1 << 16)
        elif lf_mode_control:
            lf_report = {
                "n_nullable": 0,
                "n_total": 0,
                "note": "No prominent room modes detected for spatial LF nulling.",
            }
    except Exception:
        cap_by_ch, mask_by_ch, cap_sos_by_ch = {}, {}, {}

    # 3. Per-channel design across dedicated worker processes (no GIL, no BLAS oversubscription,
    #    and off the Pi's real-time audio cores 2-3).
    corrs: dict[int, Any] = {}
    n_ch = len(chans)
    _tick(0.15, "channels", f"Designing {n_ch} channels...")

    tasks = [
        (
            ch, ch_to_irs[ch], fs, target_name, taps, cal_path, max_boost_db,
            mode_freqs, t60_hint, cap_sos_by_ch.get(ch), mask_by_ch.get(ch),
            strength, realization,
        )
        for ch in chans
    ]

    done_ch = 0
    if n_ch <= 2:
        for task in tasks:
            ch, c = _design_channel_worker(task)
            corrs[ch] = c
            done_ch += 1
            lbl = names.get(ch) or f"Ch {ch + 1}"
            _tick(0.15 + 0.65 * (done_ch / max(1, n_ch)), "channels", f"Designed {lbl} ({done_ch}/{n_ch})...")
    else:
        # On 4-core Pi with cores 2-3 reserved for real-time audio, 2 workers on cores 0-1
        # avoids both audio contention and BLAS oversubscription.
        n_cpus = os.cpu_count() or 2
        workers = 2 if (hasattr(os, "sched_setaffinity") and n_cpus == 4) else min(n_cpus, n_ch, 4)
        prev_blas = os.environ.get("OPENBLAS_NUM_THREADS")
        os.environ["OPENBLAS_NUM_THREADS"] = "1"
        try:
            ctx = _mp.get_context("spawn")
            with ProcessPoolExecutor(max_workers=workers, mp_context=ctx, initializer=_init_design_worker) as pool:
                futs = [pool.submit(_design_channel_worker, t) for t in tasks]
                for fut in as_completed(futs):
                    ch, c = fut.result()
                    corrs[ch] = c
                    done_ch += 1
                    lbl = names.get(ch) or f"Ch {ch + 1}"
                    _tick(
                        0.15 + 0.65 * (done_ch / max(1, n_ch)),
                        "channels",
                        f"Designed {lbl} ({done_ch}/{n_ch})...",
                    )
        finally:
            if prev_blas is None:
                os.environ.pop("OPENBLAS_NUM_THREADS", None)
            else:
                os.environ["OPENBLAS_NUM_THREADS"] = prev_blas
    corrs = {ch: corrs[ch] for ch in sorted(corrs)}

    # 4. Multichannel coherence: symmetric pairs, L-C-R matching, ITD & crossover phase
    _tick(0.84, "coherence", "Matching pairs, L-C-R & crossover phase...")
    from .export import inter_channel_align
    try:
        from .design import (
            align_crossover_phase, align_interaural_phase,
            match_channel_group, match_channel_pair,
        )
        if {0, 1} <= set(corrs):
            corrs = match_channel_pair(
                corrs, left=0, right=1, max_boost_db=max_boost_db,
                no_boost_mask=mask_by_ch or None,
            )
            c_ch = next(
                (ch for ch in corrs if ch not in (0, 1)
                 and roles.get(ch) != "sub"
                 and names.get(ch) in ("C", "FC", "CENTER", "CENTRE")),
                None,
            )
            if c_ch is not None:
                corrs = match_channel_group(
                    corrs, (0, 1, c_ch), f_lo=80.0, max_boost_db=max_boost_db,
                    no_boost_mask=mask_by_ch or None,
                )
            for pair_names in (("RL", "RR"), ("SL", "SR")):
                l_ch = next((ch for ch in corrs if names.get(ch) == pair_names[0]), None)
                r_ch = next((ch for ch in corrs if names.get(ch) == pair_names[1]), None)
                if l_ch is not None and r_ch is not None:
                    corrs = match_channel_pair(
                        corrs, left=l_ch, right=r_ch, max_boost_db=max_boost_db,
                        no_boost_mask=mask_by_ch or None,
                    )
            corrs = align_interaural_phase(corrs, left=0, right=1, max_latency_ms=2.0)
        sub_ch = next((ch for ch in corrs if roles.get(ch) == "sub"), None)
        if sub_ch is not None and {0, 1} <= set(ch_to_irs):
            _, dlys0 = inter_channel_align(corrs, fs, arrivals or None, roles=roles)
            xo_hz = float(xo_map.get(sub_ch, 80.0))
            corrs = align_crossover_phase(
                corrs, main_channels=(0, 1), sub_channel=sub_ch,
                irs_by_ch=ch_to_irs, fs=fs, crossover_hz=xo_hz,
                delays_ms=dlys0, max_latency_ms=2.0,
            )
    except Exception:
        pass

    # 5. Inter-channel level trims, arrival delays, and acoustic crossover alignment
    gains, delays = inter_channel_align(corrs, fs, arrivals or None, roles=roles)
    xo_align_info = None
    sub_ch = next((ch for ch in corrs if roles.get(ch) == "sub"), None)
    if sub_ch is not None and {0, 1} <= set(ch_to_irs) and sub_ch in ch_to_irs:
        try:
            from dataclasses import replace as _replace
            from .tune import align_crossover
            n_min = min(len(ch_to_irs[0][0]), len(ch_to_irs[1][0]), len(ch_to_irs[sub_ch][0]))
            ir_main = 0.5 * (np.asarray(ch_to_irs[0][0][:n_min], float) + np.asarray(ch_to_irs[1][0][:n_min], float))
            ir_sub = np.asarray(ch_to_irs[sub_ch][0][:n_min], float)
            xo_hz = float(xo_map.get(sub_ch, 80.0))
            al = align_crossover(ir_main, ir_sub, fs, xo_hz, search_ms=8.0, step_ms=0.1)
            if al.improvement_db > 0.3:
                delays = dict(delays or {})
                delays[sub_ch] = float(delays.get(sub_ch, 0.0)) + float(al.delay_ms)
                min_d = min(delays.values()) if delays else 0.0
                if min_d < 0.0:
                    delays = {k: round(float(v - min_d), 3) for k, v in delays.items()}
                if al.invert:
                    corrs[sub_ch] = _replace(corrs[sub_ch], fir=-np.asarray(corrs[sub_ch].fir, float))
                xo_align_info = {
                    "delay_ms": round(float(al.delay_ms), 2),
                    "invert": bool(al.invert),
                    "improvement_db": round(float(al.improvement_db), 2),
                }
        except Exception:
            pass

    ba = build_before_after(corrs, tgt_fn, roles)

    return {
        "corrs": corrs,
        "gains": gains,
        "delays": delays,
        "crossover_align": xo_align_info,
        "cap_by_ch": cap_by_ch,
        "mask_by_ch": mask_by_ch,
        "lf_modes": lf_modes,
        "lf_report": lf_report,
        "before_after": ba,
        "target_name": target_name,
        "fs": int(fs),
        "n_positions": len(positions),
        "elapsed_s": round(time.monotonic() - t0, 1),
    }


def score_verification(
    irs: dict,
    groups: list,
    fs: int,
    *,
    cal_path: str = "",
    target_name: str = "Vocal clarity",
    role_by_ch: dict[int, str] | None = None,
    highpass_hz_by_ch: dict[int, float] | None = None,
    predicted_corrs: dict | None = None,
    prev_best_dev: float | None = None,
) -> dict[str, Any]:
    """Score a corrected re-measurement against the target and optional predicted response."""
    from .analyze import reference_level, smooth_variable_octave
    from .design import spatial_stats
    from .tune import CONVERGED_DB, REGRESSED_DB, deviation_db

    roles = role_by_ch or {}
    hp_map = highpass_hz_by_ch or {}
    corrs = predicted_corrs or {}
    tgt_fn = _targets.target_fn(target_name) if target_name in _targets.TARGETS else default_target
    cal = None
    if cal_path and os.path.isfile(cal_path):
        try:
            from .calibration import load_umik
            cal = load_umik(cal_path)
        except Exception:
            cal = None

    nfft = 1 << 16
    grid = np.geomspace(20.0, 20000.0, 220)
    probe_bands = (30, 50, 80, 120, 200, 400, 800, 1500, 3000, 6000, 10000, 15000)

    def _band_sample(freqs_arr: np.ndarray, db_arr: np.ndarray) -> dict[str, float]:
        return {
            str(b): round(float(db_arr[int(np.argmin(np.abs(freqs_arr - b)))]), 2)
            for b in probe_bands
        }

    achieved_by_ch: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    per_channel: dict[str, dict[str, Any]] = {}
    devs, resid = [], []
    sum_curve = None
    sum_dev = None
    sum_bands = None
    sub_band_err_db = None

    for gi, ir in irs.items():
        if gi >= len(groups) or ir is None:
            continue
        g = groups[gi]
        is_sum = len(g) > 1
        ir_arr = np.asarray(ir, float)
        ir_peak_db = round(float(20.0 * np.log10(max(float(np.max(np.abs(ir_arr))) if ir_arr.size else 0.0, 1e-12))), 1)
        f, db, _ = spatial_stats([ir], fs, nfft)
        if cal is not None:
            db = cal.correct_magnitude_db(f, db)
        ref_db = float(reference_level(f, db))
        db = db - ref_db
        m = f > 0
        fm = f[m]
        db_s = smooth_variable_octave(fm, db[m], frac_lo=12.0, frac_hi=3.0, f_hi=2000.0, domain="db")
        if is_sum:
            sum_dev = round(float(deviation_db(fm, db_s, tgt_fn, band=(30.0, 16000.0))), 2)
            sum_curve = smooth_erb(grid, np.interp(grid, fm, db_s), "db")
            sum_bands = _band_sample(grid, sum_curve)
            # Signed bass balance (30-80 Hz) relative to target, level-aligned in 200-2000 Hz
            tgt_grid = np.asarray(tgt_fn(grid), float)
            err_grid = sum_curve - tgt_grid
            mid_g = (grid >= 200.0) & (grid <= 2000.0)
            if mid_g.any():
                err_grid = err_grid - float(np.median(err_grid[mid_g]))
            sub_g = (grid >= 30.0) & (grid <= 80.0)
            if sub_g.any():
                sub_band_err_db = round(float(np.mean(err_grid[sub_g])), 2)
            continue
        ch = int(g[0])
        achieved_by_ch[ch] = (fm, db_s)
        hp_hz = float(hp_map.get(ch, 0.0))
        score_lo = max(40.0, hp_hz * 1.25) if hp_hz > 0 else 40.0
        ch_dev = round(float(deviation_db(fm, db_s, tgt_fn, band=(score_lo, 16000.0))), 2)
        if roles.get(ch) != "sub":
            devs.append(ch_dev)
        ch_resid = None
        if ch in corrs and getattr(corrs[ch], "predicted_db", None) is not None:
            cf = np.asarray(corrs[ch].freqs, float)
            pred = np.interp(fm, cf, np.asarray(corrs[ch].predicted_db, float))
            r = smooth_erb(fm, db_s - pred, "db")
            mid = (fm >= 200) & (fm <= 2000)
            if mid.any():
                r = r - np.median(r[mid])
            mb = (fm >= score_lo) & (fm <= 16000)
            if mb.any():
                ch_resid = round(float(np.sqrt(np.mean(r[mb] ** 2))), 2)
                resid.append(ch_resid)
        per_channel[str(ch)] = {
            "role": roles.get(ch, "main"),
            "ir_peak_db": ir_peak_db,
            "ref_db": round(ref_db, 2),
            "dev_target": ch_dev,
            "residual": ch_resid,
            "bands": _band_sample(fm, db_s),
        }

    dev_target = round(float(np.mean(devs)), 2) if devs else None
    residual = round(float(np.mean(resid)), 2) if resid else None

    plot_chans = [ch for ch in achieved_by_ch if roles.get(ch) != "sub"] or list(achieved_by_ch)
    ach_avg = None
    if plot_chans:
        stacked = [np.interp(grid, achieved_by_ch[ch][0], achieved_by_ch[ch][1]) for ch in plot_chans]
        ach_avg = smooth_erb(grid, np.mean(stacked, axis=0), "db")

    # Composite Full System curve: Acoustic Sum below 110 Hz (real coherent sub + mains handover)
    # smoothly crossfaded into Mains Average above 160 Hz (avoids artificial 7-speaker mono
    # comb-filtering at short wavelengths while preserving the real 30-120 Hz bass response).
    full_curve = sum_curve
    if sum_curve is not None and ach_avg is not None:
        lo_x, hi_x = 110.0, 160.0
        t = np.clip((np.log(grid) - np.log(lo_x)) / (np.log(hi_x) - np.log(lo_x)), 0.0, 1.0)
        w_sum = 0.5 * (1.0 + np.cos(np.pi * t))
        full_curve = w_sum * sum_curve + (1.0 - w_sum) * ach_avg
        sum_dev = round(float(deviation_db(grid, full_curve, tgt_fn, band=(30.0, 16000.0))), 2)
        sum_bands = _band_sample(grid, full_curve)

    verdict = "verified"
    if dev_target is not None and prev_best_dev is not None:
        delta = prev_best_dev - dev_target
        if delta >= CONVERGED_DB:
            verdict = "improved"
        elif delta < -REGRESSED_DB:
            verdict = "regressed"
        else:
            verdict = "converged"

    return {
        "achieved": achieved_by_ch,
        "dev_target": dev_target,
        "dev_sum": sum_dev,
        "sub_band_err_db": sub_band_err_db,
        "residual": residual,
        "verdict": verdict,
        "cal_loaded": cal is not None,
        "per_channel": per_channel,
        "sum_bands": sum_bands,
        "avg_bands": _band_sample(grid, ach_avg) if ach_avg is not None else None,
        "curve": {
            "f": [round(float(x), 1) for x in grid],
            "achieved": [round(float(x), 2) for x in ach_avg] if ach_avg is not None else None,
            "sum": [round(float(x), 2) for x in full_curve] if full_curve is not None else None,
        },
    }


def refine_profile(
    corrs: dict,
    achieved: dict,
    *,
    target_name: str = "Vocal clarity",
    max_boost_db: float = 6.0,
    no_boost_mask: dict | None = None,
    damping: float | None = None,
    n_positions: int = 1,
    role_by_ch: dict[int, str] | None = None,
    name_by_ch: dict[int, str] | None = None,
    sub_band_err_db: float | None = None,
) -> tuple[dict, dict | None, list[dict[str, Any]]]:
    """Fold a measured verification residual back into `corrs` with damping and seat weighting.

    Also automatically trims the subwoofer filter level from the full-system Acoustic Sum's
    30-80 Hz balance (`sub_band_err_db`), bounded by available sub filter headroom.

    Returns (refined_corrs, before_after, changes) where `changes` lists the per-channel
    magnitude delta (RMS and max dB) actually applied by this refinement pass.
    """
    from dataclasses import replace as _replace
    from .design import refine_from_measured
    from .tune import DAMPING

    damp = float(DAMPING if damping is None else damping)
    roles = role_by_ch or {}
    tgt_fn = _targets.target_fn(target_name) if target_name in _targets.TARGETS else default_target
    # Refine non-sub channels with per-channel residual; sub level is integrated against Acoustic Sum
    main_achieved = {ch: v for ch, v in achieved.items() if roles.get(ch) != "sub"}
    refined = refine_from_measured(
        corrs,
        main_achieved if main_achieved else achieved,
        tgt_fn,
        max_trim_db=3.0,
        max_boost_db=float(max_boost_db),
        no_boost_mask=no_boost_mask or None,
        damping=damp,
        seat_weighted=int(n_positions) > 1,
    )

    # Automatic subwoofer-to-mains bass balance from Acoustic Sum (30-80 Hz)
    sub_ch = next((ch for ch in refined if roles.get(ch) == "sub"), None)
    if sub_ch is not None and sub_band_err_db is not None and abs(float(sub_band_err_db)) > 0.35:
        c_sub = refined[sub_ch]
        fir = np.asarray(c_sub.fir, float)
        nfft = 1 << 16
        H_sub = 20.0 * np.log10(np.abs(np.fft.rfft(fir, nfft)) + 1e-12)
        f_sub = np.fft.rfftfreq(nfft, 1.0 / float(c_sub.fs))
        pb = (f_sub >= 25.0) & (f_sub <= 100.0)
        peak_sub_db = float(np.max(H_sub[pb])) if pb.any() else 0.0
        headroom = float(max_boost_db) - peak_sub_db
        want_trim = float(np.clip(-float(sub_band_err_db) * damp, -3.5, 3.5))
        applied_trim = min(want_trim, max(0.0, headroom)) if want_trim > 0 else want_trim
        if abs(applied_trim) > 0.15:
            scale = 10.0 ** (applied_trim / 20.0)
            new_fir = fir * scale
            pred = (
                np.asarray(c_sub.predicted_db, float) + applied_trim
                if getattr(c_sub, "predicted_db", None) is not None
                else None
            )
            refined[sub_ch] = _replace(c_sub, fir=new_fir, predicted_db=pred)

    names = name_by_ch or {}
    changes: list[dict[str, Any]] = []
    for ch in sorted(refined):
        old_c = corrs.get(ch)
        new_c = refined[ch]
        if (
            old_c is not None
            and getattr(old_c, "predicted_db", None) is not None
            and getattr(new_c, "predicted_db", None) is not None
        ):
            f = np.asarray(new_c.freqs, float)
            diff = np.asarray(new_c.predicted_db, float) - np.asarray(old_c.predicted_db, float)
            lo = 25.0 if roles.get(ch) == "sub" else 40.0
            hi = 120.0 if roles.get(ch) == "sub" else 16000.0
            band = (f >= lo) & (f <= hi) & np.isfinite(diff)
            if band.any():
                d = diff[band]
                changes.append({
                    "out": int(ch),
                    "name": names.get(ch) or f"Ch {ch + 1}",
                    "rms_db": round(float(np.sqrt(np.mean(d ** 2))), 2),
                    "max_db": round(float(np.max(np.abs(d))), 2),
                })
    ba = build_before_after(refined, tgt_fn, role_by_ch)
    return refined, ba, changes


def analyze_sweep_recording(
    rec: np.ndarray,
    sweep,
    sched,
    fs: int,
    *,
    ir_seconds: float = 1.0,
    return_arrivals: bool = True,
    pad_s: float = 3.0,
) -> tuple[dict, dict | None]:
    """Align a staggered sweep recording, remove clock drift, and extract per-group IRs & arrivals."""
    from .sweep import correct_clock_drift, deconvolve, extract_scheduled

    peak = float(np.max(np.abs(rec))) if len(rec) else 0.0
    if peak < 1e-3:
        raise ValueError(
            f"Microphone heard nothing (peak {20 * np.log10(max(peak, 1e-12)):.0f} dBFS). "
            "Check your microphone selection and speaker volume."
        )

    y = np.abs(deconvolve(rec, sweep))
    nominal0 = sched.starts[0] + sweep.ref_index
    # Never let the alignment search window cross into the second group's sweep: if group 1
    # is slightly louder than group 0, a global argmax across two sweeps locks onto group 1
    # and shifts every single speaker by +1 slot.
    max_shift_s = float(pad_s)
    if len(sched.starts) >= 2:
        stride_s = float(sched.starts[1] - sched.starts[0]) / float(fs)
        max_shift_s = min(max_shift_s, max(1.0, stride_s - 0.5))
    win = min(len(y), nominal0 + int(max_shift_s * fs))
    seg = y[:win]
    pk = float(np.max(seg)) if seg.size else 0.0
    # Pick the FIRST strong arrival peak (>= 35% of window peak) so a slightly louder later
    # reflection or group can never steal the lock from group 0.
    from scipy.signal import find_peaks
    pks, _ = find_peaks(seg, height=pk * 0.35, distance=max(1, int(0.25 * fs)))
    found0 = int(pks[0]) if len(pks) else int(np.argmax(seg))
    shift = found0 - nominal0
    if shift > 0:
        rec = rec[shift:]
    elif shift < 0:
        rec = np.concatenate([np.zeros(-shift), rec])

    rec, _ppm = correct_clock_drift(rec, sched, sweep)
    length = int(ir_seconds * fs)
    pre = int(5.0e-3 * fs)
    if return_arrivals:
        irs, raw_arrivals = extract_scheduled(
            rec, sched, sweep, length=length, pre=pre, return_arrivals=True,
        )
        arrivals = {gi: raw_arrivals[gi] - sched.starts[gi] for gi in raw_arrivals}
        return irs, arrivals
    irs = extract_scheduled(rec, sched, sweep, length=length, pre=pre, return_arrivals=False)
    return irs, None


def analyze_level_recording(
    rec: np.ndarray,
    fs: int,
    outs: list[int],
    slots: dict[int, tuple[int, int]],
    *,
    seconds: float,
    gap: float,
    dbfs: float,
    roles: dict[int, str],
    bands: dict[int, tuple[float, float]],
    names: dict[int, str],
) -> dict[str, Any]:
    """Analyse a pink-noise burst recording: SNR ladder decision or role-separated trims."""
    from . import pinknoise as _pn
    from .runtime import find_burst_train

    peak = float(np.max(np.abs(rec))) if len(rec) else 0.0
    if peak < 1e-4:
        raise ValueError(
            f"Microphone heard nothing (peak {20 * np.log10(max(peak, 1e-12)):.0f} dBFS). "
            "Check your microphone selection and speaker volume."
        )

    burst_n = int(float(seconds) * fs)
    gap_n = int(float(gap) * fs)
    off = find_burst_train(rec, fs, [slots[c][0] for c in outs if c in slots], burst_n)

    sig_levels: dict[int, float] = {}
    snrs: dict[int, float] = {}
    weak: list[int] = []
    for ch in outs:
        if ch not in slots:
            continue
        s0, s1 = slots[ch]
        a, b = max(0, s0 + off), min(len(rec), s1 + off)
        band = bands.get(ch, _pn.band_for(roles.get(ch, "main")))
        f0 = max(0, a - gap_n // 2)
        lv = float(_pn.band_level_db(rec[a:b], fs, band))
        fl = float(_pn.band_level_db(rec[f0:a], fs, band))
        snr = lv - fl
        snrs[ch] = snr
        sig_levels[ch] = float(_pn.signal_level_db(lv, fl))
        if snr < _pn.MIN_SNR_DB:
            weak.append(ch)

    if weak and dbfs < float(_pn.MAX_DBFS):
        return {
            "retry_dbfs": min(float(_pn.MAX_DBFS), float(dbfs) + 6.0),
            "weak": [names.get(c, f"Ch {c + 1}") for c in weak],
        }

    trims = _pn.trims_to_match(sig_levels, roles=roles)
    channels = []
    for ch in outs:
        if ch not in sig_levels:
            continue
        channels.append({
            "out": ch,
            "name": names.get(ch, f"Ch {ch + 1}"),
            "level_db": round(sig_levels[ch], 1),
            "snr_db": round(snrs.get(ch, 0.0), 1),
            "trim_db": round(float(trims.get(ch, 0.0)), 1),
        })
    return {
        "retry_dbfs": None,
        "trims": trims,
        "channels": channels,
    }
