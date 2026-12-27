"""The data that crosses the runtime boundary, and the interface it crosses.

Split out of `runtime.py`, which had grown to 1984 lines holding three separable things: this
vocabulary, the in-process implementation, and the HTTP one. Nothing here knows how a runtime is
implemented, which is the point -- a DTO that imported an implementation would make the two
implementations able to disagree through it.

The two rules that keep the pair honest live with the interface, and are restated in `Runtime`:
errors are returned rather than raised, and one conformance suite runs against both.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


#: Wire-protocol version, reported by `hello`. The Pi and the desktop are separate installs
#: and *will* drift; this is the difference between "this host is too old, update it" and an
#: unexplained 500. Bump when an existing field changes meaning or disappears.
PROTOCOL = 1



@dataclass
class Device:
    """One audio device, as the runtime's host sees it.

    `index` is the PortAudio index **on that host**, and is what gets passed back as the
    device to open. It has to survive the round trip: dropping it was an early bug here, and
    it broke the GUI instantly because `out_map` is built from it.
    """
    name: str
    index: int = -1
    inputs: int = 0
    outputs: int = 0
    default: bool = False
    #: A friendly source name when this capture device carries a receiver ("AirPlay"). The
    #: real `name` still opens the device; this is only what to show.
    source_label: str = ""

    @classmethod
    def from_query(cls, d: dict) -> "Device":
        """Adapt `measure.query_devices()`, which uses short keys."""
        return cls(name=d.get("name", ""), index=int(d.get("index", -1)),
                   inputs=int(d.get("in", 0) or 0),
                   outputs=int(d.get("out", 0) or 0), default=bool(d.get("default", False)),
                   source_label=str(d.get("source_label", "")))

    def as_dict(self) -> dict:
        """Back to the shape query_devices produced, so existing callers are unaffected."""
        return {"index": self.index, "name": self.name, "in": self.inputs,
                "out": self.outputs, "default": self.default,
                "source_label": self.source_label}


@dataclass
class RuntimeInfo:
    """Identity and capabilities. The UI adapts to this rather than assuming.

    `features` matters more than it looks: a Pi may serve telemetry while an older one does
    not, and the honest way to handle that is for the UI to ask instead of to guess and
    handle the exception.
    """
    name: str = ""
    kind: str = "local"            # "local" | "remote"
    version: str = ""
    protocol: int = PROTOCOL
    hostname: str = ""
    address: str = ""
    features: set = field(default_factory=set)
    reachable: bool = True
    error: str = ""

    def has(self, feature: str) -> bool:
        return feature in self.features


@dataclass
class Transport:
    """What the engine is doing right now."""
    running: str = ""              # "" | "corrected" | "passthrough"
    error: str = ""
    volume_db: float | None = None
    peak_db: float | None = None
    clipped: int = 0
    #: Digital headroom the engine reserved for the correction's boosts, dB. Displayed, and
    #: previously read straight off the local Camilla object -- which reports nothing useful
    #: when the engine doing the work is on another machine.
    headroom_db: float = 0.0
    #: The makeup gain the ENGINE is playing with. Reported so the desktop can REFLECT it rather
    #: than impose its own, exactly as it already does for `volume_db` -- the appliance persists
    #: this beside its master level and reads it back on every start, so a desktop restoring a
    #: stale slider from its own `settings.json` would move the level of a room it just connected
    #: to. Same rule, same reason: the engine owns its state and the UI is a view of it.
    makeup_db: float = 0.0
    capture_db: float | None = None    # input RMS, for the capture VU meter
    #: What the PROGRAMME's channel layout is right now, vs what the routing describes:
    #: {'name', 'inputs', 'routing', 'narrowed'}. The appliance follows the programme, so a
    #: stereo album on a 5.1 routing plays as 2.1 -- and a rear that is deliberately silent has
    #: to be distinguishable from one that is broken.
    programme: dict = field(default_factory=dict)
    #: The profile the ENGINE is playing. Distinct from whatever this app has loaded locally --
    #: after a restart the desktop has loaded nothing, and it needs the appliance's answer rather
    #: than a guess to know what to show.
    profile: str = ""
    #: PER-CHANNEL levels, dBFS. The engine has always reported these as lists and they were
    #: being collapsed with max() at every call site -- fine for one VU meter, useless for a
    #: mixer view where each strip needs its own.
    capture_rms: list = field(default_factory=list)
    playback_peak: list = field(default_factory=list)
    #: {logical channel -> dBFS}. `playback_peak` is the CARDS' channels laid end to end, so it
    #: cannot be indexed by logical channel once a routing spans more than one card or leaves a
    #: hardware channel unused -- see playback.peaks_by_out. Empty from an engine that predates
    #: this, where a caller has no choice but the positional read.
    playback_peak_by_out: dict = field(default_factory=dict)
    #: Active signal-path warnings reported by the appliance (`/api/state`'s `path_problems`).
    #: Already shown on the phone web remote; carried here so the desktop shows them on every tab.
    path_problems: list = field(default_factory=list)

    @property
    def playing(self) -> bool:
        return bool(self.running)


@dataclass
class MeasureParams:
    """Everything needed to run one measurement, in one object.

    A dataclass rather than a pile of keyword arguments because it crosses a network in the
    remote case, so it needs to serialise anyway — and `build_config`'s eighteen keyword
    arguments are the cautionary example this is avoiding.
    """
    out_device: str
    in_device: str
    n_channels: int = 2
    groups: list = field(default_factory=lambda: [[0], [1]])
    fs: int = 48000
    duration: float = 4.0
    ir_seconds: float = 1.0
    arrivals: bool = False
    #: Excite the system THROUGH the playback engines rather than straight at the output device, so
    #: every crossover, trim and delay in the routing is in the measured path and several cards can
    #: be measured against one another. Requires the loopback source the appliance normally plays
    #: from, so it is an appliance-only mode; off keeps the historic direct-to-device behaviour.
    through_engines: bool = False
    #: Apply the correction FIRs during the measurement too. Off for a DESIGN pass (measuring the
    #: raw speaker+room, or the correction would be designed on top of itself); on to VERIFY one.
    include_correction: bool = False
    #: Excitation level, dBFS RMS. Chosen by the alignment's auto-range rather than fixed: the gain
    #: between a digital level and what the microphone hears is a property of the amplifier, the
    #: distance and the mic, so it is measured instead of assumed.
    excitation_dbfs: float | None = None
    #: The rate the excitation is actually CLOCKED OUT at, when that differs from `fs`. Playing
    #: through the engines puts the sweep into the program cable, which snd-aloop pins to AirPlay's
    #: 44.1 kHz -- so a sweep generated for 48 kHz has to be resampled on the way in, and its top end
    #: lands in the resampler's transition band. Measured on this appliance: the top eighth of the
    #: sweep survived at 19 dB SNR against 52-68 dB across the rest, which is audible noise and was
    #: reported as such. Carried here so BOTH sides cap the sweep to the same frequency: the desktop
    #: deconvolves with the reference it built, and a reference that disagrees with what was radiated
    #: is worse than a narrower one.
    path_fs: int = 0

    def usable_f2(self) -> float:
        """Top of the sweep: 85% of the Nyquist of the NARROWEST rate in the path.

        85% rather than the 90% make_sweep defaults to, because the last few percent is exactly where
        a resampler's transition band sits -- and the measured difference is 37 dB of SNR at 90%
        against 53 dB at 85%, for 1.1 kHz of bandwidth nobody corrects a room with.
        """
        rate = min(int(self.fs), int(self.path_fs)) if self.path_fs else int(self.fs)
        return 0.85 * rate / 2.0

    def as_dict(self) -> dict:
        return {"out_device": self.out_device, "in_device": self.in_device,
                "n_channels": self.n_channels, "groups": self.groups, "fs": self.fs,
                "duration": self.duration, "ir_seconds": self.ir_seconds,
                "arrivals": self.arrivals, "through_engines": self.through_engines,
                "include_correction": self.include_correction,
                "excitation_dbfs": self.excitation_dbfs, "path_fs": self.path_fs}


@dataclass
class MeasureResult:
    """Impulse responses and their timing. `error` set means nothing else is meaningful.

    `cancelled` is separate from `error` because stopping a sweep on purpose is not a
    failure, and showing it as one trains people to ignore error text. It is a field rather
    than an exception so that the "never raises" rule survives: a caller that ignores the
    distinction still gets a falsy `ok`.
    """
    irs: dict = field(default_factory=dict)        # {group index: np.ndarray}
    arrivals: dict = field(default_factory=dict)   # {group index: sample}
    fs: int = 48000
    latency_s: float | None = None
    error: str = ""
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return not self.error and not self.cancelled and bool(self.irs)


@dataclass
class JobState:
    """A measurement in flight.

    Measurement is the one operation long enough that request/response is the wrong shape: a
    Pi sweeping five positions across eight channels runs for minutes. As a blocking POST
    that means no progress bar, no Cancel, and a dropped wifi packet loses the whole run.
    As a job it means all three, and the local and remote cases finally have the same shape
    — locally it was already a thread with a progress dict, which is precisely why the two
    measurement paths never looked alike.
    """
    id: str = ""
    state: str = "running"          # "running" | "done" | "error" | "cancelled"
    progress: float = 0.0           # 0..1, from the sweep position
    peak_db: float | None = None    # live input peak, for the level meter
    result: MeasureResult | None = None
    error: str = ""

    @property
    def finished(self) -> bool:
        return self.state in ("done", "error", "cancelled")

    def as_dict(self) -> dict:
        d = {"id": self.id, "state": self.state, "progress": self.progress,
             "peak_db": self.peak_db, "error": self.error}
        if self.result is not None and self.result.ok:
            d["result"] = {
                "fs": self.result.fs, "latency_s": self.result.latency_s,
                "irs": {str(g): base64.b64encode(
                    __import__("numpy").asarray(ir, dtype="<f4").tobytes()).decode()
                    for g, ir in self.result.irs.items()},
                "arrivals": {str(k): int(v) for k, v in self.result.arrivals.items()}}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "JobState":
        import numpy as np
        res = None
        raw = d.get("result")
        if raw:
            try:
                res = MeasureResult(
                    irs={int(g): np.frombuffer(base64.b64decode(b),
                                               dtype="<f4").astype(np.float64)
                         for g, b in (raw.get("irs") or {}).items()},
                    arrivals={int(k): int(v) for k, v in (raw.get("arrivals") or {}).items()},
                    fs=int(raw.get("fs", 48000)), latency_s=raw.get("latency_s"))
            except Exception as e:
                return cls(id=str(d.get("id", "")), state="error",
                           error=f"could not decode impulse responses: {e}")
        return cls(id=str(d.get("id", "")), state=str(d.get("state", "running")),
                   progress=float(d.get("progress", 0.0) or 0.0),
                   peak_db=d.get("peak_db"), result=res, error=str(d.get("error") or ""))


@dataclass
class Playback:
    """Everything needed to start playback, in one serialisable object.

    The playback call site hands over in-memory correction FIRs plus low-frequency drive
    FIRs written to a *local* directory — file paths that mean nothing on another machine.
    So the filters travel as data here, not as paths, and each runtime writes them wherever
    its own engine expects. That indirection is the entire reason transport could not simply
    be forwarded before.

    Roughly 128 kB for a two-channel 16k-tap design, which is nothing on a LAN and is sent
    only when playback starts or the design changes.
    """
    mode: str = "corrected"                        # "corrected" | "passthrough"
    fs: int = 48000
    n_channels: int = 2
    capture: str = ""                              # a device on the RUNTIME's host
    output: str = ""
    channel_gains: dict = field(default_factory=dict)
    channel_delays: dict = field(default_factory=dict)
    loudness: dict | None = None
    bass: dict | None = None
    makeup_db: float = 0.0
    capture_loopback: bool = False
    #: {channel: (fir, taps, latency_samples)} — the correction filters themselves.
    firs: dict = field(default_factory=dict)
    #: Low-frequency mode control: {crossover_hz, delay_ms, invert, firs: {ch: array}}.
    #: `firs` here replaces the `fir_files` paths the local path uses.
    lf: dict | None = None
    #: A HardwareConfig as a dict, when playback compiles from the routing model instead of
    #: the measured path's recipe. Travels with the request rather than being read from the
    #: playing host's disk, so what the user is looking at is what gets played.
    hw: dict | None = None
    in_channels: int = 2
    #: Modal decay shaping as biquad sections, {channel: [{f_hz, b, a}, ...]}.
    #:
    #: Not folded into `firs`, and that is the point: a shaping section's impulse response is as
    #: long as the decay it aims for, so rendering it into a 16384-tap FIR (341 ms) only works
    #: for aggressive damping. Travels as coefficients, which is all it ever was.
    cap: dict = field(default_factory=dict)
    #: The NAME of the correction this is, when it came from a saved profile.
    #:
    #: The filters above are the design; this is its identity, and the appliance needs the
    #: identity to answer "what is engaged?" after the desktop has gone away. Without it the Pi
    #: held a working correction it could not name, so the remote's profile list showed nothing
    #: selected no matter what was playing. Empty for an unsaved design, which is honest: there
    #: is genuinely no profile engaged then.
    profile: str = ""

    def as_dict(self) -> dict:
        import numpy as np

        def enc(a):
            return base64.b64encode(np.asarray(a, dtype="<f4").tobytes()).decode()

        d = {"mode": self.mode, "fs": self.fs, "n_channels": self.n_channels,
             "capture": self.capture, "output": self.output,
             "channel_gains": {str(k): float(v) for k, v in self.channel_gains.items()},
             "channel_delays": {str(k): float(v) for k, v in self.channel_delays.items()},
             "loudness": self.loudness, "bass": self.bass, "makeup_db": self.makeup_db,
             "capture_loopback": self.capture_loopback, "hw": self.hw,
             "in_channels": self.in_channels, "profile": self.profile,
             "cap": {str(k): v for k, v in (self.cap or {}).items()},
             "firs": {str(k): {"fir": enc(v[0]), "taps": int(v[1]),
                               "latency_samples": int(v[2])}
                      for k, v in self.firs.items()}}
        if self.lf:
            d["lf"] = {"crossover_hz": self.lf.get("crossover_hz"),
                       "delay_ms": self.lf.get("delay_ms"),
                       "invert": self.lf.get("invert"),
                       "firs": {str(k): enc(v) for k, v in (self.lf.get("firs") or {}).items()}}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Playback":
        import numpy as np

        def dec(b):
            return np.frombuffer(base64.b64decode(b), dtype="<f4").astype(np.float64)

        lf = d.get("lf")
        if lf:
            lf = {"crossover_hz": lf.get("crossover_hz"), "delay_ms": lf.get("delay_ms"),
                  "invert": lf.get("invert"),
                  "firs": {int(k): dec(v) for k, v in (lf.get("firs") or {}).items()}}
        return cls(
            mode=str(d.get("mode", "corrected")), fs=int(d.get("fs", 48000)),
            n_channels=int(d.get("n_channels", 2)), capture=str(d.get("capture", "")),
            output=str(d.get("output", "")),
            channel_gains={int(k): float(v) for k, v in (d.get("channel_gains") or {}).items()},
            channel_delays={int(k): float(v) for k, v in (d.get("channel_delays") or {}).items()},
            loudness=d.get("loudness"), bass=d.get("bass"),
            makeup_db=float(d.get("makeup_db", 0.0)),
            capture_loopback=bool(d.get("capture_loopback", False)),
            hw=d.get("hw"), in_channels=int(d.get("in_channels", 2)),
            profile=str(d.get("profile", "") or ""),
            cap={int(k): v for k, v in (d.get("cap") or {}).items()},
            firs={int(k): (dec(v["fir"]), int(v.get("taps", 0)),
                           int(v.get("latency_samples", 0)))
                  for k, v in (d.get("firs") or {}).items()},
            lf=lf)

    def corrections(self) -> dict:
        """Rebuild Correction objects, which is what the engine's start() takes."""
        from .design import Correction
        out = {}
        for ch, (fir, taps, lat) in self.firs.items():
            out[int(ch)] = Correction(fir=fir, fs=self.fs, taps=taps or len(fir),
                                      latency_samples=lat)
        return out


@dataclass
class ProfileRef:
    """A profile as seen from one side of the link.

    Carries `content_hash` so the two libraries can be *compared* without being *synced*.
    Sync is a distributed-state problem with a data-loss failure mode; comparison is a
    display problem. The UI can say "on both, identical" or "on both, differ" from this.
    """
    name: str
    content_hash: str = ""
    fingerprint: str = ""          # design-code fingerprint it was built with
    size: int = 0


#: Points on the log frequency grid the wire format uses. `bands()` locally returns the full
#: rfft grid — 8193 points for a 16k window, which is 32 kB per frame and about 1 MB/s at 30
#: fps. Pointless over wifi: the data is already 1/6-octave smoothed, so about 60 resolution
#: elements exist across the audible range and 480 log-spaced points oversample that eightfold.
#: The plot's x axis is logarithmic, so the result is visually identical.
WIRE_BANDS = 480



def log_grid(fs: int = 48000, n: int = WIRE_BANDS):
    import numpy as np
    return np.geomspace(10.0, min(24000.0, fs / 2), n).astype(np.float32)


@runtime_checkable
class Tap(Protocol):
    """A live view of the program audio: what the Play view's meters read.

    Deliberately the same two reads the GUI already used against a local `SpectrumMonitor`,
    so a remote tap substitutes without touching the panels.
    """

    def start(self) -> bool: ...
    def bands(self): ...
    def stereo(self, n: int = 2048): ...
    def stop(self) -> None: ...


@runtime_checkable
class Runtime(Protocol):
    """What the UI is allowed to depend on. Both implementations satisfy this."""

    def hello(self) -> RuntimeInfo: ...
    def devices(self, rescan: bool = False) -> list[Device]: ...
    def test_tone(self, device: str, n_channels: int, channel: int, fs: int = 48000) -> str: ...
    def measure(self, params: MeasureParams, monitor: dict | None = None) -> MeasureResult: ...
    def capture_sources(self, device: str) -> tuple: ...
    def play_sweep(self, params: MeasureParams) -> str: ...

    def play_probe(self, params: MeasureParams) -> str: ...

    def play_noise(self, spec: dict) -> dict:
        """Play one pink burst out of ONE output. Blocking. See pinknoise.py."""
        return {"error": "this instance cannot play a level check"}

    def measure_prepare(self, params: MeasureParams) -> str: ...

    def measure_release(self) -> str: ...

    def card_gains(self, devices: list) -> dict: ...

    def set_card_gain(self, device: str, percent: int = 100) -> str: ...
    def start_measure(self, params: MeasureParams) -> str: ...
    def job(self, job_id: str) -> JobState: ...
    def cancel(self, job_id: str) -> str: ...
    def play(self, profile: str, output: str = "") -> Transport: ...
    def start(self, pb: Playback) -> Transport: ...
    def passthrough(self, output: str = "") -> Transport: ...
    def stop(self) -> Transport: ...
    def transport(self) -> Transport: ...
    def set_volume(self, db: float) -> str: ...
    def spectrum(self, capture: str, fs: int = 48000): ...
    def get_config(self): ...
    def put_config(self, cfg) -> str: ...
    def cards(self) -> dict: ...

    def sources(self) -> dict:
        """What is playing and why -- see corrector/arbiter.py. {} where nothing arbitrates."""
        return {}

    def bluetooth(self) -> dict:
        """Adapter state and paired devices. {"available": False} where there is no stack."""
        return {"available": False, "devices": []}

    def bt_forget(self, mac: str) -> str:
        return "this instance has no Bluetooth"

    def bt_discoverable(self, on: bool) -> str:
        return "this instance has no Bluetooth"
    def profiles(self) -> list[ProfileRef]: ...

    def delete_profile(self, name: str) -> str:
        """Remove a profile from THIS instance. "" on success, else why not."""
        return "this instance cannot delete profiles"
    def get_profile(self, name: str) -> bytes: ...
    def put_profile(self, name: str, blob: bytes, play: bool = False) -> str: ...


def _hash_bytes(b: bytes) -> str:
    import hashlib
    return hashlib.blake2s(b, digest_size=8).hexdigest()


def _log10(x: float) -> float:
    import math
    return math.log10(max(float(x), 1e-12))


def _safe_size(name: str) -> int:
    from . import store
    try:
        return int(store.profile_size_bytes(name))
    except Exception:
        return 0
