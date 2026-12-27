"""`RemoteRuntime`: the runtime that speaks to `remote.py` on another machine.

Split out of `runtime.py`. Every call here can fail in ways a local one cannot -- the Pi rebooted,
the wifi dropped, the engine died -- which is why errors are RETURNED rather than raised. Making
failure a value rather than an exception is what stops the local implementation quietly getting
away with a contract this one cannot keep.

Reads go through `_get` and writes through `_post`, and that split is relied upon:
`tests/test_no_write_on_render.py` asserts that drawing a frame issues no POST, which is how
"opening a view changed the appliance's volume" is guarded generally rather than per tab.
"""
from __future__ import annotations

import base64
import json

from .runtime_types import (Device, JobState, MeasureParams, MeasureResult, Playback, ProfileRef,
                            RuntimeInfo, Tap, Transport, _safe_size)

#: How long a name that FAILED to resolve is remembered as unresolvable, seconds. Short, because
#: an appliance coming back on the network is the ordinary case and nobody should have to restart
#: the desktop for it; long enough that a render loop does not pay a four-second mDNS timeout per
#: frame while it is away.
UNRESOLVED_TTL_S = 20.0

#: hostname -> (IPv4 or None, when). SHARED across every runtime, because what a name resolves to
#: is a property of the network and not of the object that asked. Per-instance, the answer was
#: re-derived by each `RemoteRuntime` -- and the desktop makes one per host it talks to, plus a
#: separate one for the instance being configured, so a single frame could pay the lookup several
#: times over.
_IP_CACHE: dict = {}


class RemoteRuntime:
    """Another machine, over `remote.py`'s HTTP API.

    Every method returns the same types as `LocalRuntime` and reports failure in the same
    way, so the UI has no reason to know which one it holds.
    """

    kind = "remote"

    def __init__(self, address: str, timeout: float = 10.0) -> None:
        self.address = address
        self.timeout = timeout
        self._info: RuntimeInfo | None = None
        # Name resolution is shared -- see `_IP_CACHE`.

    # -- plumbing ------------------------------------------------------------

    def _url(self, path: str) -> str:
        base = self.address if "://" in self.address else f"http://{self.address}"
        if ":" not in base.split("//", 1)[1]:
            base += ":8080"
        return self._ipv4(base) + path

    def _ipv4(self, base: str) -> str:
        """Rewrite the host in `base` to its IPv4 address, resolved once and cached.

        A `.local` name (and many others) resolves to BOTH an IPv6 (AAAA) and IPv4 (A) record,
        and Python's HTTP client tries IPv6 first -- which on a v4-only LAN hangs ~5 s per call
        before falling back to IPv4. Every remote read went through that, so opening the Pi in
        Routing took 10+ seconds (three such calls) and discovery felt broken. gethostbyname
        returns only the A record, so connecting straight to the IPv4 address skips the dead
        IPv6 attempt: the same call drops from ~5 s to ~75 ms. Falls back to the name on a
        resolution failure -- a slow call beats no call.
        """
        import socket
        import time as _time
        from urllib.parse import urlsplit, urlunsplit
        try:
            parts = urlsplit(base)
            host = parts.hostname or ""
            if not host or all(ch in "0123456789." for ch in host) or ":" in host:
                return base                     # already an IP (v4 or v6) -- leave it
            hit = _IP_CACHE.get(host)
            if hit is not None:
                ip, when = hit
                if ip is not None:
                    return self._with_ip(parts, ip)
                if _time.monotonic() - when < UNRESOLVED_TTL_S:
                    return base                 # known bad, and recently enough to trust
            try:
                ip = socket.gethostbyname(host)   # A record only, no AAAA -> no IPv6 attempt
            except OSError:
                # A FAILURE is cached too, and that is not a detail. Only successes were
                # remembered, so a name that does not resolve was looked up again on EVERY call --
                # and an mDNS lookup for an absent `.local` host blocks about four seconds before
                # giving up. Every remote read comes through here and some are on the RENDER path
                # (`engine_routing`, the device list), so an appliance switched off or off the
                # network froze the window for seconds per frame. Measured in the suite first,
                # where one deliberately absent host cost 16.6 s of `gethostbyname` inside a single
                # frame test: the same four seconds a listener would have waited, four times over.
                _IP_CACHE[host] = (None, _time.monotonic())
                return base
            _IP_CACHE[host] = (ip, _time.monotonic())
            return self._with_ip(parts, ip)
        except OSError:
            return base

    @staticmethod
    def _with_ip(parts, ip: str) -> str:
        from urllib.parse import urlunsplit
        netloc = ip + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

    def _unreachable(self) -> str:
        """Why this host cannot be reached without trying, or "" to go ahead.

        `_ipv4` falls back to the NAME when resolution fails, and urllib then resolves it again
        itself -- so a host that is off the network cost a full `getaddrinfo` timeout on every
        call even with the failure cached. Measured: 10 s of `getaddrinfo` plus 5 s of
        `gethostbyname` inside one frame-render test, all of it waiting for a name nobody could
        answer for.

        The desktop asks the appliance constantly -- the transport poller at 4 Hz, the routing
        refresh, the device list -- so "the Pi is switched off" has to be answerable in
        microseconds rather than in five seconds per question, or the window stops repainting.
        Held only for `UNRESOLVED_TTL_S`, so an appliance rejoining the network is picked up
        without restarting anything.
        """
        import time
        from urllib.parse import urlsplit
        base = self.address if "://" in self.address else f"http://{self.address}"
        host = urlsplit(base).hostname or ""
        hit = _IP_CACHE.get(host)
        if hit and hit[0] is None and time.monotonic() - hit[1] < UNRESOLVED_TTL_S:
            return f"{host} could not be resolved"
        return ""

    def _get(self, path: str, timeout: float | None = None):
        import urllib.error
        import urllib.request
        if (why := self._unreachable()):
            return None, why
        try:
            with urllib.request.urlopen(self._url(path),
                                        timeout=timeout or self.timeout) as r:
                return json.load(r), ""
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
            return None, str(e)

    def _post(self, path: str, body: dict, timeout: float | None = None):
        import urllib.error
        import urllib.request
        if (why := self._unreachable()):
            return None, why
        req = urllib.request.Request(self._url(path), data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read() or b"{}"), ""
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
            return None, str(e)

    # -- identity ------------------------------------------------------------

    def hello(self) -> RuntimeInfo:
        d, err = self._get("/agent/hello", timeout=4.0)
        if d is None:
            return RuntimeInfo(name=self.address, kind="remote", address=self.address,
                               reachable=False, error=err, features=set())
        feats = set(d.get("features") or [])
        if not feats:
            # A host predating feature advertisement. It certainly has these three, because
            # they are the endpoints that existed before this field did.
            feats = {"measure", "transport", "profiles", "devices"}
        info = RuntimeInfo(name=d.get("hostname") or self.address, kind="remote",
                           version=str(d.get("version", "")),
                           protocol=int(d.get("protocol", 0) or 0),
                           hostname=str(d.get("hostname", "")), address=self.address,
                           features=feats, reachable=True)
        self._info = info
        return info

    # -- devices -------------------------------------------------------------

    def devices(self, rescan: bool = False) -> list[Device]:
        d, _err = self._get("/agent/devices")
        if not d:
            return []
        return [Device.from_query(x) for x in d.get("devices", [])]

    def test_tone(self, device: str, n_channels: int, channel: int, fs: int = 48000) -> str:
        _d, err = self._post("/agent/test", {"device": device, "n_channels": n_channels,
                                             "channel": channel, "fs": fs}, timeout=20.0)
        return err

    # -- measurement ---------------------------------------------------------

    def measure(self, params: MeasureParams, monitor: dict | None = None) -> MeasureResult:
        """`monitor` is accepted and ignored: a blocking POST reports nothing until it
        returns, so there is no progress to report. This is the most visible symptom of the
        missing job API, not an oversight — see the module docstring."""
        import numpy as np
        # Long: a multi-position sweep on a Pi is minutes. See the module docstring — this
        # wants to be a job, and the timeout is the blunt stand-in until it is.
        d, err = self._post("/agent/measure", params.as_dict(), timeout=600.0)
        if d is None:
            return MeasureResult(error=err)
        if d.get("error"):
            return MeasureResult(error=str(d["error"]))
        try:
            irs = {int(g): np.frombuffer(base64.b64decode(b), dtype="<f4").astype(np.float64)
                   for g, b in (d.get("irs") or {}).items()}
        except Exception as e:
            return MeasureResult(error=f"could not decode impulse responses: {e}")
        return MeasureResult(irs=irs,
                             arrivals={int(k): int(v) for k, v in (d.get("arrivals") or {}).items()},
                             fs=int(d.get("fs", 48000)), latency_s=d.get("latency_s"))

    def capture_sources(self, device: str) -> tuple:
        """Ask the APPLIANCE about its own card. A laptop cannot see the Pi's inputs, and this
        question is only ever about the machine the cable is plugged into."""
        d, err = self._post("/agent/capture_sources", {"device": device}, timeout=15.0)
        if err or not isinstance(d, dict):
            return ([], "")
        return (list(d.get("options") or []), str(d.get("current") or ""))

    def play_sweep(self, params: MeasureParams) -> str:
        """Ask the remote host to play the excitation. Blocks until the sound stops.

        The timeout is generous because this IS the sweep: a multi-channel staggered
        excitation runs for minutes, and the caller is capturing throughout.
        """
        d, err = self._post("/agent/play_sweep", params.as_dict(), timeout=900.0)
        if d is None:
            return err or "no response"
        return str(d.get("error") or "")

    def play_noise(self, spec: dict) -> dict:
        """Ask the remote host to play one pink burst. Blocks until the sound stops."""
        d, err = self._post("/agent/play_noise", dict(spec), timeout=120.0)
        return d if d is not None else {"error": err or "no response"}

    def play_noise_multi(self, spec: dict) -> dict:
        """Every output's level burst in ONE staggered buffer. See `remote_measure`."""
        d, err = self._post("/agent/play_noise_multi", dict(spec), timeout=300.0)
        return d if d is not None else {"error": err or "no response"}

    def play_probe(self, params: MeasureParams) -> str:
        """Ask the remote host to play the level-check bursts. Blocks until the sound stops."""
        _d, err = self._post("/agent/play_probe", params.as_dict(), timeout=300.0)
        return err or (_d or {}).get("error", "") or ""

    def measure_prepare(self, params: MeasureParams) -> str:
        """Put the host into measurement mode and HOLD it. Slow (engines restart), which is the
        whole point: it happens BEFORE the recorder opens, not inside the play call."""
        _d, err = self._post("/agent/measure_prepare", params.as_dict(), timeout=180.0)
        return err or (_d or {}).get("error", "") or ""

    def measure_release(self) -> str:
        _d, err = self._post("/agent/measure_release", {}, timeout=120.0)
        return err or (_d or {}).get("error", "") or ""

    def card_gains(self, devices: list) -> dict:
        d, _err = self._post("/agent/card_gains", {"devices": list(devices or [])}, timeout=20.0)
        return (d or {}).get("gains", {})

    def set_card_gain(self, device: str, percent: int = 100) -> str:
        d, err = self._post("/agent/set_card_gain",
                            {"device": device, "percent": int(percent)}, timeout=20.0)
        return err or (d or {}).get("error", "") or ""

    def start_measure(self, params: MeasureParams) -> str:
        d, err = self._post("/agent/measure/start", params.as_dict(), timeout=15.0)
        if d is None:
            return ""
        if d.get("error"):
            return ""
        return str(d.get("id") or "")

    def job(self, job_id: str) -> JobState:
        if not job_id:
            return JobState(state="error", error="the host would not start a measurement")
        from urllib.parse import quote
        d, err = self._get(f"/agent/measure/job?id={quote(job_id)}", timeout=10.0)
        if d is None:
            # A poll that fails is NOT a failed measurement -- wifi drops, the sweep keeps
            # running. Report it as still running so the UI keeps polling rather than
            # throwing away a run that is minutes deep and still fine.
            return JobState(id=job_id, state="running", error=err)
        return JobState.from_dict(d)

    def cancel(self, job_id: str) -> str:
        _d, err = self._post("/agent/measure/cancel", {"id": job_id}, timeout=10.0)
        return err

    # -- transport -----------------------------------------------------------

    def _transport_from(self, d: dict | None, err: str) -> Transport:
        if d is None:
            return Transport(error=err or "no response")
        return Transport(running=str(d.get("running") or ""), error=str(d.get("error") or ""),
                         peak_db=d.get("level"), clipped=int(d.get("clipped", 0) or 0),
                         headroom_db=float(d.get("headroom") or 0.0),
                         makeup_db=float(d.get("makeup_db") or 0.0),
                         programme=dict(d.get("programme") or {}),
                         profile=str(d.get("profile") or ""),
                         capture_db=d.get("capture"),
                         capture_rms=list(d.get("capture_rms") or []),
                         playback_peak=list(d.get("playback_peak") or []),
                         playback_peak_by_out={int(k): float(v) for k, v in
                                               (d.get("playback_peak_by_out") or {}).items()},
                         path_problems=list(d.get("path_problems") or []),
                         volume_db=d.get("volume"))   # the appliance's own master level

    def play(self, profile: str, output: str = "") -> Transport:
        d, err = self._post("/api/play", {"profile": profile, "output": output},
                            timeout=30.0)
        return self._transport_from(d, err)

    def start(self, pb: Playback) -> Transport:
        # Big body (the filters travel as data), so a longer timeout than the other posts.
        d, err = self._post("/api/start", pb.as_dict(), timeout=120.0)
        return self._transport_from(d, err)

    def passthrough(self, output: str = "") -> Transport:
        d, err = self._post("/api/passthrough", {"output": output}, timeout=30.0)
        return self._transport_from(d, err)

    def stop(self) -> Transport:
        d, err = self._post("/api/stop", {})
        return self._transport_from(d, err)

    def transport(self) -> Transport:
        d, err = self._get("/api/state", timeout=4.0)
        return self._transport_from(d, err)

    def set_volume(self, db: float) -> str:
        _d, err = self._post("/api/volume", {"db": float(db)})
        return err

    def spectrum(self, capture: str, fs: int = 48000):
        """A tap on the REMOTE host's capture device.

        `capture` is ignored: it names a device on this computer, which is meaningless there.
        The agent taps whatever it was configured with (`remote --capture`), which is by
        definition the signal it is correcting.
        """
        return RemoteTap(self._url("/agent/live"))

    def cards(self) -> dict:
        d, err = self._get("/agent/cards", timeout=8.0)
        if d is None:
            return {"supported": False, "cards": [], "merged": {}, "error": err}
        return d

    def delete_profile(self, name: str) -> str:
        d, err = self._post("/agent/profile/delete", {"name": name}, timeout=15.0)
        return (d or {}).get("error", "") if d is not None else (err or "no response")

    def sources(self) -> dict:
        d, err = self._get("/agent/sources", timeout=6.0)
        return d if d is not None else {"error": err or "no response", "sources": []}

    def bluetooth(self) -> dict:
        d, err = self._get("/agent/bluetooth", timeout=12.0)
        return d if d is not None else {"available": False, "devices": [], "error": err}

    def bt_forget(self, mac: str) -> str:
        d, err = self._post("/agent/bluetooth/forget", {"mac": mac}, timeout=15.0)
        return (d or {}).get("error", "") if d is not None else (err or "no response")

    def bt_discoverable(self, on: bool) -> str:
        d, err = self._post("/agent/bluetooth/discoverable", {"on": bool(on)}, timeout=15.0)
        return (d or {}).get("error", "") if d is not None else (err or "no response")

    def get_config(self):
        from .hardware import HardwareConfig
        d, _err = self._get("/agent/config", timeout=8.0)
        # A host too old to have a routing model reports nothing; plain stereo is what it is
        # actually doing, so that is the honest answer rather than an error.
        return HardwareConfig.from_dict(d) if d else HardwareConfig.stereo()

    def put_config(self, cfg) -> str:
        bad = cfg.problems()
        if bad:
            return "; ".join(bad)
        d, err = self._post("/agent/config", cfg.as_dict(), timeout=15.0)
        if d is None:
            return err or "no response"
        return str(d.get("error") or "")

    # -- profiles ------------------------------------------------------------

    def profiles(self) -> list[ProfileRef]:
        d, _err = self._get("/agent/profiles", timeout=8.0)
        if d and isinstance(d.get("profiles"), list):
            items = d["profiles"]
            if items and isinstance(items[0], dict):
                return [ProfileRef(name=p.get("name", ""),
                                   content_hash=str(p.get("hash", "")),
                                   fingerprint=str(p.get("fingerprint", "")),
                                   size=int(p.get("size", 0) or 0)) for p in items]
            return [ProfileRef(name=str(n)) for n in items]
        # An older host: /api/state carries bare profile names and nothing else.
        st, _e = self._get("/api/state", timeout=4.0)
        return [ProfileRef(name=str(n)) for n in ((st or {}).get("profiles") or [])]

    def get_profile(self, name: str) -> bytes:
        import urllib.error
        import urllib.request
        from urllib.parse import quote
        try:
            with urllib.request.urlopen(self._url(f"/agent/profile?name={quote(name)}"),
                                        timeout=60.0) as r:
                return r.read()
        except (urllib.error.URLError, OSError, TimeoutError):
            return b""

    def put_profile(self, name: str, blob: bytes, play: bool = False) -> str:
        import urllib.error
        import urllib.request
        from urllib.parse import quote
        url = self._url(f"/api/upload_profile?name={quote(name)}&play={'1' if play else '0'}")
        req = urllib.request.Request(url, data=blob, method="POST",
                                     headers={"Content-Type": "application/zip"})
        try:
            with urllib.request.urlopen(req, timeout=120.0) as r:
                res = json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
            return str(e)
        # Only a genuine upload failure. `engine_error` is the playback engine's own state
        # and may be a stale message from some earlier attempt -- reporting it here made a
        # successful upload look failed.
        return str(res.get("error") or "")


class RemoteTap:
    """Live meters from another machine, over one long NDJSON response.

    A reader thread holds a single streaming HTTP response and keeps only the newest frame;
    `bands()` and `stereo()` read that. Newest-only on purpose — these drive meters, and a
    meter showing a queued frame from two seconds ago is worse than one that skipped.

    Analysis happens on the Pi and only the reduced result crosses the network: roughly 2 kB
    of spectrum plus 2 kB of stereo per frame at 30 Hz, about 120 kB/s. Streaming the audio
    instead would be a hundred times that and would still need the FFT done somewhere.

    This works because of the clock-driven renderer: the spectrogram already duplicates the
    current spectrum whenever a row is due and no new data arrived, so a 30 Hz feed into a
    240 rows/s renderer is a case it already handles. That was not designed for the network —
    it fell out of fixing the scroll jitter — but it is what makes this viable unchanged.
    """

    def __init__(self, url: str) -> None:
        import collections
        self.url = url
        self._lock = __import__("threading").Lock()
        self._f = None
        self._db = None
        self._stereo = None            # (n, 2) float32
        # A small JITTER BUFFER. Wifi delivers the 30 Hz frames in BURSTS -- ~10 arrive at once
        # every ~300 ms -- and collapsing each burst to its newest frame (which a meter would)
        # made the graphs update ~3x/s however fast the stream really was. The reader queues
        # every parsed frame here; pump() releases ONE per rendered frame, so a burst is spread
        # smoothly across the render instead of thrown away. Bounded so it stays near-live: it
        # holds ~one wifi burst (~0.4 s at 30 Hz), enough to release the whole burst before the
        # next arrives; if the render ever falls behind, the oldest frames drop rather than the
        # display lagging ever further.
        self._queue = collections.deque(maxlen=12)
        self._stop = False
        self._thread = None
        self._resp = None
        self.error = ""

    def pump(self) -> None:
        """Release the next queued frame into the current view. Called once per rendered frame
        by the GUI; a no-op-shaped complement to a local SpectrumMonitor, which reads live."""
        with self._lock:
            if self._queue:
                self._db, self._stereo = self._queue.popleft()

    def start(self) -> bool:
        import threading
        self._stop = False
        self._thread = threading.Thread(target=self._read, daemon=True, name="remote-tap")
        self._thread.start()
        return True

    def _read(self) -> None:
        import time
        import urllib.error
        import urllib.request
        import numpy as np
        # Reconnect loop: the stream ENDS whenever the engine restarts (the host drops the tap
        # so the new engine can take over the shared capture) or on a network blip. Without
        # reconnecting, the graphs froze the first time playback changed on the Pi and never
        # came back. Back off on repeated failure so a Pi that is down is not hammered.
        backoff = 0.5
        while not self._stop:
            try:
                self._resp = urllib.request.urlopen(self.url, timeout=15.0)
            except (urllib.error.URLError, OSError, ValueError) as e:
                self.error = f"live telemetry unavailable: {e}"
                if self._stop:
                    return
                time.sleep(backoff)
                backoff = min(backoff * 2, 4.0)
                continue
            self.error = ""
            backoff = 0.5
            # read1() returns whatever bytes are available (a burst over wifi); split into
            # complete lines and QUEUE every frame -- pump() spreads them across the render.
            # Parsing is cheap (~0.25 ms) so keeping all 30/s costs a few ms of CPU; the bounded
            # queue is what keeps it near-live if the render ever falls behind.
            buf = b""
            try:
                while not self._stop:
                    chunk = self._resp.read1(1 << 16)
                    if not chunk:
                        break                       # stream closed
                    buf += chunk
                    if b"\n" not in buf:
                        continue
                    lines = buf.split(b"\n")
                    buf = lines.pop()               # keep the trailing partial line
                    for ln in lines:
                        if not ln.strip():
                            continue
                        try:
                            d = json.loads(ln)
                        except ValueError:
                            continue                # a partial/garbled line
                        f = d.get("f")
                        db = d.get("db")
                        st = d.get("st")
                        db_a = (np.frombuffer(base64.b64decode(db), dtype="<f4")
                                if db else None)
                        st_a = None
                        if st:
                            raw = np.frombuffer(base64.b64decode(st), dtype="<i2")
                            st_a = (raw.astype(np.float32) / 32767.0).reshape(-1, 2)
                        with self._lock:
                            if f and self._f is None:   # grid: sent once at the head
                                self._f = np.frombuffer(base64.b64decode(f), dtype="<f4")
                            self._queue.append((db_a, st_a))
            except (OSError, ValueError) as e:
                self.error = str(e)
            finally:
                try:
                    if self._resp is not None:
                        self._resp.close()
                except Exception:
                    pass
                self._resp = None
            # Stream ended (or errored): drop the stale grid so a reconnect re-primes it, then
            # loop to reconnect unless we were asked to stop.
            with self._lock:
                self._f = None
            if not self._stop:
                time.sleep(backoff)

    def bands(self):
        with self._lock:
            if self._f is None or self._db is None:
                return None
            if len(self._f) != len(self._db):
                return None            # a frame torn across a reconnect
            return self._f.copy(), self._db.copy()

    def stereo(self, n: int = 2048):
        with self._lock:
            x = self._stereo
            if x is None or not len(x):
                return None
            x = x[-int(max(n, 16)):].copy()
        return x[:, 0], x[:, 1]

    def stop(self) -> None:
        self._stop = True
        try:
            if self._resp is not None:
                self._resp.close()     # unblocks the reader, which is parked in read()
        except Exception:
            pass
        self._resp = None

