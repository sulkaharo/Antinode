"""`LocalRuntime`: the runtime that drives this process's own engine, devices and store.

Split out of `runtime.py`. It is **in-process, not HTTP to localhost** -- the live meters want low
latency, a laptop-only user should not need a network stack to hear music, and a loopback server is
one more thing to fail.

It shares nothing with `RemoteRuntime` but the vocabulary in `runtime_types`, and that separation is
load-bearing: `tests/test_runtime.py` runs one conformance suite against both, which is the only
thing that stops them drifting.
"""
from __future__ import annotations

import base64
import json

from .runtime_types import (Device, JobState, MeasureParams, MeasureResult, PROTOCOL, Playback,
                            ProfileRef, RuntimeInfo, Transport, _hash_bytes, _log10,
                            _safe_size)

class LocalRuntime:
    """This machine: its devices, its engine, its profile library.

    Holds the `Camilla` instance rather than letting callers reach for a module global, which
    is how there came to be two of them.
    """

    kind = "local"

    def __init__(self, cam=None) -> None:
        from .camilla import Camilla
        self.cam = cam if cam is not None else Camilla()
        self._hashes: dict = {}      # name -> (newest mtime, content hash)
        self._jobs: dict = {}        # job id -> {monitor, state, result, error, thread}
        self._seq = 0

    # -- identity ------------------------------------------------------------

    def hello(self) -> RuntimeInfo:
        import socket
        from . import __version__
        return RuntimeInfo(
            name="this computer", kind="local", version=__version__, protocol=PROTOCOL,
            hostname=socket.gethostname(), address="",
            # Everything, by construction: the local runtime is the reference against which
            # a remote one is missing things.
            features={"measure", "transport", "profiles", "devices", "telemetry"},
            reachable=True)

    # -- devices -------------------------------------------------------------

    def devices(self, rescan: bool = False) -> list[Device]:
        from .measure import query_devices
        try:
            if rescan:
                from .remote_play import invalidate_outputs
                invalidate_outputs()
            return [Device.from_query(d) for d in query_devices(rescan=rescan)]
        except Exception:
            # No audio backend, or no devices at all. An empty list is the honest answer and
            # is what the remote implementation returns when the host is unreachable, so the
            # UI has one case to handle rather than two.
            return []

    def test_tone(self, device: str, n_channels: int, channel: int, fs: int = 48000) -> str:
        from .measure import play_channel
        try:
            play_channel(device, n_channels, channel, fs=fs)
            return ""
        except Exception as e:
            return str(e)

    # -- measurement ---------------------------------------------------------

    def measure(self, params: MeasureParams, monitor: dict | None = None) -> MeasureResult:
        """`monitor`, if given, is filled live with 'play_frac' and 'in_peak' for a progress
        bar and input meter. Local only — see RemoteRuntime.measure."""
        from .measure import Cancelled
        from .measure import measure as run_measure
        from .sweep import make_sweep
        try:
            sweep = make_sweep(duration=params.duration, fs=params.fs)
            if params.arrivals:
                irs, arr, lat = run_measure(
                    sweep, params.out_device, params.in_device, params.n_channels,
                    params.groups, ir_seconds=params.ir_seconds, return_arrivals=True,
                    monitor=monitor)
            else:
                irs = run_measure(sweep, params.out_device, params.in_device,
                                  params.n_channels, params.groups,
                                  ir_seconds=params.ir_seconds, monitor=monitor)
                arr, lat = {}, None
            return MeasureResult(irs=irs, arrivals=arr, fs=sweep.fs, latency_s=lat)
        except Cancelled:
            # Caught by name and BEFORE the general handler. Without this the deliberate stop
            # was flattened into a generic error string, and the job reported "error" with
            # the text "measurement cancelled" -- true, and shown to the user in red.
            return MeasureResult(error="cancelled", cancelled=True)
        except Exception as e:
            return MeasureResult(error=str(e))

    def play_probe(self, params: MeasureParams) -> str:
        """Play the level-check bursts here and capture nothing. "" or why not."""
        from .remote import play_probe as _pp
        r = _pp(params.as_dict())
        return str(r.get("error", "") or "")

    def measure_prepare(self, params: MeasureParams) -> str:
        from .remote import measure_prepare as _mp
        return str((_mp(params.as_dict()) or {}).get("error", "") or "")

    def measure_release(self) -> str:
        from .remote import measure_release as _mr
        _mr({})
        return ""

    def card_gains(self, devices: list) -> dict:
        from . import devices as _dev
        out = {}
        for d in devices or []:
            g = _dev.card_attenuation(d)
            if g:
                out[d] = g
        return out

    def set_card_gain(self, device: str, percent: int = 100) -> str:
        from . import devices as _dev
        return _dev.set_card_volume(device, percent)

    def capture_sources(self, device: str) -> tuple:
        """(options, current) for a capture card's input selector on THIS machine."""
        from . import devices as _dev
        try:
            return _dev.capture_sources(device)
        except Exception:
            return ([], "")

    def play_noise(self, spec: dict) -> dict:
        from .remote import play_noise
        return play_noise(dict(spec))

    def play_noise_multi(self, spec: dict) -> dict:
        from .remote import play_noise_multi
        return play_noise_multi(dict(spec))

    def play_sweep(self, params: MeasureParams) -> str:
        """Play the excitation here and capture nothing. "" or why not."""
        from .measure import find_device
        from .sweep import make_sweep, staggered_excitation
        import numpy as np
        import sounddevice as sd
        try:
            sweep = make_sweep(duration=params.duration, fs=params.fs, f2=params.usable_f2())
            sched = staggered_excitation(sweep, params.n_channels, params.groups)
            dev = params.out_device
            try:
                idx = find_device(dev, "output") if isinstance(dev, str) and dev else dev
            except Exception:
                idx = dev
            from .measure import play_intro     # branding motif before the timing-sync sweep
            play_intro(idx, sweep.fs, params.n_channels)
            sd.play(np.asarray(sched.buffer, dtype="float32"), samplerate=sweep.fs,
                    device=idx, blocking=True)
            return ""
        except Exception as e:
            return str(e)

    def start_measure(self, params: MeasureParams) -> str:
        """Begin a measurement on a worker thread. Returns the job id.

        The monitor dict is the whole mechanism: `measure.record_sweep` already writes
        'play_frac' and 'in_peak' into it from the audio callbacks, and now reads 'cancel'
        from it too. So progress and cancellation cost one shared dict rather than any new
        plumbing.
        """
        import threading
        self._seq += 1
        jid = f"local-{self._seq}"
        mon: dict = {"play_frac": 0.0, "in_peak": 0.0}
        self._jobs[jid] = {"monitor": mon, "state": "running", "result": None, "error": ""}

        def work():
            rec = self._jobs[jid]
            try:
                res = self.measure(params, monitor=mon)
                if res.cancelled:
                    rec["state"] = "cancelled"
                elif res.error:
                    rec["state"], rec["error"] = "error", res.error
                else:
                    rec["state"], rec["result"] = "done", res
            except Exception as e:                       # pragma: no cover - belt and braces
                rec["state"], rec["error"] = "error", str(e)

        t = threading.Thread(target=work, daemon=True, name=f"measure-{jid}")
        self._jobs[jid]["thread"] = t
        t.start()
        return jid

    def job(self, job_id: str) -> JobState:
        rec = self._jobs.get(job_id)
        if rec is None:
            return JobState(id=job_id, state="error", error=f"no such job '{job_id}'")
        mon = rec["monitor"]
        peak = mon.get("in_peak") or 0.0
        return JobState(
            id=job_id, state=rec["state"], progress=float(mon.get("play_frac", 0.0) or 0.0),
            peak_db=(20.0 * _log10(peak)) if peak > 0 else None,
            result=rec["result"], error=rec["error"])

    def cancel(self, job_id: str) -> str:
        rec = self._jobs.get(job_id)
        if rec is None:
            return f"no such job '{job_id}'"
        # The audio callbacks poll this; they cannot be interrupted any other way.
        rec["monitor"]["cancel"] = True
        return ""

    # -- transport -----------------------------------------------------------

    def play(self, profile: str, output: str = "") -> Transport:
        from .export import inter_channel_align
        from . import store
        try:
            corrs, meta = store.load_profile(profile)
            fs = next(iter(corrs.values())).fs
            gains, _ = inter_channel_align(corrs, fs)
            delays = {int(k): v for k, v in (meta.get("delays") or {}).items()}
            from . import loudness as _loud
            loud = (_loud.params(meta.get("loudness_ref", -20.0))
                    if meta.get("loudness") else None)
            self.cam.start("corrected", fs, meta.get("n_channels", 2), corrs,
                           self._capture(), output or self._output(),
                           channel_gains=gains, channel_delays=delays, loudness=loud)
        except Exception as e:
            return Transport(running=self.cam.running(), error=str(e))
        return self.transport()

    def start(self, pb: Playback) -> Transport:
        """Start playback from a fully-specified request."""
        try:
            lf = None
            if pb.lf and pb.lf.get("firs"):
                # Written here, on the machine whose engine will read them. This is the step
                # that could not be forwarded: the caller's paths are on the caller's disk.
                from .export import save_lf_firs
                lf = {"crossover_hz": pb.lf["crossover_hz"],
                      "fir_files": save_lf_firs(self._filters_dir(), pb.lf["firs"], pb.fs),
                      "delay_ms": pb.lf["delay_ms"], "invert": pb.lf["invert"]}
            strips, n_out, out_dev = None, pb.n_channels, pb.output or self._output()
            corrs = pb.corrections()
            # Logical keys until a routing says otherwise; remapped to the card's own channels
            # inside the `pb.hw` branch below, beside the corrections and for the same reason.
            caps = {int(k): v for k, v in (pb.cap or {}).items()}
            if pb.hw:
                from .hardware import HardwareConfig
                cfg = HardwareConfig.from_dict(pb.hw)
                if cfg.enabled:
                    strips = cfg.strips
                    # The strips own crossovers and levels, so the measured path's bass
                    # management must not be applied on top -- that would filter the same band
                    # twice. LF mode-nulling, though, IS carried through: _build_from_strips
                    # folds it into the front pair downstream of the routing, so the selected
                    # routing and the mode control coexist rather than one excluding the other.
                    pb.bass = None
                    # THIS engine drives ONE card -- the first in the patchbay; the rest get their
                    # own engines (one per clock domain). So take only that card's logical channels,
                    # remapped to its local hardware channels, and ask it for ITS channel count.
                    # Passing the config's total instead is what made a 2.1 demand 3 channels of a
                    # 2-channel mains card (snd_pcm_hw_params_set_channels: Invalid argument).
                    devs = cfg.output_devices()
                    if devs:
                        primary = devs[0]
                        # ONE owner for the logical -> hardware rewrite; see
                        # HardwareConfig.remapped_for_device. This used to be a second copy of it,
                        # complete with its own object.__setattr__, and the two drifting is how a
                        # logical-keyed dict got indexed with a hardware number and put RR's trim
                        # on the SUB.
                        strips, local, local_cap = [], {}, {}
                        for moved in cfg.remapped_for_device(primary)[0]:
                            strips.append(moved)
                            if moved.logical in corrs:
                                local[int(moved.out)] = corrs[moved.logical]
                            if moved.logical in caps:
                                local_cap[int(moved.out)] = caps[moved.logical]
                        # Corrections are keyed by LOGICAL channel; the compiler keys them by the
                        # card's local channel, so they move with the strips. **So is the modal
                        # shaping**, and forgetting it put a 68 Hz decay section designed for the
                        # SUB onto a rear with an empty route -- caught on the appliance within a
                        # minute of deploying, because the chain showed `cap_4_0` on a channel
                        # whose mixer row was `[]`. This is the exact failure the comment above
                        # records, made again by adding a second logical-keyed dict and remapping
                        # only the first.
                        corrs, caps = local, local_cap
                        # Size to the card's own channel count where it is known: a cheap USB DAC
                        # accepts EXACTLY its channels and rejects a narrower stream, so driving
                        # only its channel 0 still needs a 2-channel config (the rest stay silent).
                        from .export import _card_out_channels
                        n_out = max(max((s.out for s in strips), default=0) + 1,
                                    _card_out_channels(primary))
                        out_dev = primary
            self.cam.start(pb.mode, pb.fs, n_out, corrs,
                           pb.capture or self._capture(), out_dev,
                           channel_gains=pb.channel_gains, channel_delays=pb.channel_delays,
                           loudness=pb.loudness, bass=pb.bass, makeup_db=pb.makeup_db,
                           lf_modes=lf, capture_loopback=pb.capture_loopback,
                           strips=strips, in_channels=pb.in_channels,
                           # `Playback.cap` has existed and been sent by the desktop all along;
                           # nothing downstream read it, so the modal shaping was dropped on every
                           # start. See the note in `Camilla._config`. `caps` is the REMAPPED copy
                           # when a routing is in play, and `pb.cap` otherwise.
                           cap_sections=caps or None)
        except Exception as e:
            return Transport(running=self.cam.running(), error=str(e))
        return self.transport()

    def _filters_dir(self) -> str:
        from .camilla import _filters_dir
        return _filters_dir()

    def passthrough(self, output: str = "") -> Transport:
        # `48000, 2` was 48 kHz stereo written down as a constant (agent-todo G7). Here the
        # numbers come from the DEVICES: the loopback's own parameters for the capture side, and
        # the card's physical width for the playback side -- which is the same thing
        # `export.build_device_config` already does when it is handed no out_channels. Unlike the
        # appliance's path there is no tee bus to ask, so the capture device is the owner.
        from . import devices as _dev
        from .export import _card_out_channels
        cap, out = self._capture(), (output or self._output())
        fs, inch = 0, 0
        try:
            p = _dev.running(cap)
            fs, inch = int(p.rate or 0), int(getattr(p, "channels", 0) or 0)
        except Exception:
            pass
        try:
            och = int(_card_out_channels(out) or 0)
        except Exception:
            och = 0
        try:
            self.cam.start("passthrough", fs or 48000, och or 2, {}, cap, out,
                           in_channels=inch or 2)
        except Exception as e:
            return Transport(running=self.cam.running(), error=str(e))
        return self.transport()

    def stop(self) -> Transport:
        try:
            self.cam.stop()
        except Exception as e:
            return Transport(error=str(e))
        return Transport()

    def transport(self) -> Transport:
        lv = self.cam.levels() or {}
        peaks = lv.get("playback_peak") or []
        # This host's own engine reports its card's channels. Mapping them to logical channels
        # needs the routing, and matters even here: a single card with the sub on channel 1 and
        # nothing on channel 0 already mis-indexes without it.
        by_out = dict(lv.get("playback_peak_by_out") or {})
        if not by_out and peaks:
            try:
                from . import hardware
                from .playback import peaks_by_out
                cfg = hardware.load()
                if getattr(cfg, "enabled", False):
                    devs = cfg.output_devices()
                    if len(devs) == 1:
                        by_out = peaks_by_out(cfg, {devs[0]: list(peaks)})
            except Exception:
                by_out = {}
        vol = getattr(self.cam, "volume_db", None)
        prof = ""
        try:
            from .remote_profiles import _load_engaged
            prof = str(_load_engaged().get("profile") or "")
        except Exception:
            prof = ""
        return Transport(running=self.cam.running(), error=self.cam.error or "",
                         volume_db=float(vol) if isinstance(vol, (int, float)) else None,
                         profile=prof,
                         playback_peak_by_out=by_out,
                         peak_db=max(peaks) if peaks else None,
                         clipped=int(lv.get("clipped", 0) or 0),
                         headroom_db=float(getattr(self.cam, "headroom", 0.0) or 0.0),
                         makeup_db=float(getattr(self.cam, "makeup_db", 0.0) or 0.0),
                         capture_db=max(lv.get("capture_rms") or [-100.0]) if lv else None,
                         capture_rms=list(lv.get("capture_rms") or []),
                         playback_peak=list(peaks))

    def set_volume(self, db: float) -> str:
        try:
            self.cam.set_volume(float(db))
            return ""
        except Exception as e:
            return str(e)

    def _capture(self) -> str:
        from . import plat
        return plat.default_loopback_capture()

    def _output(self) -> str:
        outs = [d.name for d in self.devices() if d.outputs > 0]
        return outs[0] if outs else ""

    def spectrum(self, capture: str, fs: int = 48000):
        """A tap on the local capture device."""
        from .monitor import SpectrumMonitor
        return SpectrumMonitor(capture, fs)

    def cards(self) -> dict:
        from . import devices as _dev, plat
        # `multi_device` is about driving several output CARDS at once, one engine each -- not
        # about combining them into one. It is Linux-only because the loopback tee is.
        return {"multi_device": plat.IS_LINUX, "cards": _dev.list_cards()}

    def sources(self) -> dict:
        from . import feeder, hardware, plat
        if not plat.IS_LINUX:
            return {}
        try:
            cap = hardware.load().capture_device
            d, _held = feeder.pick_now(cap)
            return {"playing": d.name, "device": d.device, "why": d.why,
                    "sources": [{"name": x.name, "kind": x.kind, "device": x.device,
                                 "active": bool(x.active)} for x in feeder.sources(cap)]}
        except Exception as e:
            return {"error": str(e), "sources": []}

    def bluetooth(self) -> dict:
        from . import bluetooth as bt
        if not bt.available():
            return {"available": False, "devices": []}
        return {"available": True, "adapter": bt.adapter(),
                "devices": [{"mac": d.mac, "name": d.name, "connected": d.connected,
                             "trusted": d.trusted} for d in bt.paired()]}

    def bt_forget(self, mac: str) -> str:
        from . import bluetooth as bt
        return bt.forget(mac)

    def bt_discoverable(self, on: bool) -> str:
        from . import bluetooth as bt
        return bt.set_discoverable(on)

    def get_config(self):
        from . import hardware
        return hardware.load()

    def put_config(self, cfg) -> str:
        """Save it, refusing anything invalid.

        Validated at the boundary rather than at the UI, so a config arriving over HTTP from
        an older or buggy client cannot be stored -- a bad routing table is not something to
        discover at the next Play.
        """
        from . import hardware, plat
        cfg.normalise()
        bad = cfg.problems()
        if bad:
            return "; ".join(bad)
        err = hardware.save(cfg)
        # The loopback tee reads whatever the routing captures from, so a saved routing is where
        # that gets applied. It is a no-op unless the source actually changed: applying it restarts
        # the tee, and that is a gap in the audio.
        if not err and plat.IS_LINUX:
            # When the user selects the same full-duplex hardware card for both capture and
            # playback (e.g. HiFiBerry ADC8x + DAC8x sharing one crystal), enable analog direct
            # automatically so they never have to hand-edit ~/.corrector/mode.json.
            try:
                from . import devices as _dev, direct as _direct
                cap_a = _dev.address(cfg.capture_device or "")
                pb_a = _dev.address(cfg.playback_device or "")
                if (cap_a and pb_a and not cap_a.is_loopback and not pb_a.is_loopback
                        and (cap_a.card_id or cap_a.card) == (pb_a.card_id or pb_a.card)
                        and not _direct.analog_wanted()):
                    _direct.save(analog_direct=True)
                    print(f"  analog direct enabled automatically (shared-crystal card "
                          f"{cap_a.card_id or cap_a.card})", flush=True)
            except Exception:
                pass
            # The program path follows the routing's capture device: the FEEDER copies a hardware
            # input onto the bus, and the tee's bus parameters are pinned to what that source
            # produces. The tee's own source never moves -- see feeder.py for why that inversion
            # matters. Both are no-ops when nothing actually changed, because both interrupt audio.
            try:
                from . import feeder, tee
                tee_note = tee.ensure(cfg.capture_device, [d.as_dict() for d in self.devices()])
                for note in (tee_note, feeder.ensure(cfg.capture_device)):
                    if note:
                        print(f"  {note}", flush=True)
                if tee_note:
                    # The tee is restarting to re-pin the bus, and it cannot reopen a fan-out an
                    # engine still holds at the old parameters -- see remote.rebind_engines. Left
                    # undone, that card plays an empty cable indefinitely.
                    from . import remote
                    if note := remote.rebind_engines(tee_note):
                        print(f"  {note}", flush=True)
            except Exception as e:
                print(f"  could not point the program path at {cfg.capture_device!r}: {e}",
                      flush=True)
        return err

    # -- profiles ------------------------------------------------------------

    def delete_profile(self, name: str) -> str:
        from . import store
        try:
            store.delete_profile(name)
        except Exception as e:
            return str(e)
        return ""

    def profiles(self) -> list[ProfileRef]:
        """The local library, with content hashes computed the same way the agent does.

        The hash costs a zip of each profile, which is why it is cached on (name, mtime):
        without the hash `compare_libraries` can only ever answer "differ", which for two
        identical libraries is worse than saying nothing. This is called on demand, not per
        frame.
        """
        from . import store
        out = []
        for name in store.list_profiles():
            meta = {}
            try:
                meta = store.profile_meta(name) or {}
            except Exception:
                pass
            out.append(ProfileRef(name=name, content_hash=self._hash(name),
                                  fingerprint=str(meta.get("design_fingerprint", "")),
                                  size=_safe_size(name)))
        return out

    def _hash(self, name: str) -> str:
        import os
        from . import store
        try:
            d = os.path.join(store.home(), "profiles", name)
            stamp = max((os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d)),
                        default=0.0)
        except OSError:
            return ""
        hit = self._hashes.get(name)
        if hit and hit[0] == stamp:
            return hit[1]
        h = store.profile_content_hash(name)
        if not h:
            return ""
        self._hashes[name] = (stamp, h)
        return h

    def get_profile(self, name: str) -> bytes:
        import os
        import tempfile
        from . import store
        # b"" for a missing profile, not an exception. The remote implementation cannot do
        # better than an empty answer over HTTP, so the local one must not do better either
        # — the conformance suite caught this exact divergence on its first run.
        try:
            with tempfile.TemporaryDirectory() as td:
                p = store.export_profile_zip(name, os.path.join(td, name + ".zip"))
                with open(p, "rb") as fh:
                    return fh.read()
        except (OSError, KeyError, ValueError):
            return b""

    def put_profile(self, name: str, blob: bytes, play: bool = False) -> str:
        import os
        import tempfile
        from . import store
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as fh:
                fh.write(blob)
                tmp = fh.name
            try:
                store.import_profile_zip(tmp, name)
            finally:
                os.unlink(tmp)
        except Exception as e:
            return f"import failed: {e}"
        if play:
            t = self.play(name)
            if t.error:
                return f"imported '{name}' but it would not play: {t.error}"
        return ""

