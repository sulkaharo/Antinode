"""Clean local web backend (BFF) for the modern Antinode Web/Desktop UI.

Zero global UI god-object (`U`), zero `gui*.py` imports. Talks directly to the
existing decoupled backend (`runtime`, `store`, `hardware`, `design`, `targets`,
`layouts`, `diagnose`) and serves the Vite-built SPA from `<repo>/ui/dist`.

Run directly:
    python -m corrector.web_app [--host 127.0.0.1] [--port 8765] [--no-open]
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

from . import diagnose as _diag
from . import hardware as _hw
from . import layouts as _lay
from . import room_model as _room
from . import store as _store
from . import targets as _targets
from .analyze import smooth_erb
from .design import default_target, design_channel
from .runtime import LocalRuntime, RemoteRuntime, Runtime, compare_libraries, transfer

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MEIPASS = getattr(sys, "_MEIPASS", None)
_DIST_DIR = (Path(_MEIPASS) / "ui" / "dist") if _MEIPASS else (_REPO_ROOT / "ui" / "dist")


def _load_default_host() -> str:
    """Read last-used remote host from settings.json (read-only, never writes)."""
    try:
        p = Path(_store.home()) / "settings.json"
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            h = str(data.get("remote_host") or "").strip()
            if h:
                return h
    except Exception:
        pass
    return ""


def _ensure_macos_mic_permission() -> str:
    """Ensure macOS has granted Microphone access before recording.

    Returns "" when granted (or on non-macOS / when PyObjC is unavailable),
    or an actionable error string when denied. When status is NotDetermined (0),
    triggers the native macOS permission prompt and waits for the user's choice.
    """
    if sys.platform != "darwin":
        return ""
    try:
        import objc
        from Foundation import NSBundle
        bundle = NSBundle.bundleWithPath_("/System/Library/Frameworks/AVFoundation.framework")
        if bundle is None or not bundle.load():
            return ""
        AVCaptureDevice = objc.lookUpClass("AVCaptureDevice")
        status = int(AVCaptureDevice.authorizationStatusForMediaType_("soun"))
        if status == 3:  # AVAuthorizationStatusAuthorized
            return ""
        if status == 0:  # AVAuthorizationStatusNotDetermined -> prompt user
            done = threading.Event()
            granted_box = [False]

            def _handler(granted):
                granted_box[0] = bool(granted)
                done.set()

            AVCaptureDevice.requestAccessForMediaType_completionHandler_("soun", _handler)
            done.wait(timeout=60.0)
            if granted_box[0]:
                return ""
        return (
            "macOS denied Microphone access for this app. "
            "Enable it in System Settings -> Privacy & Security -> Microphone, "
            "then quit and reopen Antinode."
        )
    except Exception:
        return ""


def _read_profile_meta(name: str) -> dict:
    try:
        p = Path(_store.home()) / "profiles" / name / "meta.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _profile_freshness(meta: dict) -> tuple[bool, list[str]]:
    """Single source of truth for whether a saved profile was built by older code."""
    try:
        from .fingerprint import code_stamp
        saved = meta.get("code_stamp")
        if not isinstance(saved, dict) or not saved:
            return False, []
        cur = code_stamp()
        changed = [k for k, v in cur.items() if saved.get(k) and saved.get(k) != v]
        return bool(changed), changed
    except Exception:
        return False, []


def _fir_curve(name: str) -> dict | None:
    try:
        corrs, _meta = _store.load_profile(name)
        grid = np.geomspace(20.0, 20000.0, 220)
        mags = []
        for c in corrs.values():
            nfft = 1 << 16
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
            f = np.fft.rfftfreq(nfft, 1.0 / c.fs)
            y = np.interp(grid, f, H)
            mags.append(y - np.median(y[(grid >= 200) & (grid <= 2000)]))
        if not mags:
            return None
        avg = smooth_erb(grid, np.mean(mags, axis=0), "db")
        return {"f": [round(float(x), 1) for x in grid],
                "db": [round(float(x), 2) for x in avg]}
    except Exception:
        return None


def _per_channel_filter_curves(name: str, name_by_ch: dict[int, str] | None = None) -> list[dict]:
    """Per-channel total correction response (rendered filter + CAP biquads) on a 220-point log grid."""
    try:
        corrs, meta = _store.load_profile(name)
        grid = np.geomspace(20.0, 20000.0, 220)
        names = name_by_ch or {}
        delays = (meta or {}).get("delays") or {}
        caps = (meta or {}).get("cap") or {}
        out: list[dict] = []
        for ch in sorted(corrs):
            c = corrs[ch]
            nfft = 1 << 16
            H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), nfft)) + 1e-12)
            f = np.fft.rfftfreq(nfft, 1.0 / c.fs)
            y = np.interp(grid, f, H)
            ch_caps = caps.get(str(ch)) or caps.get(ch) or []
            if ch_caps:
                try:
                    from scipy.signal import sosfreqz
                    from .modal import cap_sos
                    sos = cap_sos(ch_caps)
                    if sos.size:
                        _, h_cap = sosfreqz(sos, worN=grid, fs=c.fs)
                        y = y + 20.0 * np.log10(np.abs(h_cap) + 1e-12)
                except Exception:
                    pass
            y_s = smooth_erb(grid, y, "db")
            d_ms = delays.get(str(ch))
            if d_ms is None:
                d_ms = delays.get(ch)
            out.append({
                "out": int(ch),
                "name": names.get(int(ch)) or f"Ch {int(ch) + 1}",
                "f": [round(float(x), 1) for x in grid],
                "db": [round(float(v), 2) for v in y_s],
                "delay_ms": round(float(d_ms), 2) if d_ms is not None else 0.0,
                "cap_count": len(ch_caps),
            })
        return out
    except Exception:
        return []


def _downsample_xy(f, y, n: int = 220) -> dict | None:
    try:
        fa = np.asarray(f, float)
        ya = np.asarray(y, float)
        if fa.size < 2 or ya.size < 2:
            return None
        grid = np.geomspace(max(20.0, float(fa[0])), min(20000.0, float(fa[-1])), n)
        yi = np.interp(grid, fa, ya)
        return {"f": [round(float(x), 1) for x in grid],
                "db": [round(float(x), 2) for x in yi]}
    except Exception:
        return None


class AppBridge:
    """Stateless-by-default bridge between the Web UI and Antinode's Python backend."""

    def __init__(self, initial_host: str | None = None, local_rt: Runtime | None = None,
                 state_overlay=None, host_label: str = "", live_provider=None) -> None:
        self._lock = threading.RLock()
        self.host: str = (_load_default_host() if initial_host is None else initial_host).strip()
        self._local: Runtime = local_rt if local_rt is not None else LocalRuntime()
        self._state_overlay = state_overlay
        self._host_label = host_label
        self._live_provider = live_provider
        self._remote_cache: dict[str, RemoteRuntime] = {}
        self._tap = None
        self._tap_host: str | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._sync_cache: tuple[float, str, dict[str, str]] = (0.0, "", {})
        self._live_tp_cache: tuple[float, Any] = (0.0, None)
        self._live_tp_refreshing: bool = False
        self._capture: dict[str, Any] = {
            "positions": [], "groups": [], "arrivals": {}, "fs": 48000,
            "cal_path": "", "latency_s": None, "layout": "", "excitation_dbfs": None,
        }
        self._browser_cap: dict[str, Any] | None = None
        self._browser_lvl: dict[str, Any] | None = None
        self._browser_ver: dict[str, Any] | None = None
        self._last_design: dict[str, Any] | None = None
        self._last_verify: dict[str, Any] | None = None

    def rt(self, host: str | None = None) -> Runtime:
        h = (self.host if host is None else host).strip()
        if not h:
            return self._local
        with self._lock:
            r = self._remote_cache.get(h)
            if r is None:
                r = RemoteRuntime(h, timeout=2.5)
                self._remote_cache[h] = r
            return r

    def set_host(self, host: str) -> dict:
        with self._lock:
            self.host = (host or "").strip()
            self._sync_cache = (0.0, "", {})
            self._live_tp_cache = (0.0, None)
            self._stop_tap()
        return self.app_state(refresh_sync=True)

    def _stop_tap(self) -> None:
        if self._tap is not None:
            try:
                self._tap.stop()
            except Exception:
                pass
            self._tap = None
            self._tap_host = None

    def _compare_cached(self, force: bool = False) -> dict[str, str]:
        if not self.host:
            return {nm: "same" for nm in _store.list_profiles()}
        now = time.monotonic()
        ts, h, cmp_map = self._sync_cache
        if not force and h == self.host and (now - ts) < 4.0:
            return cmp_map
        try:
            cmp_map = compare_libraries(self._local, self.rt())
        except Exception:
            cmp_map = {}
        self._sync_cache = (now, self.host, cmp_map)
        return cmp_map

    def app_state(self, refresh_sync: bool = False) -> dict:
        rt = self.rt()
        connected = True
        err = ""
        try:
            tp = rt.transport()
            if self.host and not tp.running and tp.error:
                connected = False
                err = tp.error
            t_dict = {
                "running": bool(tp.running),
                "mode": (tp.running if isinstance(tp.running, str) and tp.running
                         else ("corrected" if tp.playing else "stopped")),
                "profile": tp.profile or "",
                "volume_db": float(tp.volume_db) if tp.volume_db is not None else -20.0,
                "headroom_db": float(tp.headroom_db or 0.0),
                "clipped": int(tp.clipped or 0),
                "error": tp.error or "",
                "programme": tp.programme or {},
                "capture_rms": list(tp.capture_rms or []),
                "playback_peak": list(tp.playback_peak or []),
            }
            if not self.host and callable(self._state_overlay):
                try:
                    ov = self._state_overlay() or {}
                    for k in ("mode", "profile", "volume_db", "headroom_db", "programme"):
                        if ov.get(k) not in (None, ""):
                            t_dict[k] = ov[k]
                except Exception:
                    pass
        except Exception as e:
            connected = False
            err = str(e)
            t_dict = {
                "running": False, "mode": "stopped", "profile": "",
                "volume_db": -20.0, "headroom_db": 0.0, "clipped": 0,
                "error": err, "programme": {}, "capture_rms": [], "playback_peak": [],
            }

        cfg_dict = None
        why = ""
        out_devs: list[str] = []
        surround_steer = False
        can_steer = False
        if connected:
            try:
                cfg = rt.get_config()
                if cfg is not None:
                    cfg.normalise()
                    why = cfg.why_not_configured() or ""
                    out_devs = list(cfg.output_devices())
                    cfg_dict = cfg.as_dict()
                    surround_steer = bool(getattr(cfg, "surround_steer", False))
                    strip_names = {(s.name or "").upper() for s in cfg.strips}
                    can_steer = {"SL", "SR", "RL", "RR"} <= strip_names
            except Exception as e:
                why = f"Could not load routing: {e}"

        profiles = self.list_profiles(refresh_sync=refresh_sync)
        active_nm = str(t_dict.get("profile") or "")
        active_meta = next((p for p in profiles if p["name"] == active_nm), None)
        if active_meta is None and profiles:
            active_meta = profiles[0]
        return {
            "host": self.host,
            "host_label": self.host or self._host_label or "This computer",
            "is_remote": bool(self.host),
            "connected": connected,
            "error": err,
            "transport": t_dict,
            "configured": bool(connected and cfg_dict is not None and not why),
            "why_not_configured": why,
            "output_devices": out_devs,
            "surround_steer": surround_steer,
            "can_steer": can_steer,
            "loudness": bool(active_meta.get("loudness", False)) if active_meta else False,
            "loudness_ref": float(active_meta.get("loudness_ref", -20.0)) if active_meta else -20.0,
            "profiles": profiles,
            "measurements": _store.list_measurements(),
            "measurement_metas": _store.list_measurement_metas(),
            "targets": _targets.names(),
            "layouts": _lay.keys(),
        }

    def list_profiles(self, refresh_sync: bool = False) -> list[dict]:
        cmp_map = self._compare_cached(force=refresh_sync)
        all_meas_metas = _store.list_measurement_metas()
        latest_by_series: dict[str, dict] = {}
        for mm in all_meas_metas:
            ser = mm["series"]
            prev = latest_by_series.get(ser)
            if prev is None or int(mm["version"]) > int(prev["version"]):
                latest_by_series[ser] = mm
        meta_by_meas = {mm["name"]: mm for mm in all_meas_metas}
        out = []
        for nm in _store.list_profiles():
            if nm.startswith("~"):
                continue
            meta = _read_profile_meta(nm)
            stale, stale_files = _profile_freshness(meta)
            real = str(meta.get("realization") or "fir")
            usage = str(meta.get("usage") or ("movies_music" if real.startswith("parallel") else "music"))
            usage_label = "Music" if usage == "music" else "Movies & Music"
            latency = "0 ms" if real.startswith("parallel") else "FIR"
            sync_state = cmp_map.get(nm, "same" if not self.host else "unknown")
            ch_map = meta.get("channels")
            n_ch = len(ch_map) if isinstance(ch_map, dict) else int(meta.get("n_channels") or meta.get("channels") or 0)
            src_name = str(meta.get("source") or "")
            newer_meas = ""
            if src_name and src_name in meta_by_meas:
                sm = meta_by_meas[src_name]
                lat_m = latest_by_series.get(sm["series"])
                if lat_m and int(lat_m["version"]) > int(sm["version"]):
                    newer_meas = lat_m["name"]
            out.append({
                "name": nm,
                "target": str(meta.get("target") or "default"),
                "realization": real,
                "usage": usage,
                "usage_label": usage_label,
                "lf_modes": bool(meta.get("lf_modes") or meta.get("lf_mimo")),
                "loudness": bool(meta.get("loudness", False)),
                "loudness_ref": float(meta.get("loudness_ref", -20.0)),
                "latency": latency,
                "fs": int(meta.get("fs") or 48000),
                "channels": n_ch,
                "created": str(meta.get("created") or ""),
                "source": src_name,
                "newer_measurement": newer_meas,
                "stale": stale,
                "stale_files": stale_files,
                "sync": sync_state,
                "result": meta.get("result") or None,
            })
        return out

    def profile_curves(self, name: str) -> dict:
        meta = _read_profile_meta(name)
        ba_out = None
        ba = meta.get("ba")
        if isinstance(ba, dict) and ba.get("f"):
            ba_out = {
                "before": _downsample_xy(ba["f"], ba.get("before", [])),
                "after": _downsample_xy(ba["f"], ba.get("after", [])),
                "target": _downsample_xy(ba["f"], ba.get("target", [])),
            }
        strips = None
        try:
            cfg = self.rt().get_config()
            if cfg is not None:
                cfg.normalise()
                strips = cfg.strips
        except Exception:
            pass
        ch_dict = meta.get("channels") if isinstance(meta.get("channels"), dict) else {}
        chans = sorted(int(k) for k in ch_dict.keys() if str(k).isdigit())
        src = str(meta.get("source") or "").strip()
        lay_key = str(meta.get("layout") or "") or (_store.measurement_layout(src) if src else "")
        resolved = _lay.resolve_channels(chans, layout_key=lay_key or None, strips=strips)
        name_by_ch = {int(r["ch"]): str(r["label"]) for r in resolved}
        return {
            "name": name,
            "meta": meta,
            "before_after": ba_out,
            "fir_curve": _fir_curve(name),
            "per_channel_filters": _per_channel_filter_curves(name, name_by_ch),
            "verified": meta.get("verified"),
        }

    def routing_get(self) -> dict:
        rt = self.rt()
        cfg = rt.get_config() or _hw.HardwareConfig.stereo()
        cfg.normalise()
        try:
            cards = rt.cards() or {}
        except Exception:
            cards = {}
        _ALSA_NOISE = {
            "default", "sysdefault", "dmix", "lavrate", "samplerate",
            "speex", "speexrate", "upmix", "vdownmix",
        }
        try:
            import dataclasses
            import re as _re
            raw_devs = rt.devices() or []
            devices = []
            seen_ids: set[str] = set()
            for d in raw_devs:
                row = dataclasses.asdict(d) if dataclasses.is_dataclass(d) else dict(d)
                row.setdefault("in", int(row.get("inputs", 0) or 0))
                row.setdefault("out", int(row.get("outputs", 0) or 0))
                nm = str(row.get("name") or "")
                low = nm.lower()
                # Hide ALSA software plugins and raw unnamed Loopback PCM halves
                if low in _ALSA_NOISE or low.startswith("loopback: pcm"):
                    continue
                # Extract ALSA device id inside trailing parens for named receivers
                # e.g. "TOSLINK (optical) (hw:Loopback2,1,1)" -> source_device="hw:Loopback2,1,1"
                if row.get("source_label") and not row.get("source_device"):
                    m = _re.search(r"\(((?:plug)?hw:[^)]+)\)\s*$", nm)
                    if m:
                        row["source_device"] = m.group(1)
                dev_id = str(row.get("source_device") or nm)
                if dev_id in seen_ids:
                    continue
                seen_ids.add(dev_id)
                devices.append(row)
        except Exception:
            devices = []
        try:
            sources = rt.sources() or []
        except Exception:
            sources = []
        sub = next((int(st.out) for st in cfg.strips if st.role == "sub"), None)
        shown = _lay.infer(len(cfg.strips), sub is not None, 2 if sub is None else sub)
        return {
            "host": self.host,
            "config": cfg.as_dict(),
            "shown_layout": shown,
            "cards": cards,
            "devices": devices,
            "sources": sources,
            "problems": cfg.problems(),
            "warnings": cfg.warnings(),
            "why_not_configured": cfg.why_not_configured() or "",
            "input_formats": [{"key": k, "label": t} for k, t in _lay.input_format_titles()],
            "layouts": _lay.keys(),
        }

    def routing_put(self, cfg_dict: dict) -> dict:
        cfg = _hw.HardwareConfig.from_dict(cfg_dict).normalise()
        probs = cfg.problems()
        if probs:
            return {"ok": False, "error": probs[0], "problems": probs, "warnings": cfg.warnings()}
        err = self.rt().put_config(cfg)
        if err:
            return {"ok": False, "error": err, "problems": [err], "warnings": cfg.warnings()}
        return {"ok": True, "config": cfg.as_dict(), "problems": [], "warnings": cfg.warnings()}

    def routing_preset(self, body: dict) -> dict:
        """Build a draft HardwareConfig from a preset (does NOT save to appliance)."""
        cur = body.get("config")
        cfg = _hw.HardwareConfig.from_dict(cur) if cur else (self.rt().get_config() or _hw.HardwareConfig.stereo())
        action = str(body.get("action") or "")
        xo = float(body.get("crossover") or 80.0)
        if action == "layout":
            key = str(body.get("layout") or "2.1")
            lay = _lay.get(key)
            if lay is not None:
                # Rebuild strips preserving existing device choices
                old_dev = (cfg.output_devices() or [cfg.playback_device])[0] if (cfg.output_devices() or cfg.playback_device) else ""
                strips = []
                for idx, (nm, role) in enumerate(lay.channels):
                    sends = [_hw.Send(input=idx, gain_db=0.0)]
                    st = _hw.Strip(
                        out=idx, name=nm, role=role, sends=sends,
                        device=old_dev, device_channel=idx,
                        lowpass=_hw.Crossover(freq=xo, order=4) if role == "sub" else None,
                        highpass=_hw.Crossover(freq=xo, order=4) if (lay.has_sub and role != "sub") else None,
                    )
                    strips.append(st)
                cfg.strips = strips
                cfg.outputs = len(strips)
                cfg.inputs = max(cfg.inputs, len(strips))
        elif action == "bass_manage":
            cfg.bass_manage_sub(crossover=xo)
        elif action == "phantom_center":
            on = bool(body.get("enabled", True))
            fl, fr = cfg.strip(0), cfg.strip(1)
            is_center = lambda s: (
                s.out not in (0, 1)
                and s.role != "sub"
                and (
                    (s.name or "").upper() in ("C", "FC", "CENTER", "CENTRE")
                    or (len(s.sends) == 1 and s.sends[0].input == 2)
                )
            )
            if fl is not None and fr is not None:
                for st in (fl, fr):
                    st.sends = [s for s in st.sends if s.input != 2]
                    if on:
                        st.sends.append(_hw.Send(2, -3.0))
            if on:
                # Phantom Center ON: unplug the physical Center speaker from the layout
                cfg.strips = [s for s in cfg.strips if not is_center(s)]
                cfg.outputs = len(cfg.strips)
            else:
                # Phantom Center OFF: restore a physical Center speaker on the first free DAC port
                if not any(is_center(s) for s in cfg.strips) and cfg.inputs >= 3:
                    used_chs = {int(s.device_channel) for s in cfg.strips if s.device_channel >= 0}
                    free_ch = next((c for c in range(16) if c not in used_chs), len(cfg.strips))
                    next_out = max((s.out for s in cfg.strips), default=-1) + 1
                    old_dev = (cfg.output_devices() or [cfg.playback_device])[0] if (cfg.output_devices() or cfg.playback_device) else ""
                    has_sub = any(s.role == "sub" for s in cfg.strips)
                    cfg.strips.append(_hw.Strip(
                        out=next_out, name="C", role="main",
                        sends=[_hw.Send(input=2, gain_db=0.0)],
                        device=old_dev, device_channel=free_ch,
                        highpass=_hw.Crossover(freq=xo, order=4) if has_sub else None,
                    ))
                    cfg.outputs = len(cfg.strips)
        elif action == "input_format":
            cfg.assign_input_preset(str(body.get("format") or "7.1"))
        cfg.normalise()
        return {
            "config": cfg.as_dict(),
            "problems": cfg.problems(),
            "warnings": cfg.warnings(),
            "why_not_configured": cfg.why_not_configured() or "",
        }

    def live_telemetry(self) -> dict:
        if not self.host and callable(self._live_provider):
            return self._live_provider()
        rt = self.rt()
        now = time.monotonic()
        ts, tp = self._live_tp_cache
        if tp is None:
            tp = rt.transport()
            self._live_tp_cache = (now, tp)
        elif (now - ts) >= 0.25 and not self._live_tp_refreshing:
            # Refresh transport levels in background so /api/app/live never blocks on HTTP RTT.
            self._live_tp_refreshing = True
            host_snap = self.host

            def _bg_tp():
                try:
                    t_new = rt.transport()
                    if self.host == host_snap:
                        self._live_tp_cache = (time.monotonic(), t_new)
                except Exception:
                    pass
                finally:
                    self._live_tp_refreshing = False

            threading.Thread(target=_bg_tp, daemon=True).start()
        spec_out = None
        if self.host:
            # Remote host: RemoteTap consumes /agent/live over HTTP without opening ALSA directly.
            if self._tap is None or self._tap_host != self.host:
                self._stop_tap()
                try:
                    tap = rt.spectrum("", 48000)
                    if tap is not None:
                        tap.start()
                        self._tap = tap
                        self._tap_host = self.host
                except Exception:
                    self._tap = None
            if self._tap is not None:
                try:
                    self._tap.pump()
                    b = self._tap.bands()
                    if b is not None:
                        f, unc = b
                        spec_out = _downsample_xy(f, unc, n=120)
                except Exception:
                    pass
        return {
            "capture_rms": list(tp.capture_rms or []),
            "playback_peak": list(tp.playback_peak or []),
            "capture_db": float(tp.capture_db) if tp.capture_db is not None else -96.0,
            "peak_db": float(tp.peak_db) if tp.peak_db is not None else -96.0,
            "spectrum": spec_out,
        }

    def target_curve(self, name: str) -> dict:
        tname = str(name or _targets.DEFAULT)
        grid = np.geomspace(20.0, 20000.0, 140)
        fn = _targets.target_fn(tname)
        db = fn(grid)
        desc = str(getattr(_targets, "DESCRIPTIONS", {}).get(tname, "") or "")
        return {
            "name": tname,
            "description": desc,
            "f": [round(float(x), 1) for x in grid],
            "db": [round(float(y), 2) for y in db],
        }

    def measurement_detail(self, name: str) -> dict:
        positions, groups, _arrivals, fs, cal_path, _lat = _store.load_measurement(name)
        curves = []
        grid = np.geomspace(20.0, 20000.0, 220)
        single_chans = sorted(int(g[0]) for g in groups if isinstance(g, list) and len(g) == 1)
        strips = None
        try:
            cfg = self.rt().get_config()
            if cfg is not None:
                cfg.normalise()
                strips = cfg.strips
        except Exception:
            pass
        lay_key = _store.measurement_layout(name)
        ch_labels = {
            int(r["ch"]): str(r["label"])
            for r in _lay.resolve_channels(single_chans, layout_key=lay_key or None, strips=strips)
        }
        for gi, g in enumerate(groups):
            irs = [pos[gi] for pos in positions if gi in pos and pos[gi] is not None]
            if not irs:
                continue
            mags = []
            for ir in irs:
                nfft = 1 << 16
                H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(ir, float), nfft)) + 1e-12)
                f = np.fft.rfftfreq(nfft, 1.0 / fs)
                mags.append(np.interp(grid, f, H))
            avg = np.mean(mags, axis=0)
            avg = avg - np.median(avg[(grid >= 200) & (grid <= 2000)])
            sm = smooth_erb(grid, avg, "db")
            lbl = ch_labels.get(int(g[0]), f"Ch {g[0] + 1}") if isinstance(g, list) and len(g) == 1 else str(g)
            curves.append({
                "label": lbl,
                "f": [round(float(x), 1) for x in grid],
                "db": [round(float(x), 2) for x in sm],
            })
        findings = []
        diag_summary = ""
        try:
            d = _diag.diagnose(positions, groups, fs)
            diag_summary = str(getattr(d, "summary", "") or "")
            for item in getattr(d, "findings", []) or []:
                findings.append({
                    "key": str(getattr(item, "key", "")),
                    "title": str(getattr(item, "title", str(item))),
                    "severity": str(getattr(item, "severity", "info")),
                    "detail": str(getattr(item, "detail", "")),
                    "fix": str(getattr(item, "fix", "")),
                    "metric": float(getattr(item, "metric", 0.0) or 0.0),
                })
        except Exception:
            pass
        mmeta = _store.measurement_meta(name)
        mmeta["cal_path"] = cal_path or ""
        return {
            "name": name,
            "fs": int(fs),
            "n_positions": len(positions),
            "groups": [str(g) for g in groups],
            "meta": mmeta,
            "revisions": _store.series_revisions(name),
            "curves": curves,
            "summary": diag_summary,
            "findings": findings,
        }

    def start_design_job(self, body: dict) -> dict:
        from . import pipeline as _pipe

        job_id = uuid.uuid4().hex[:10]
        job = {"id": job_id, "status": "running", "progress": 0.0, "message": "Loading measurement...", "result": None, "error": ""}
        self._jobs[job_id] = job

        def _worker():
            t_start = time.monotonic()

            def _tick(pct: float, stage: str, msg: str) -> None:
                job["progress"] = round(float(pct), 3)
                job["stage"] = stage
                job["elapsed_s"] = round(time.monotonic() - t_start, 1)
                job["message"] = msg

            try:
                meas_name = str(body.get("measurement") or "")
                tgt_name = str(body.get("target") or "Harman")
                strength = float(body.get("strength", 1.0))
                max_boost = float(body.get("max_boost", 6.0))
                usage = str(body.get("usage") or "").strip().lower()
                if usage == "music":
                    realization = "fir"
                elif usage == "movies_music":
                    realization = "parallel"
                else:
                    realization = str(body.get("realization") or "parallel")
                    usage = "movies_music" if realization.startswith("parallel") else "music"
                save_name = str(body.get("save_name") or "").strip()
                push_to_pi = bool(body.get("push", False))
                lf_mode_control = bool(body.get("lf_mode_control", False))
                lf_xo_hz = float(body.get("lf_xo_hz", 120.0))

                _tick(0.05, "load", f"Loading measurement '{meas_name}'...")
                positions, groups, arrivals, fs, cal_path, _lat = _store.load_measurement(meas_name)

                rt_cfg = None
                try:
                    rt_cfg = self.rt().get_config()
                    if rt_cfg is not None:
                        rt_cfg.normalise()
                except Exception:
                    rt_cfg = None
                role_by_ch = {int(s.out): str(s.role) for s in rt_cfg.strips} if rt_cfg else {}
                name_by_ch = {int(s.out): str(s.name).upper() for s in rt_cfg.strips} if rt_cfg else {}
                xo_by_ch = {
                    int(s.out): float(s.lowpass.freq or 80.0)
                    for s in (rt_cfg.strips if rt_cfg else [])
                    if s.lowpass is not None
                }

                out = _pipe.design_profile(
                    positions, groups, arrivals, fs,
                    cal_path=cal_path or "",
                    target_name=tgt_name,
                    strength=strength,
                    max_boost_db=max_boost,
                    realization=realization,
                    role_by_ch=role_by_ch,
                    name_by_ch=name_by_ch,
                    crossover_hz_by_ch=xo_by_ch,
                    lf_mode_control=lf_mode_control,
                    lf_xo_hz=lf_xo_hz,
                    on_progress=_tick,
                )
                corrs = out["corrs"]
                delays = out["delays"]
                cap_by_ch = out["cap_by_ch"]
                mask_by_ch = out["mask_by_ch"]
                lf_modes = out.get("lf_modes")
                lf_report = out.get("lf_report")
                ba = out["before_after"]

                from .fingerprint import code_stamp
                meta_out = {
                    "fs": int(fs),
                    "n_channels": len(corrs),
                    "target": tgt_name,
                    "strength": strength,
                    "max_boost": max_boost,
                    "realization": realization,
                    "usage": usage,
                    "source": meas_name,
                    "created": time.strftime("%Y-%m-%d"),
                    "code_stamp": code_stamp(),
                    "delays": {str(k): round(float(v), 3) for k, v in (delays or {}).items()},
                    "cap": {str(k): v for k, v in cap_by_ch.items()},
                    "crossover_align": out.get("crossover_align"),
                    "lf_report": lf_report,
                    "ba": ba,
                }
                self._last_design = {
                    "corrs": corrs,
                    "meta": meta_out,
                    "best_corrs": dict(corrs),
                    "best_meta": dict(meta_out),
                    "best_score": None,
                    "save_name": save_name,
                    "tgt_name": tgt_name,
                    "max_boost": max_boost,
                    "cap_by_ch": cap_by_ch,
                    "mask_by_ch": mask_by_ch,
                    "lf_modes": lf_modes,
                    "fs": fs,
                    "role_by_ch": role_by_ch,
                    "name_by_ch": name_by_ch,
                    "n_positions": len(positions),
                    "cal_path": cal_path or "",
                    "best_dev_target": None,
                    "refine_passes": 0,
                }

                if save_name and corrs:
                    _tick(0.92, "save", f"Saving profile '{save_name}'...")
                    _store.save_profile(save_name, corrs, meta_out, lf_modes=lf_modes)
                    self._sync_cache = (0.0, "", {})
                    if push_to_pi and self.host:
                        _tick(0.96, "save", f"Sending '{save_name}' to {self.host}...")
                        err = transfer(self._local, self.rt(), save_name, play=True)
                        if err:
                            job["error"] = f"Saved locally, but push failed: {err}"
                        self._sync_cache = (0.0, "", {})
                    elif push_to_pi and not self.host:
                        try:
                            self.rt().play(save_name)
                        except Exception:
                            pass

                elapsed = round(time.monotonic() - t_start, 1)
                _tick(
                    1.0,
                    "done",
                    f"Saved '{save_name}' in {elapsed:.1f}s" if save_name else f"Design complete in {elapsed:.1f}s",
                )
                job["status"] = "done"
                job["result"] = {
                    "before_after": ba,
                    "saved": save_name,
                    "channels": len(corrs),
                    "lf_report": lf_report,
                    "elapsed_s": elapsed,
                }
            except Exception as e:
                job["status"] = "error"
                job["stage"] = "error"
                job["elapsed_s"] = round(time.monotonic() - t_start, 1)
                job["error"] = str(e)
                job["message"] = f"Failed: {e}"

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    # ---- Browser-driven Mic Measurement & Calibration Upload ----------------

    def _cal_dir(self) -> Path:
        d = Path(_store.home()) / "mic-cal"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _list_mics(self, rt) -> list[dict]:
        import dataclasses
        _ALSA_VIRTUAL = {
            "default", "sysdefault", "lavrate", "samplerate", "speex",
            "speexrate", "upmix", "vdownmix",
        }
        try:
            raw_devs = rt.devices(rescan=True) or []
        except TypeError:
            raw_devs = rt.devices() or []
        except Exception:
            raw_devs = []
        out = []
        for d in raw_devs:
            row = dataclasses.asdict(d) if dataclasses.is_dataclass(d) else dict(d)
            n_in = int(row.get("in", row.get("inputs", 0)) or 0)
            nm = str(row.get("name") or "")
            if n_in <= 0 or not nm:
                continue
            low = nm.lower()
            if low in _ALSA_VIRTUAL or "loopback" in low or row.get("source_label"):
                continue
            out.append({
                "name": nm,
                "in": n_in,
                "is_umik": "umik" in low,
            })
        return out

    def measure_setup(self) -> dict:
        rt = self.rt()
        mics = []
        seen = set()
        if self.host:
            # Running on a desktop targeting a remote Pi: include THIS computer's USB mics
            # first so split measurement (Pi plays sweeps, Mac/PC records UMIK-1) works directly.
            for m in self._list_mics(self._local):
                m["local"] = True
                mics.append(m)
                seen.add(m["name"])
        for m in self._list_mics(rt):
            if m["name"] not in seen:
                m["local"] = not bool(self.host)
                mics.append(m)
                seen.add(m["name"])
        # Sort UMIK mics first, then local mics before remote inputs
        mics.sort(key=lambda m: (not m["is_umik"], not m.get("local", False), m["name"].lower()))

        cfg = None
        speakers = []
        try:
            cfg = rt.get_config()
            if cfg is not None:
                cfg.normalise()
                speakers = [
                    {"out": st.out, "name": st.name, "role": st.role}
                    for st in sorted(cfg.strips, key=lambda s: s.out)
                    if st.measure
                ]
        except Exception:
            pass

        cal_dir = self._cal_dir()
        cal_files = sorted(
            [p.name for p in cal_dir.iterdir() if p.is_file() and p.suffix.lower() in (".txt", ".cal", ".frd")]
        )
        return {
            "host_label": self.host or "This appliance",
            "mics": mics,
            "speakers": speakers,
            "cal_files": cal_files,
            "captured_positions": len(self._capture["positions"]),
            "capture_groups": [str(g) for g in self._capture["groups"]],
            "excitation_dbfs": self._capture.get("excitation_dbfs"),
        }

    def measure_upload_cal(self, filename: str, content: str) -> dict:
        clean = Path(filename or "mic_cal.txt").name
        if not clean or clean.startswith(".") or not clean.lower().endswith((".txt", ".cal", ".frd")):
            return {"ok": False, "error": "Calibration file must be a .txt, .cal, or .frd file"}
        if len(content) > 512_000:
            return {"ok": False, "error": "Calibration file too large (>512 KB)"}
        dest = self._cal_dir() / clean
        dest.write_text(content, encoding="utf-8")
        return {"ok": True, "filename": clean, "path": str(dest)}

    def measure_clear(self) -> dict:
        self._capture = {
            "positions": [], "groups": [], "arrivals": {}, "fs": 48000,
            "cal_path": "", "latency_s": None, "layout": "", "excitation_dbfs": None,
        }
        return {"ok": True, "captured_positions": 0}

    @staticmethod
    def _apply_level_trims(rt, cfg, trims: dict) -> str:
        """Apply per-speaker level-match trims to the routing's strips and persist."""
        if not trims:
            return ""
        changed = False
        for ch, g in trims.items():
            st = cfg.strip(int(ch))
            if st is not None and abs(float(g)) > 0.05:
                st.gain_db = round(float(st.gain_db) + float(g), 2)
                changed = True
        if not changed:
            return ""
        return rt.put_config(cfg) or ""

    @staticmethod
    def _sweep_level_for_probe(probe_dbfs: float | None) -> float | None:
        if probe_dbfs is None:
            return None
        from .pinknoise import sweep_level_dbfs
        return round(float(sweep_level_dbfs(float(probe_dbfs))), 1)

    def set_surround_steer(self, enabled: bool) -> dict:
        """Toggle real-time 5.1 -> 7.1 active steering (antinode-steer pipe + discrete RL/RR routing)."""
        rt = self.rt()
        cfg = rt.get_config()
        if cfg is None:
            return {"ok": False, "error": "No routing configured."}
        cfg.normalise()
        on = bool(enabled)
        cfg.surround_steer = on
        if on:
            cfg.inputs = max(int(cfg.inputs or 6), 8)
            send_map = {
                "SL": [_hw.Send(4, 0.0, False)],
                "SR": [_hw.Send(5, 0.0, False)],
                "RL": [_hw.Send(6, 0.0, False)],
                "RR": [_hw.Send(7, 0.0, False)],
            }
        else:
            if (cfg.input_format or "") == "5.1":
                cfg.inputs = 6
            send_map = {
                "SL": [_hw.Send(4, -3.0, False)],
                "RL": [_hw.Send(4, -3.0, False)],
                "SR": [_hw.Send(5, -3.0, False)],
                "RR": [_hw.Send(5, -3.0, False)],
            }
        for st in cfg.strips:
            nm = (st.name or "").upper()
            if nm in send_map:
                st.sends = send_map[nm]
        # Snapshot running state before put_config (which may rebind engines on Linux)
        try:
            tp = rt.transport()
            was_running = str(getattr(tp, "running", "") or "")
            was_profile = str(getattr(tp, "profile", "") or "")
        except Exception:
            was_running, was_profile = "", ""

        err = rt.put_config(cfg) or ""
        if err:
            return {"ok": False, "error": err}

        # Restart running playback so CamillaDSP rebuilds the tee | steer | camilladsp pipe
        try:
            if was_running:
                used_appliance = False
                if not self.host:
                    try:
                        from . import remote_play as _rp
                        if _rp.PLAY.running():
                            used_appliance = True
                            _rp.PLAY.stop()
                            reload_err = _rp._resume_playback() or ""
                            if reload_err:
                                return {"ok": False, "error": f"Saved steering setting, but reload failed: {reload_err}"}
                    except ImportError:
                        pass
                if not used_appliance:
                    res = None
                    if was_running == "corrected" and was_profile:
                        rt.stop()
                        res = rt.play(was_profile)
                    elif was_running == "passthrough":
                        rt.stop()
                        res = rt.passthrough()
                    reload_err = res.error if (res is not None and hasattr(res, "error")) else ""
                    if reload_err:
                        return {"ok": False, "error": f"Saved steering setting, but reload failed: {reload_err}"}
        except Exception as e:
            return {"ok": False, "error": f"Saved steering setting, but reload failed: {e}"}
        return {"ok": True, "surround_steer": on, "error": ""}

    def set_loudness(self, enabled: bool, ref_db: float = -20.0, profile: str = "") -> dict:
        """Toggle CamillaDSP dynamic equal-loudness compensation on the active profile."""
        rt = self.rt()
        try:
            tp = rt.transport()
            was_running = str(getattr(tp, "running", "") or "")
            was_profile = str(getattr(tp, "profile", "") or "")
        except Exception:
            was_running, was_profile = "", ""

        target_prof = (profile or was_profile).strip()
        if not target_prof:
            profs = [p for p in _store.list_profiles() if not p.startswith("~")]
            target_prof = profs[0] if profs else ""
        if not target_prof:
            return {"ok": False, "error": "No profile saved yet to apply loudness to."}

        meta_path = Path(_store.home()) / "profiles" / _store.safe_name(target_prof) / "meta.json"
        if not meta_path.is_file():
            return {"ok": False, "error": f"Profile '{target_prof}' metadata not found."}
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["loudness"] = bool(enabled)
            meta["loudness_ref"] = round(float(max(-40.0, min(0.0, ref_db))), 1)
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        except Exception as e:
            return {"ok": False, "error": f"Could not update profile metadata: {e}"}

        # Reload running playback so CamillaDSP applies/removes the Loudness filter
        try:
            if self.host:
                err = transfer(self._local, rt, target_prof, play=(was_running == "corrected"))
                if err:
                    return {"ok": False, "error": f"Saved loudness locally, but push failed: {err}"}
                self._sync_cache = (0.0, "", {})
            elif was_running == "corrected":
                used_appliance = False
                try:
                    from . import remote_play as _rp
                    if _rp.PLAY.running():
                        used_appliance = True
                        _rp.PLAY.stop()
                        reload_err = _rp._resume_playback() or ""
                        if reload_err:
                            return {"ok": False, "error": f"Saved loudness, but reload failed: {reload_err}"}
                except ImportError:
                    pass
                if not used_appliance:
                    rt.stop()
                    res = rt.play(target_prof)
                    reload_err = res.error if hasattr(res, "error") else ""
                    if reload_err:
                        return {"ok": False, "error": f"Saved loudness, but reload failed: {reload_err}"}
        except Exception as e:
            return {"ok": False, "error": f"Saved loudness, but reload failed: {e}"}
        return {
            "ok": True,
            "profile": target_prof,
            "loudness": bool(enabled),
            "loudness_ref": round(float(max(-40.0, min(0.0, ref_db))), 1),
            "error": "",
        }

    def bluetooth_state(self) -> dict:
        try:
            d = self.rt().bluetooth() or {}
            return {
                "available": bool(d.get("available", False)),
                "adapter": d.get("adapter") or {},
                "devices": list(d.get("devices") or []),
                "error": str(d.get("error") or ""),
            }
        except Exception as e:
            return {"available": False, "adapter": {}, "devices": [], "error": str(e)}

    def bluetooth_discoverable(self, on: bool) -> dict:
        try:
            err = self.rt().bluetooth_discoverable(bool(on)) or ""
            st = self.bluetooth_state()
            return {"ok": not err, "error": err, **st}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def bluetooth_forget(self, mac: str) -> dict:
        try:
            err = self.rt().bluetooth_forget(str(mac or "").strip()) or ""
            st = self.bluetooth_state()
            return {"ok": not err, "error": err, **st}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def test_tone(self, body: dict) -> str:
        rt = self.rt()
        cfg = rt.get_config()
        out_idx = int(body.get("out", 0))
        dev = str(body.get("device") or "")
        hw_ch = body.get("device_channel")
        fs = int((cfg.fs if cfg else 48000) or 48000)
        n_ch = 2
        if cfg is not None:
            cfg.normalise()
            st = next((s for s in cfg.strips if int(s.out) == out_idx), None)
            if not dev:
                dev = (st.device if st and st.device else "") or cfg.playback_device or ""
            if hw_ch is None:
                hw_ch = int(st.device_channel) if (st and st.device_channel >= 0) else out_idx
            max_ch = max(
                [int(hw_ch)] + [int(s.device_channel) for s in cfg.strips if s.device_channel >= 0]
            )
            n_ch = max(2, max_ch + 1)
        else:
            hw_ch = int(hw_ch) if hw_ch is not None else out_idx
            n_ch = max(2, hw_ch + 1)
        if not dev:
            return "No output device configured for this channel."
        return rt.test_tone(dev, int(n_ch), int(hw_ch), fs=fs)

    def start_level_check_job(self, body: dict) -> dict:
        from .runtime import MeasureParams, level_match

        job_id = uuid.uuid4().hex[:10]
        job = {"id": job_id, "status": "running", "progress": 0.0,
               "message": "Preparing level check...", "result": None, "error": ""}
        self._jobs[job_id] = job

        def _worker():
            prepared = False
            rt = self.rt()
            try:
                cfg = rt.get_config()
                if cfg is None:
                    raise RuntimeError("No speaker routing configured yet -- configure System Setup first.")
                cfg.normalise()
                in_dev = str(body.get("in_device") or "").strip()
                if not in_dev:
                    raise RuntimeError("Select a measurement microphone first.")
                perm_err = _ensure_macos_mic_permission()
                if perm_err:
                    raise RuntimeError(perm_err)
                fs = int(cfg.fs or 48000)
                outs = sorted(int(st.out) for st in cfg.strips if st.acoustic and not st.mute)
                if not outs:
                    raise RuntimeError("No active acoustic outputs to check.")
                names = {int(st.out): st.name for st in cfg.strips}

                params = MeasureParams(
                    out_device=cfg.playback_device or "",
                    in_device=in_dev,
                    n_channels=max(len(cfg.strips), cfg.outputs),
                    groups=[[o] for o in outs],
                    fs=fs,
                    through_engines=True,
                )
                perr = rt.measure_prepare(params)
                if perr:
                    raise RuntimeError(f"could not prepare Pi for level check: {perr}")
                prepared = True

                mon: dict[str, Any] = {}
                done_ev = threading.Event()

                def _poll():
                    while not done_ev.is_set():
                        lo = mon.get("level_out")
                        if lo is not None and int(lo) in outs:
                            idx = outs.index(int(lo))
                            job["progress"] = round((idx + 1) / max(1, len(outs)) * 0.9, 2)
                            job["message"] = f"Checking {names.get(int(lo), f'Ch {int(lo)+1}')}..."
                        else:
                            job["message"] = f"Playing pink noise across {len(outs)} speakers..."
                        done_ev.wait(0.25)

                poller = threading.Thread(target=_poll, daemon=True)
                poller.start()
                try:
                    res = level_match(
                        rt, cfg, in_dev, fs=fs, seconds=1.2,
                        apply=lambda trims: self._apply_level_trims(rt, cfg, trims),
                        monitor=mon,
                    )
                finally:
                    done_ev.set()
                    poller.join(timeout=1.0)

                if res.get("error"):
                    raise RuntimeError(str(res["error"]))
                probe_dbfs = res.get("probe_dbfs")
                exc_dbfs = self._sweep_level_for_probe(probe_dbfs)
                if exc_dbfs is not None:
                    self._capture["excitation_dbfs"] = exc_dbfs
                levels = res.get("levels_db") or {}
                snrs = res.get("snr_db") or {}
                trims = res.get("trims_db") or {}
                channels = []
                for o in outs:
                    lv = levels.get(o, levels.get(str(o)))
                    sn = snrs.get(o, snrs.get(str(o)))
                    tr = trims.get(o, trims.get(str(o)))
                    channels.append({
                        "out": o,
                        "name": names.get(o, f"Ch {o + 1}"),
                        "level_db": round(float(lv), 1) if lv is not None else None,
                        "snr_db": round(float(sn), 1) if sn is not None else None,
                        "trim_db": round(float(tr), 1) if tr is not None else None,
                    })
                job["progress"] = 1.0
                job["status"] = "done"
                job["message"] = (
                    f"Levels matched ({len(channels)} speakers"
                    + (f", sweep {exc_dbfs:+.0f} dBFS" if exc_dbfs is not None else "")
                    + ")"
                )
                job["result"] = {
                    "channels": channels,
                    "excitation_dbfs": exc_dbfs,
                    "applied": True,
                }
            except Exception as e:
                job["status"] = "error"
                job["error"] = str(e)
                job["message"] = f"Level check failed: {e}"
            finally:
                if prepared:
                    try:
                        rt.measure_release()
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    def start_capture_job(self, body: dict) -> dict:
        from . import plat as _plat
        from .runtime import MeasureParams

        job_id = uuid.uuid4().hex[:10]
        job = {"id": job_id, "status": "running", "progress": 0.0, "message": "Preparing sweep...", "result": None, "error": ""}
        self._jobs[job_id] = job

        def _worker():
            try:
                rt = self.rt()
                cfg = rt.get_config()
                if cfg is None:
                    raise RuntimeError("No speaker routing configured yet -- configure System Setup first.")
                cfg.normalise()
                if self._capture.get("excitation_dbfs") is None:
                    raise RuntimeError(
                        "Run Level Check first so the sweep level is calibrated for your room and amp volume."
                    )
                in_dev = str(body.get("in_device") or "").strip()
                if not in_dev:
                    raise RuntimeError("Select a measurement microphone first.")
                duration = float(body.get("duration") or 4.0)
                fs = int(cfg.fs or 48000)
                measured = sorted([st for st in cfg.strips if st.measure], key=lambda s: s.out)
                if not measured:
                    raise RuntimeError("No measurable output channels in current routing.")
                groups = [[st.out] for st in measured]
                out_dev = (cfg.output_devices() or [cfg.playback_device])[0] if (cfg.output_devices() or cfg.playback_device) else ""
                through_engines = bool(self.host or _plat.IS_LINUX)

                cal_name = str(body.get("cal_file") or "").strip()
                cal_path = str(self._cal_dir() / Path(cal_name).name) if cal_name else ""
                if cal_path and not os.path.isfile(cal_path):
                    cal_path = ""

                params = MeasureParams(
                    out_device=out_dev,
                    in_device=in_dev,
                    n_channels=max(len(cfg.strips), cfg.outputs),
                    groups=groups,
                    fs=fs,
                    duration=duration,
                    ir_seconds=1.0,
                    arrivals=True,
                    through_engines=through_engines,
                    excitation_dbfs=self._capture.get("excitation_dbfs"),
                )
                local_names = {m["name"] for m in self._list_mics(self._local)} if self.host else set()
                use_split = bool(self.host and in_dev in local_names)

                if use_split or not self.host:
                    perm_err = _ensure_macos_mic_permission()
                    if perm_err:
                        raise RuntimeError(perm_err)

                if use_split:
                    from .runtime import measure_split
                    mon: dict[str, Any] = {"stage": "preparing", "play_frac": 0.0}
                    done_ev = threading.Event()

                    def _poll_mon():
                        while not done_ev.is_set():
                            stg = str(mon.get("stage") or "playing")
                            frac = float(mon.get("play_frac") or 0.0)
                            job["progress"] = round(min(0.98, frac), 2)
                            job["message"] = (
                                "Preparing Pi for sweep..."
                                if stg == "preparing"
                                else f"Sweeping {len(groups)} ch on {self.host} (recording locally)..."
                            )
                            done_ev.wait(0.25)

                    poller = threading.Thread(target=_poll_mon, daemon=True)
                    poller.start()
                    try:
                        res = measure_split(rt, params, in_dev, monitor=mon)
                    finally:
                        done_ev.set()
                        poller.join(timeout=1.0)
                    if res.error:
                        raise RuntimeError(res.error)
                    irs = res.irs or {}
                    arrivals = res.arrivals
                    latency_s = res.latency_s
                else:
                    job["message"] = f"Sweeping {len(groups)} channel(s)..."
                    m_jid = rt.start_measure(params)
                    irs, arrivals, latency_s = {}, None, None
                    while True:
                        st = rt.job(m_jid)
                        job["progress"] = round(float(getattr(st, "progress", 0.0) or 0.0), 2)
                        if getattr(st, "message", ""):
                            job["message"] = st.message
                        if st.status == "done":
                            irs = st.irs or {}
                            arrivals = st.arrivals
                            latency_s = st.latency_s
                            break
                        if st.status in ("error", "cancelled"):
                            raise RuntimeError(st.error or f"Measurement {st.status}")
                        time.sleep(0.25)

                self._capture["positions"].append(irs)
                self._capture["groups"] = groups
                self._capture["fs"] = fs
                if arrivals:
                    self._capture["arrivals"] = arrivals
                if latency_s is not None:
                    self._capture["latency_s"] = latency_s
                self._capture["cal_path"] = cal_path
                sub = next((int(s.out) for s in cfg.strips if s.role == "sub"), None)
                self._capture["layout"] = _lay.infer(len(cfg.strips), sub is not None, 2 if sub is None else sub)
                job["progress"] = 1.0
                job["status"] = "done"
                job["message"] = f"Captured position {len(self._capture['positions'])}"
                job["result"] = {"captured_positions": len(self._capture["positions"])}
                return
            except Exception as e:
                job["status"] = "error"
                job["error"] = str(e)
                job["message"] = f"Capture failed: {e}"

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    def _pi_prepare(self, params) -> tuple[bool, bool, str]:
        """Prepare the engine for measurement (on-Pi direct or remote). Returns (prepared, on_pi, err)."""
        from . import plat as _plat
        on_pi = (not self.host and _plat.IS_LINUX)
        if not getattr(params, "through_engines", False):
            return False, on_pi, ""
        if on_pi:
            from . import remote_measure as _rm
            pr = _rm.measure_prepare(params.as_dict())
            err = str(pr.get("error") or "") if isinstance(pr, dict) else ""
            if isinstance(pr, dict) and pr.get("fs"):
                params.path_fs = int(pr["fs"])
            return (not err), True, err
        err = self.rt().measure_prepare(params) or ""
        return (not err), False, err

    def _pi_release(self, prepared: bool, on_pi: bool) -> None:
        if not prepared:
            return
        try:
            if on_pi:
                from . import remote_measure as _rm
                _rm.measure_release()
            else:
                self.rt().measure_release()
        except Exception:
            pass

    @staticmethod
    def _decode_browser_pcm(body: dict, target_fs: int) -> np.ndarray:
        import base64
        pcm_b64 = str(body.get("pcm_b64") or "")
        if not pcm_b64:
            raise RuntimeError("Empty audio upload from browser.")
        raw = base64.b64decode(pcm_b64)
        rec = np.frombuffer(raw, dtype="<f4").astype(np.float64)
        rec_sr = int(body.get("sample_rate") or target_fs)
        if rec_sr != target_fs and rec_sr > 0:
            from math import gcd
            from scipy.signal import resample_poly
            g = gcd(target_fs, rec_sr)
            rec = resample_poly(rec, target_fs // g, rec_sr // g)
        return rec

    def browser_level_start(self, body: dict) -> dict:
        """Prepare the engine and start pink-noise bursts for a browser-mic Level Check."""
        from . import pinknoise as _pn, plat as _plat
        from .runtime import MeasureParams

        rt = self.rt()
        cfg = rt.get_config()
        if cfg is None:
            return {"ok": False, "error": "No speaker routing configured yet -- configure System Setup first."}
        cfg.normalise()
        fs = int(cfg.fs or 48000)
        outs = sorted(int(st.out) for st in cfg.strips if st.acoustic and not st.mute)
        if not outs:
            return {"ok": False, "error": "No active acoustic outputs to check."}
        seconds = float(body.get("seconds") or 1.2)
        gap = float(_pn.LEAD_S)
        req_dbfs = body.get("dbfs")
        dbfs = min(
            float(_pn.MAX_DBFS),
            float(req_dbfs) if req_dbfs is not None else float(_pn.START_DBFS),
        )
        through_engines = bool(self.host or _plat.IS_LINUX)

        params = MeasureParams(
            out_device=cfg.playback_device or "",
            in_device="browser",
            n_channels=max(len(cfg.strips), cfg.outputs),
            groups=[[o] for o in outs],
            fs=fs,
            through_engines=through_engines,
        )
        prepared, on_pi, perr = self._pi_prepare(params)
        if perr:
            return {"ok": False, "error": f"Could not prepare engine for level check: {perr}"}

        spec = {"outputs": outs, "fs": fs, "dbfs": dbfs, "seconds": seconds, "gap": gap}
        play_res: dict[str, Any] = {}

        def _play():
            time.sleep(0.35)
            try:
                if on_pi:
                    from . import remote_measure as _rm
                    play_res["r"] = _rm.play_noise_multi(spec) or {}
                else:
                    play_res["r"] = rt.play_noise_multi(spec) or {}
            except Exception as e:
                play_res["r"] = {"error": str(e)}

        th = threading.Thread(target=_play, daemon=True)
        th.start()
        span = _pn.LEAD_S + len(outs) * (seconds + gap) + _pn.LEAD_S
        self._browser_lvl = {
            "cfg": cfg, "outs": outs, "fs": fs, "seconds": seconds, "gap": gap,
            "dbfs": dbfs, "prepared": prepared, "on_pi": on_pi, "thread": th, "play_res": play_res,
        }
        return {
            "ok": True, "fs": fs, "dbfs": dbfs,
            "record_s": round(span + 2.5, 2), "n_channels": len(outs),
        }

    def browser_level_upload(self, body: dict) -> dict:
        """Analyse browser-recorded pink-noise bursts via `pipeline.analyze_level_recording`."""
        from . import pinknoise as _pn, pipeline as _pipe

        sess = self._browser_lvl
        self._browser_lvl = None
        if not sess:
            return {"ok": False, "error": "No active browser level-check session."}
        rt = self.rt()
        released = False

        def _release_once() -> None:
            nonlocal released
            if not released:
                released = True
                self._pi_release(bool(sess.get("prepared")), bool(sess.get("on_pi")))

        try:
            sess["thread"].join(timeout=20.0)
            r = sess["play_res"].get("r") or {}
            if r.get("error"):
                return {"ok": False, "error": f"Pink-noise playback failed: {r['error']}"}
            slots = {int(k): (int(v[0]), int(v[1])) for k, v in (r.get("slots") or {}).items()}
            bands = {int(k): (float(v[0]), float(v[1])) for k, v in (r.get("bands") or {}).items()}
            if not slots:
                return {"ok": False, "error": "Engine did not report level-check burst slots."}

            fs = int(sess["fs"])
            dbfs = float(sess.get("dbfs", _pn.START_DBFS))
            rec = self._decode_browser_pcm(body, fs)
            cfg = sess["cfg"]
            roles = {int(st.out): getattr(st, "role", "main") for st in cfg.strips}
            names = {int(st.out): st.name for st in cfg.strips}

            analyzed = _pipe.analyze_level_recording(
                rec, fs, list(sess["outs"]), slots,
                seconds=float(r.get("burst_s", sess["seconds"])),
                gap=float(sess["gap"]),
                dbfs=dbfs, roles=roles, bands=bands, names=names,
            )
            if analyzed.get("retry_dbfs") is not None:
                return {
                    "ok": True,
                    "retry_dbfs": analyzed["retry_dbfs"],
                    "weak": analyzed.get("weak") or [],
                }

            # Release measurement hold before persisting trims so put_config hot-swaps cleanly
            _release_once()
            apply_err = self._apply_level_trims(rt, cfg, analyzed["trims"])
            exc_dbfs = self._sweep_level_for_probe(dbfs)
            if exc_dbfs is not None:
                self._capture["excitation_dbfs"] = exc_dbfs
            return {
                "ok": True,
                "channels": analyzed["channels"],
                "excitation_dbfs": exc_dbfs,
                "applied": not bool(apply_err),
                "apply_error": apply_err,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            _release_once()

    def browser_capture_start(self, body: dict) -> dict:
        """Prepare the engine and start playing the staggered sweep for a browser-mic recording."""
        from . import plat as _plat
        from .runtime import MeasureParams
        from .sweep import make_sweep, staggered_excitation

        rt = self.rt()
        cfg = rt.get_config()
        if cfg is None:
            return {"ok": False, "error": "No speaker routing configured yet -- configure System Setup first."}
        cfg.normalise()
        if self._capture.get("excitation_dbfs") is None:
            return {
                "ok": False,
                "error": "Run Level Check first so the sweep level is calibrated for your room and amp volume.",
            }
        duration = float(body.get("duration") or 4.0)
        fs = int(cfg.fs or 48000)
        measured = sorted([st for st in cfg.strips if st.measure], key=lambda s: s.out)
        if not measured:
            return {"ok": False, "error": "No measurable output channels in current routing."}
        groups = [[st.out] for st in measured]
        out_dev = (cfg.output_devices() or [cfg.playback_device])[0] if (cfg.output_devices() or cfg.playback_device) else ""
        through_engines = bool(self.host or _plat.IS_LINUX)
        cal_name = str(body.get("cal_file") or "").strip()
        cal_path = str(self._cal_dir() / Path(cal_name).name) if cal_name else ""
        if cal_path and not os.path.isfile(cal_path):
            cal_path = ""

        params = MeasureParams(
            out_device=out_dev,
            in_device="browser",
            n_channels=max(len(cfg.strips), cfg.outputs),
            groups=groups,
            fs=fs,
            duration=duration,
            ir_seconds=1.0,
            arrivals=True,
            through_engines=through_engines,
            excitation_dbfs=self._capture.get("excitation_dbfs"),
        )
        prepared, on_pi_direct, perr = self._pi_prepare(params)
        if perr:
            return {"ok": False, "error": f"Could not prepare engine for sweep: {perr}"}

        sweep = make_sweep(duration=params.duration, fs=params.fs, f2=params.usable_f2())
        lead_s = 2.0 if through_engines else 0.5
        sched = staggered_excitation(sweep, params.n_channels, params.groups, lead=lead_s)
        duration_s = float(len(sched.buffer)) / float(sweep.fs)

        play_err = {"e": ""}

        def _play():
            time.sleep(0.35)
            if on_pi_direct:
                from . import remote_measure as _rm
                r = _rm.play_sweep(params.as_dict())
                play_err["e"] = str(r.get("error") or "") if isinstance(r, dict) else ""
            else:
                play_err["e"] = rt.play_sweep(params) or ""

        th = threading.Thread(target=_play, daemon=True)
        th.start()
        self._browser_cap = {
            "params": params, "groups": groups, "fs": sweep.fs, "cal_path": cal_path,
            "prepared": prepared, "on_pi_direct": on_pi_direct,
            "thread": th, "play_err": play_err, "cfg": cfg,
            "sweep": sweep, "sched": sched,
        }
        return {
            "ok": True,
            "fs": int(sweep.fs),
            "duration_s": round(duration_s, 2),
            "record_s": round(duration_s + 2.5, 2),
            "n_channels": len(groups),
        }

    def browser_capture_upload(self, body: dict) -> dict:
        """Receive raw float32 PCM from the browser mic, deconvolve via `pipeline`, and append a seat."""
        from . import layouts as _lay, pipeline as _pipe

        sess = self._browser_cap
        self._browser_cap = None
        if not sess:
            return {"ok": False, "error": "No active browser capture session."}
        try:
            sess["thread"].join(timeout=15.0)
            if sess["play_err"]["e"]:
                return {"ok": False, "error": f"Sweep playback failed: {sess['play_err']['e']}"}
            fs = int(sess["fs"])
            rec = self._decode_browser_pcm(body, fs)
            irs, arrivals = _pipe.analyze_sweep_recording(
                rec, sess["sweep"], sess["sched"], fs,
                ir_seconds=float(sess["params"].ir_seconds), return_arrivals=True,
            )
            self._capture["positions"].append(irs)
            self._capture["groups"] = sess["groups"]
            self._capture["fs"] = fs
            if arrivals:
                self._capture["arrivals"] = arrivals
            self._capture["cal_path"] = sess["cal_path"]
            cfg = sess["cfg"]
            sub = next((int(s.out) for s in cfg.strips if s.role == "sub"), None)
            self._capture["layout"] = _lay.infer(len(cfg.strips), sub is not None, 2 if sub is None else sub)
            return {"ok": True, "captured_positions": len(self._capture["positions"])}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            self._pi_release(bool(sess.get("prepared")), bool(sess.get("on_pi_direct")))

    # ---- Verify Correction & Closed-Loop Refinement -------------------------

    def _score_verify(self, irs: dict, groups: list, fs: int, cal_path: str,
                      tgt_name: str, role_by_ch: dict) -> dict:
        """Score a corrected re-measurement via `pipeline.score_verification` and update session state."""
        from . import pipeline as _pipe

        hp_by_ch: dict[int, float] = {}
        try:
            cfg = self.rt().get_config()
            if cfg is not None:
                cfg.normalise()
                hp_by_ch = {
                    int(s.out): float(s.highpass.freq or 0.0)
                    for s in cfg.strips
                    if s.highpass is not None
                }
        except Exception:
            pass

        last = self._last_design or {}
        prev_best = last.get("best_score") if last.get("best_score") is not None else last.get("best_dev_target")
        scored = _pipe.score_verification(
            irs, groups, fs,
            cal_path=cal_path,
            target_name=tgt_name,
            role_by_ch=role_by_ch,
            highpass_hz_by_ch=hp_by_ch,
            predicted_corrs=last.get("corrs"),
            prev_best_dev=prev_best,
        )
        dev_target = scored["dev_target"]
        dev_sum = scored["dev_sum"]
        score_now = dev_sum if dev_sum is not None else dev_target
        verdict = scored["verdict"]
        reverted = False

        if self._last_design is not None and score_now is not None:
            from .tune import CONVERGED_DB, REGRESSED_DB
            if prev_best is not None:
                delta = prev_best - score_now
                if delta >= CONVERGED_DB:
                    verdict = "improved"
                elif delta < -REGRESSED_DB:
                    verdict = "regressed"
                else:
                    verdict = "converged"
            if prev_best is None or score_now < prev_best:
                self._last_design["best_score"] = score_now
                self._last_design["best_dev_target"] = dev_target
                self._last_design["best_corrs"] = dict(self._last_design["corrs"])
                self._last_design["best_meta"] = dict(self._last_design["meta"])
            elif verdict == "regressed" and self._last_design.get("best_corrs"):
                # Automatic safeguard: revert to the best pass and reload on engine
                self._last_design["corrs"] = dict(self._last_design["best_corrs"])
                self._last_design["meta"] = dict(self._last_design["best_meta"])
                save_nm = str(self._last_design.get("save_name") or "").strip()
                if save_nm:
                    try:
                        _store.save_profile(
                            save_nm, self._last_design["corrs"], self._last_design["meta"],
                            lf_modes=self._last_design.get("lf_modes"),
                        )
                        if self.host:
                            transfer(self._local, self.rt(), save_nm, play=True)
                        else:
                            self.rt().play(save_nm)
                    except Exception:
                        pass
                reverted = True

        self._last_verify = {
            "achieved": scored["achieved"],
            "dev_target": dev_target,
            "dev_sum": dev_sum,
            "sub_band_err_db": scored.get("sub_band_err_db"),
            "residual": scored["residual"],
            "verdict": verdict,
            "curve": scored["curve"],
            "target": tgt_name,
            "fs": fs,
        }
        try:
            tp = self.rt().transport()
            vdir = Path(_store.home()) / "verify"
            vdir.mkdir(parents=True, exist_ok=True)
            snap = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "profile": str(getattr(tp, "profile", "") or ""),
                "mode": str(getattr(tp, "mode", "") or ""),
                "target": tgt_name,
                "fs": int(fs),
                "groups": groups,
                "cal_path": cal_path,
                "cal_loaded": scored.get("cal_loaded"),
                "dev_target": dev_target,
                "dev_sum": dev_sum,
                "sub_band_err_db": scored.get("sub_band_err_db"),
                "residual": scored["residual"],
                "verdict": verdict,
                "reverted": reverted,
                "avg_bands": scored.get("avg_bands"),
                "sum_bands": scored.get("sum_bands"),
                "per_channel": scored.get("per_channel"),
                "curve": scored["curve"],
            }
            (vdir / "last_verify.json").write_text(json.dumps(snap, indent=2), encoding="utf-8")
            # Persist verified Full System curve onto the active profile's meta.json for Library display
            prof_nm = snap["profile"]
            if prof_nm:
                mp = Path(_store.home()) / "profiles" / _store.safe_name(prof_nm) / "meta.json"
                if mp.is_file():
                    mdata = json.loads(mp.read_text(encoding="utf-8"))
                    mdata["verified"] = {
                        "timestamp": snap["timestamp"],
                        "dev_sum": dev_sum,
                        "dev_target": dev_target,
                        "curve": scored["curve"],
                    }
                    mp.write_text(json.dumps(mdata, indent=2), encoding="utf-8")
            print(
                f"  verify: profile={snap['profile']!r} cal={snap['cal_loaded']} "
                f"dev_target={dev_target} dev_sum={dev_sum} sub_err={scored.get('sub_band_err_db')} "
                f"verdict={verdict} reverted={reverted}",
                flush=True,
            )
        except Exception:
            pass
        return {
            "ok": True,
            "dev_target": dev_target,
            "dev_sum": dev_sum,
            "sub_band_err_db": scored.get("sub_band_err_db"),
            "residual": scored["residual"],
            "verdict": verdict,
            "reverted": reverted,
            "can_refine": bool(self._last_design and scored["achieved"]),
            "refine_passes": int((self._last_design or {}).get("refine_passes", 0)),
            "curve": scored["curve"],
        }

    def start_verify_job(self, body: dict) -> dict:
        """Re-measure through the active correction using an Engine Mic (local or split)."""
        from . import plat as _plat
        from .runtime import MeasureParams

        job_id = uuid.uuid4().hex[:10]
        job = {"id": job_id, "status": "running", "progress": 0.0, "message": "Preparing verification sweep...", "result": None, "error": ""}
        self._jobs[job_id] = job

        def _worker():
            try:
                rt = self.rt()
                cfg = rt.get_config()
                if cfg is None:
                    raise RuntimeError("No speaker routing configured yet.")
                cfg.normalise()
                in_dev = str(body.get("in_device") or "").strip()
                if not in_dev:
                    raise RuntimeError("Select a measurement microphone first.")
                measured = sorted([st for st in cfg.strips if st.measure], key=lambda s: s.out)
                if not measured:
                    raise RuntimeError("No measurable output channels in current routing.")
                outs = [st.out for st in measured]
                groups = [[o] for o in outs] + ([outs] if len(outs) > 1 else [])
                fs = int(cfg.fs or 48000)
                duration = float(body.get("duration") or 4.0)
                tgt_name = str(body.get("target") or (self._last_design or {}).get("tgt_name") or "Vocal clarity")
                cal_name = str(body.get("cal_file") or "").strip()
                cal_path = str(self._cal_dir() / Path(cal_name).name) if cal_name else str((self._last_design or {}).get("cal_path") or "")
                out_dev = (cfg.output_devices() or [cfg.playback_device])[0] if (cfg.output_devices() or cfg.playback_device) else ""
                through_engines = bool(self.host or _plat.IS_LINUX)
                exc = self._capture.get("excitation_dbfs")
                params = MeasureParams(
                    out_device=out_dev,
                    in_device=in_dev,
                    n_channels=max(len(cfg.strips), cfg.outputs),
                    groups=groups,
                    fs=fs,
                    duration=duration,
                    ir_seconds=1.0,
                    arrivals=False,
                    through_engines=through_engines,
                    include_correction=True,
                    excitation_dbfs=exc if exc is not None else -26.0,
                )
                local_names = {m["name"] for m in self._list_mics(self._local)} if self.host else set()
                use_split = bool(self.host and in_dev in local_names)
                if use_split or not self.host:
                    perm_err = _ensure_macos_mic_permission()
                    if perm_err:
                        raise RuntimeError(perm_err)
                if use_split:
                    from .runtime import measure_split
                    mon: dict[str, Any] = {"stage": "preparing", "play_frac": 0.0}
                    done_ev = threading.Event()
                    def _poll():
                        while not done_ev.is_set():
                            job["progress"] = round(min(0.95, float(mon.get("play_frac") or 0.0)), 2)
                            job["message"] = f"Verifying ({mon.get('stage') or 'sweeping'})..."
                            done_ev.wait(0.2)
                    poller = threading.Thread(target=_poll, daemon=True)
                    poller.start()
                    try:
                        res = measure_split(rt, params, in_dev, monitor=mon)
                    finally:
                        done_ev.set()
                        poller.join(timeout=1.0)
                    if res.error:
                        raise RuntimeError(res.error)
                    irs = res.irs or {}
                else:
                    job["message"] = f"Verifying {len(groups)} group(s) through active correction..."
                    m_jid = rt.start_measure(params)
                    irs = {}
                    while True:
                        st = rt.job(m_jid)
                        job["progress"] = round(min(0.95, float(st.progress or 0.0)), 2)
                        job["message"] = st.message or "Verifying through active correction..."
                        if st.status == "done":
                            irs = st.irs or {}
                            break
                        if st.status in ("error", "cancelled"):
                            raise RuntimeError(st.error or f"Verification {st.status}")
                        time.sleep(0.25)

                role_by_ch = {int(s.out): str(s.role) for s in cfg.strips}
                scored = self._score_verify(irs, groups, fs, cal_path, tgt_name, role_by_ch)
                job["progress"] = 1.0
                job["status"] = "done"
                job["message"] = f"Verified: {scored['dev_target']} dB RMS from target"
                job["result"] = scored
            except Exception as e:
                job["status"] = "error"
                job["error"] = str(e)
                job["message"] = f"Verify failed: {e}"

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id}

    def browser_verify_start(self, body: dict) -> dict:
        """Start a corrected verification sweep (per speaker + acoustic sum) for a browser mic."""
        from . import plat as _plat
        from .runtime import MeasureParams
        from .sweep import make_sweep, staggered_excitation

        rt = self.rt()
        cfg = rt.get_config()
        if cfg is None:
            return {"ok": False, "error": "No speaker routing configured yet."}
        cfg.normalise()
        measured = sorted([st for st in cfg.strips if st.measure], key=lambda s: s.out)
        if not measured:
            return {"ok": False, "error": "No measurable output channels in current routing."}
        outs = [st.out for st in measured]
        groups = [[o] for o in outs] + ([outs] if len(outs) > 1 else [])
        duration = float(body.get("duration") or 3.0)
        fs = int(cfg.fs or 48000)
        tgt_name = str(body.get("target") or (self._last_design or {}).get("tgt_name") or "Vocal clarity")
        cal_name = str(body.get("cal_file") or "").strip()
        cal_path = str(self._cal_dir() / Path(cal_name).name) if cal_name else str((self._last_design or {}).get("cal_path") or "")
        out_dev = (cfg.output_devices() or [cfg.playback_device])[0] if (cfg.output_devices() or cfg.playback_device) else ""
        through_engines = bool(self.host or _plat.IS_LINUX)
        exc = self._capture.get("excitation_dbfs")
        params = MeasureParams(
            out_device=out_dev,
            in_device="browser",
            n_channels=max(len(cfg.strips), cfg.outputs),
            groups=groups,
            fs=fs,
            duration=duration,
            ir_seconds=1.0,
            arrivals=False,
            through_engines=through_engines,
            include_correction=True,
            excitation_dbfs=exc if exc is not None else -26.0,
        )
        prepared, on_pi_direct, perr = self._pi_prepare(params)
        if perr:
            return {"ok": False, "error": f"Could not prepare engine for verification: {perr}"}

        sweep = make_sweep(duration=params.duration, fs=params.fs, f2=params.usable_f2())
        lead_s = 2.0 if through_engines else 0.5
        sched = staggered_excitation(sweep, params.n_channels, params.groups, lead=lead_s)
        duration_s = float(len(sched.buffer)) / float(sweep.fs)
        play_err = {"e": ""}

        def _play():
            time.sleep(0.35)
            if on_pi_direct:
                from . import remote_measure as _rm
                r = _rm.play_sweep(params.as_dict())
                play_err["e"] = str(r.get("error") or "") if isinstance(r, dict) else ""
            else:
                play_err["e"] = rt.play_sweep(params) or ""

        th = threading.Thread(target=_play, daemon=True)
        th.start()
        self._browser_ver = {
            "params": params, "groups": groups, "fs": sweep.fs, "cal_path": cal_path,
            "tgt_name": tgt_name, "prepared": prepared, "on_pi_direct": on_pi_direct,
            "thread": th, "play_err": play_err, "cfg": cfg, "sweep": sweep, "sched": sched,
        }
        return {
            "ok": True,
            "fs": int(sweep.fs),
            "duration_s": round(duration_s, 2),
            "record_s": round(duration_s + 2.5, 2),
            "n_channels": len(groups),
        }

    def browser_verify_upload(self, body: dict) -> dict:
        """Deconvolve via `pipeline.analyze_sweep_recording` and score a verification sweep."""
        from . import pipeline as _pipe

        sess = self._browser_ver
        self._browser_ver = None
        if not sess:
            return {"ok": False, "error": "No active browser verification session."}
        try:
            sess["thread"].join(timeout=20.0)
            if sess["play_err"]["e"]:
                return {"ok": False, "error": f"Verification sweep failed: {sess['play_err']['e']}"}
            fs = int(sess["fs"])
            rec = self._decode_browser_pcm(body, fs)
            irs, _ = _pipe.analyze_sweep_recording(
                rec, sess["sweep"], sess["sched"], fs,
                ir_seconds=float(sess["params"].ir_seconds), return_arrivals=False,
            )
            role_by_ch = {int(s.out): str(s.role) for s in sess["cfg"].strips}
            return self._score_verify(irs, sess["groups"], fs, sess["cal_path"], sess["tgt_name"], role_by_ch)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        finally:
            self._pi_release(bool(sess.get("prepared")), bool(sess.get("on_pi_direct")))

    def refine_from_verify(self, body: dict) -> dict:
        """Fold the measured verification residual back into the last designed profile via `pipeline`."""
        from . import pipeline as _pipe

        last = self._last_design
        ver = self._last_verify
        if not last or not ver or not ver.get("achieved"):
            return {"ok": False, "error": "Generate a profile and run Verify first before refining."}

        tgt_name = str(body.get("target") or last.get("tgt_name") or "Vocal clarity")
        refined, ba, changes = _pipe.refine_profile(
            last["corrs"],
            ver["achieved"],
            target_name=tgt_name,
            max_boost_db=float(last.get("max_boost", 6.0)),
            no_boost_mask=last.get("mask_by_ch") or None,
            damping=float(body["damping"]) if "damping" in body and body["damping"] is not None else None,
            n_positions=int(last.get("n_positions", 1)),
            role_by_ch=last.get("role_by_ch") or {},
            name_by_ch=last.get("name_by_ch") or {},
            sub_band_err_db=ver.get("sub_band_err_db"),
        )
        last["corrs"] = refined
        last["refine_passes"] = int(last.get("refine_passes", 0)) + 1
        meta_out = dict(last["meta"])
        meta_out["ba"] = ba
        meta_out["refine_passes"] = last["refine_passes"]
        last["meta"] = meta_out

        save_name = str(body.get("save_name") or last.get("save_name") or "").strip()
        pushed = False
        push_err = ""
        if save_name:
            _store.save_profile(save_name, refined, meta_out, lf_modes=last.get("lf_modes"))
            last["save_name"] = save_name
            self._sync_cache = (0.0, "", {})
            if self.host:
                push_err = transfer(self._local, self.rt(), save_name, play=True) or ""
                pushed = not push_err
            else:
                try:
                    self.rt().play(save_name)
                    pushed = True
                except Exception as e:
                    push_err = str(e)
            self._sync_cache = (0.0, "", {})

        max_adj = max((c["max_db"] for c in changes), default=0.0)
        return {
            "ok": True,
            "saved": save_name,
            "pushed": pushed,
            "push_error": push_err,
            "refine_passes": last["refine_passes"],
            "max_trim_db": round(float(max_adj), 2),
            "changes": changes,
            "before_after": ba,
        }

    def measure_save(self, body: dict) -> dict:
        parent = str(body.get("parent") or "").strip()
        note = str(body.get("note") or "").strip()
        name = str(body.get("name") or "").strip()
        series = ""
        version: int | None = None
        if parent and parent in _store.list_measurements():
            suggested, series, version = _store.next_revision_info(parent)
            if not name:
                name = suggested
        if not name:
            return {"ok": False, "error": "Enter a name for this measurement"}
        if not self._capture["positions"]:
            return {"ok": False, "error": "Capture at least one seat position first"}
        _store.save_measurement(
            name,
            self._capture["positions"],
            self._capture["groups"],
            self._capture["arrivals"],
            self._capture["fs"],
            cal_path=self._capture["cal_path"] or None,
            latency_s=self._capture["latency_s"],
            layout=self._capture["layout"],
            series=series or name,
            version=version or 1,
            parent=parent,
            note=note,
        )
        return {
            "ok": True,
            "name": name,
            "measurements": _store.list_measurements(),
            "measurement_metas": _store.list_measurement_metas(),
        }

    # ---- Room acoustic model ------------------------------------------------

    def _cached_room_clues(self, sel_meas: str) -> tuple[dict | None, list[int]]:
        """Cache extracted measurement clues by (name, mtime) so dragging pieces is instant."""
        if not sel_meas:
            return None, []
        cache = getattr(self, "_room_clues_cache", None)
        if cache is None:
            cache = {}
            self._room_clues_cache = cache
        mp = os.path.join(_store.home(), "measurements", sel_meas + ".npz")
        try:
            mtime = os.path.getmtime(mp)
        except OSError:
            return None, []
        hit = cache.get(sel_meas)
        if hit and hit[0] == mtime:
            return hit[1], hit[2]
        try:
            positions, groups, raw_arr, fs, _cal, lat = _store.load_measurement(sel_meas)
            arr_by_ch = {
                int(groups[gi][0]): val
                for gi, val in (raw_arr or {}).items()
                if gi < len(groups) and len(groups[gi]) == 1
            }
            clues = _room._extract_measurement_clues(positions, groups, arr_by_ch, int(fs), lat)
            chans = sorted(int(g[0]) for g in groups if len(g) == 1)
            cache[sel_meas] = (mtime, clues, chans)
            return clues, chans
        except Exception:
            return None, []

    def _resolve_room_context(self, profile: str = "", measurement: str = "") -> tuple[str, str, list[dict], dict | None]:
        """Resolve (selected_profile, selected_measurement, active_speakers, cached_clues)."""
        profiles = _store.list_profiles()
        measurements = _store.list_measurements()
        sel_prof = str(profile or "").strip()
        sel_meas = str(measurement or "").strip()

        # Default to active transport profile -> first profile -> latest measurement
        if not sel_prof and not sel_meas:
            try:
                tp = self.rt().transport()
                if tp and getattr(tp, "profile", "") and tp.profile in profiles:
                    sel_prof = tp.profile
            except Exception:
                pass
            if not sel_prof and profiles:
                sel_prof = profiles[0]
            elif not sel_prof and measurements:
                sel_meas = measurements[-1]

        channels: list[int] = []
        layout_key: str | None = None
        if sel_prof and sel_prof in profiles:
            meta = _store.profile_meta(sel_prof)
            ch_dict = meta.get("channels") if isinstance(meta.get("channels"), dict) else {}
            channels = sorted(int(k) for k in ch_dict.keys() if str(k).isdigit())
            src = str(meta.get("source") or "").strip()
            if not sel_meas and src and src in measurements:
                sel_meas = src
            if meta.get("layout"):
                layout_key = str(meta.get("layout"))

        clues = None
        if sel_meas and sel_meas in measurements:
            if not layout_key:
                ml = _store.measurement_layout(sel_meas)
                if ml:
                    layout_key = ml
            clues, meas_chans = self._cached_room_clues(sel_meas)
            if not channels:
                channels = meas_chans

        # Cache host strip map for 5s to avoid blocking drag-save on LAN round-trips
        now = time.monotonic()
        scache = getattr(self, "_room_strips_cache", (0.0, "", []))
        if scache[1] == self.host and (now - scache[0]) < 5.0:
            hw_strips = scache[2]
        else:
            hw_strips = []
            try:
                cfg = self.rt().get_config()
                if cfg is not None:
                    hw_strips = [
                        {"out": s.out, "name": s.name, "role": s.role}
                        for s in (getattr(cfg, "strips", None) or [])
                    ]
            except Exception:
                pass
            self._room_strips_cache = (now, self.host, hw_strips)

        if not channels and hw_strips:
            channels = [int(s["out"]) for s in hw_strips]

        active_speakers = _room.resolve_speaker_set(channels, hw_strips=hw_strips, layout_key=layout_key)
        return sel_prof, sel_meas, active_speakers, clues

    def _attach_room_compare(self, analysis: dict, norm_room: dict, active_speakers: list[dict],
                             sel_meas: str, compare: str) -> dict:
        cmp_name = str(compare or "").strip()
        if cmp_name and cmp_name != sel_meas and cmp_name in _store.list_measurements():
            base_clues, _ = self._cached_room_clues(cmp_name)
            if base_clues is not None:
                base_analysis = _room.analyze_room(norm_room, active_speakers, clues=base_clues)
                analysis = _room.compare_room_analyses(analysis, base_analysis, baseline_name=cmp_name)
        analysis["compare_measurement"] = cmp_name if (cmp_name and cmp_name != sel_meas) else ""
        analysis["revisions"] = _store.series_revisions(sel_meas) if sel_meas else []
        analysis["measurement_metas"] = _store.list_measurement_metas()
        return analysis

    def room_get(self, profile: str = "", measurement: str = "", compare: str = "") -> dict:
        raw = _store.load_room() or _room.default_room()
        sel_prof, sel_meas, active_speakers, clues = self._resolve_room_context(profile, measurement)
        analysis = _room.analyze_room(raw, active_speakers, clues=clues)
        analysis = self._attach_room_compare(analysis, analysis["room"], active_speakers, sel_meas, compare)
        analysis["selected_profile"] = sel_prof
        analysis["selected_measurement"] = sel_meas
        analysis["profiles"] = _store.list_profiles()
        analysis["measurements"] = _store.list_measurements()
        return analysis

    def room_update(self, body: dict) -> dict:
        raw = body.get("room") if isinstance(body.get("room"), dict) else (_store.load_room() or _room.default_room())
        norm = _room.normalize_room(raw)
        if body.get("save", True):
            _store.save_room(norm)
        sel_prof, sel_meas, active_speakers, clues = self._resolve_room_context(
            str(body.get("profile") or ""),
            str(body.get("measurement") or ""),
        )
        analysis = _room.analyze_room(norm, active_speakers, clues=clues)
        analysis = self._attach_room_compare(
            analysis, norm, active_speakers, sel_meas, str(body.get("compare") or "")
        )
        analysis["selected_profile"] = sel_prof
        analysis["selected_measurement"] = sel_meas
        analysis["profiles"] = _store.list_profiles()
        analysis["measurements"] = _store.list_measurements()
        analysis["saved"] = bool(body.get("save", True))
        return analysis


def handle_api_get(bridge: AppBridge, path: str, qs: dict) -> tuple[int, Any] | None:
    if path == "/api/app/state":
        return 200, bridge.app_state(refresh_sync=qs.get("refresh") == ["1"])
    if path == "/api/app/discover":
        from . import discover as _disc
        return 200, {"agents": _disc.find_agents(timeout=2.0) or []}
    if path == "/api/app/live":
        return 200, bridge.live_telemetry()
    if path == "/api/app/routing":
        return 200, bridge.routing_get()
    if path == "/api/app/bluetooth":
        return 200, bridge.bluetooth_state()
    if path == "/api/app/profiles":
        return 200, {"profiles": bridge.list_profiles(refresh_sync=qs.get("refresh") == ["1"])}
    if path.startswith("/api/app/profiles/") and path.endswith("/curves"):
        nm = urllib.parse.unquote(path[len("/api/app/profiles/"):-len("/curves")])
        return 200, bridge.profile_curves(nm)
    if path == "/api/app/target":
        return 200, bridge.target_curve((qs.get("name") or [""])[0])
    if path == "/api/app/measurements":
        return 200, {"measurements": _store.list_measurements()}
    if path.startswith("/api/app/measurements/"):
        nm = urllib.parse.unquote(path[len("/api/app/measurements/"):])
        return 200, bridge.measurement_detail(nm)
    if path == "/api/app/measure/setup":
        return 200, bridge.measure_setup()
    if path == "/api/app/room":
        return 200, bridge.room_get(
            profile=(qs.get("profile") or [""])[0],
            measurement=(qs.get("measurement") or [""])[0],
            compare=(qs.get("compare") or [""])[0],
        )
    if path.startswith("/api/app/jobs/"):
        jid = path[len("/api/app/jobs/"):]
        j = bridge._jobs.get(jid)
        return (200, j) if j else (404, {"error": "not found"})
    if path == "/api/app/measure/job":
        return 200, bridge.rt().job() or {}
    return None


def handle_api_post(bridge: AppBridge, path: str, body: dict) -> tuple[int, Any] | None:
    if path == "/api/app/host":
        return 200, bridge.set_host(str(body.get("host") or ""))
    if path == "/api/app/playback/mode":
        mode = str(body.get("mode") or "corrected")
        prof = str(body.get("profile") or "").strip()
        rt = bridge.rt()
        if mode == "stop":
            res = rt.stop()
        elif mode == "passthrough":
            res = rt.passthrough()
        elif prof:
            res = rt.play(prof)
        else:
            tp = rt.transport()
            res = rt.play(tp.profile) if tp.profile else "No profile selected"
        err = res.error if hasattr(res, "error") else (str(res) if res else "")
        return 200, {"ok": not err, "error": err or ""}
    if path == "/api/app/playback/volume":
        db = float(body.get("volume_db", -20.0))
        res = bridge.rt().set_volume(db)
        err = res.error if hasattr(res, "error") else (str(res) if res else "")
        return 200, {"ok": not err, "error": err or ""}
    if path == "/api/app/playback/steer":
        return 200, bridge.set_surround_steer(bool(body.get("enabled", False)))
    if path == "/api/app/playback/loudness":
        return 200, bridge.set_loudness(
            bool(body.get("enabled", False)),
            float(body.get("ref_db", -20.0)),
            str(body.get("profile") or ""),
        )
    if path == "/api/app/bluetooth/discoverable":
        return 200, bridge.bluetooth_discoverable(bool(body.get("on", True)))
    if path == "/api/app/bluetooth/forget":
        return 200, bridge.bluetooth_forget(str(body.get("mac") or ""))
    if path == "/api/app/routing":
        return 200, bridge.routing_put(body.get("config") or {})
    if path == "/api/app/routing/preset":
        return 200, bridge.routing_preset(body)
    if path == "/api/app/routing/test":
        err = bridge.test_tone(body)
        return 200, {"ok": not err, "error": err or ""}
    if path == "/api/app/profiles/push":
        nm = str(body.get("name") or "")
        play = bool(body.get("play", True))
        err = transfer(bridge._local, bridge.rt(), nm, play=play)
        bridge._sync_cache = (0.0, "", {})
        return 200, {"ok": not err, "error": err or "", "profiles": bridge.list_profiles(refresh_sync=True)}
    if path == "/api/app/measurements/delete":
        nm = str(body.get("name") or "").strip()
        if not nm:
            return 400, {"ok": False, "error": "Missing measurement name"}
        _store.delete_measurement(nm)
        return 200, {"ok": True, "measurements": _store.list_measurements()}
    if path == "/api/app/profiles/delete":
        nm = str(body.get("name") or "")
        _store.delete_profile(nm)
        if body.get("on_remote") and bridge.host:
            bridge.rt().delete_profile(nm)
        bridge._sync_cache = (0.0, "", {})
        return 200, {"ok": True, "profiles": bridge.list_profiles(refresh_sync=True)}
    if path == "/api/app/design":
        return 200, bridge.start_design_job(body)
    if path == "/api/app/measure/cal":
        return 200, bridge.measure_upload_cal(str(body.get("filename") or ""), str(body.get("content") or ""))
    if path == "/api/app/measure/level_check":
        return 200, bridge.start_level_check_job(body)
    if path == "/api/app/measure/capture":
        return 200, bridge.start_capture_job(body)
    if path == "/api/app/measure/browser_level_start":
        return 200, bridge.browser_level_start(body)
    if path == "/api/app/measure/browser_level_upload":
        return 200, bridge.browser_level_upload(body)
    if path == "/api/app/measure/browser_start":
        return 200, bridge.browser_capture_start(body)
    if path == "/api/app/measure/browser_upload":
        return 200, bridge.browser_capture_upload(body)
    if path == "/api/app/measure/save":
        return 200, bridge.measure_save(body)
    if path == "/api/app/measure/clear":
        return 200, bridge.measure_clear()
    if path == "/api/app/measure/cancel":
        bridge.rt().cancel()
        return 200, {"ok": True}
    if path == "/api/app/verify/start":
        return 200, bridge.start_verify_job(body)
    if path == "/api/app/verify/browser_start":
        return 200, bridge.browser_verify_start(body)
    if path == "/api/app/verify/browser_upload":
        return 200, bridge.browser_verify_upload(body)
    if path == "/api/app/verify/refine":
        return 200, bridge.refine_from_verify(body)
    if path == "/api/app/room":
        return 200, bridge.room_update(body)
    return None


def spa_asset(path: str) -> tuple[bytes, str] | None:
    """Resolve a built SPA file from ui/dist, or None if ui/dist is absent."""
    if not (_DIST_DIR / "index.html").is_file():
        return None
    rel = "index.html" if path in ("", "/") else path.lstrip("/")
    fp = (_DIST_DIR / rel).resolve()
    if not str(fp).startswith(str(_DIST_DIR.resolve())) or not fp.is_file():
        if path.startswith("/assets/"):
            return None
        fp = _DIST_DIR / "index.html"
    ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
    return fp.read_bytes(), ctype


def _make_handler(bridge: AppBridge):
    from .mcp_server import McpServer

    mcp = McpServer(bridge)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return  # quiet by default

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_mcp(self, method: str, raw_body: bytes = b"") -> None:
            status, payload, hdrs = mcp.handle_http(method, raw_body, self.headers)
            self.send_response(status)
            for k, v in hdrs.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if payload:
                self.wfile.write(payload)

        def _read_bytes(self) -> bytes:
            n = int(self.headers.get("Content-Length", "0") or 0)
            return self.rfile.read(n) if n > 0 else b""

        def _read_json(self) -> dict:
            raw = self._read_bytes()
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/mcp":
                return self._send_mcp("GET")
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                res = handle_api_get(bridge, path, qs)
                if res is not None:
                    return self._send_json(res[1], res[0])
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)

            asset = spa_asset(path)
            if asset is None:
                return self._send_json({"error": "UI not built yet (run npm run build in ui/)"}, 404)
            data, ctype = asset
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/mcp":
                return self._send_mcp("POST", self._read_bytes())
            try:
                body = self._read_json()
                res = handle_api_post(bridge, path, body)
                if res is not None:
                    return self._send_json(res[1], res[0])
                return self._send_json({"error": f"unknown endpoint {path}"}, 404)
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)

        def do_DELETE(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/mcp":
                return self._send_mcp("DELETE")
            return self._send_json({"error": f"unknown endpoint {path}"}, 404)

    return Handler


def run(host: str = "127.0.0.1", port: int = 8765, open_window: bool = True,
        target: str | None = None) -> None:
    bridge = AppBridge(initial_host=target)
    srv = ThreadingHTTPServer((host, port), _make_handler(bridge))
    url = f"http://{host}:{srv.server_address[1]}"
    print(f"Antinode Web UI running at {url} (target: {bridge.host or 'local'})")
    if open_window:
        try:
            import webview
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            webview.create_window(
                "Antinode",
                url,
                width=1320,
                height=880,
                min_size=(1024, 680),
                background_color="#0C0D0F",
            )
            webview.start()
            srv.shutdown()
            return
        except ImportError:
            threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bridge._stop_tap()
        srv.server_close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Antinode Modern Web/Desktop UI")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--target", default=None, help="Initial audio engine host (blank for local)")
    ap.add_argument("--no-open", action="store_true", help="Do not auto-open browser/window")
    args = ap.parse_args()
    run(host=args.host, port=args.port, open_window=not args.no_open, target=args.target)


if __name__ == "__main__":
    main()
