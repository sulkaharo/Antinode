"""Control a CamillaDSP subprocess for passthrough / corrected playback, and
talk to its WebSocket control API (levels, volume, clip count, hot-swap).

Shared by both front-ends. Writes filters/live.yml from the current corrections,
launches CamillaDSP with a WebSocket port, and surfaces state/errors/levels.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time

# Module level on purpose. This used to be imported locally in each method that
# needed it, and `_spawn` simply didn't have one — so pressing Play raised
# NameError: name 'plat' is not defined, at the moment the engine was launched.
# `plat` imports nothing but stdlib, so there is no circular-import reason for the
# local form, and one import cannot be forgotten in a fifth method.
from . import plat

# Sample-format-shaped complaints in the engine log. A cheap USB DAC has no F32 stream, so
# start() falls back through formats until one opens; these words say "wrong format, try
# another" as opposed to "this device will never open".
_FORMAT_HINTS = ("format", "unsupported", "unknown variant", "samplerate", "sample rate")


def _alsa_device(name: str) -> str:
    """Resolve a device string to one the ALSA backend can actually open. See devices.alsa_name --
    kept as a name because this module's callers use it, but there is one implementation."""
    from .devices import alsa_name
    return alsa_name(name)


#: Generic CamillaDSP errors that are a CONSEQUENCE, not the cause -- when the capture or
#: playback thread dies, the pipeline logs one of these AFTER the real reason.
_GENERIC_ERRORS = ("message channel error", "thread has already stopped",
                   "processing loop", "playback thread", "capture thread")


def _best_error(log: str) -> str:
    """The most INFORMATIVE error from an engine log, ANSI already stripped.

    CamillaDSP logs the real reason first ("Capture error: snd_pcm_hw_params_set_rate failed")
    and a generic follow-up last ("Message channel error: receiving on an empty and disconnected
    channel"). Taking the last ERROR line surfaced the useless one -- which is why every AirPlay
    capture failure read as the same opaque "Message channel error" and took a live camilladsp
    run to diagnose. Prefer the last SPECIFIC error over the generic consequences; a fatal
    config error also carries its detail on the following line ("Invalid config file!" then
    "devices: unknown variant ..."), so fold that in.
    """
    lines = log.splitlines()
    idx = [i for i, ln in enumerate(lines) if "ERROR" in ln]
    if not idx:
        tail = log.strip().splitlines()
        return " ".join(tail[-2:]) if tail else ""
    specific = [i for i in idx if not any(g in lines[i].lower() for g in _GENERIC_ERRORS)]
    i = (specific or idx)[-1]
    msg = re.sub(r"^.*?ERROR\s*\[[^\]]*\]\s*(?:<[^>]*>\s*)?", "", lines[i]).strip()
    for extra in lines[i + 1:i + 3]:
        if extra.strip() and "INFO" not in extra and "ERROR" not in extra:
            msg = f"{msg} {extra.strip()}"
            break
    return msg


def _capture_open_race(log: str) -> bool:
    """Is this the transient snd-aloop shared-capture open race, worth re-spawning?

    A dsnoop over snd-aloop alternates open / EINVAL on a fresh open ("unable to open slave"),
    because snd-aloop toggles an internal state per attempt -- so the very next open succeeds.
    Matching this narrowly (only the slave-open / capture snd_pcm_open EINVAL) means a genuinely
    dead or misconfigured device is NOT caught here and still fails fast, no retry hang.
    """
    low = log.lower()
    if "unable to open slave" in low:
        return True
    return ("invalid argument" in low
            and ("snd_pcm_open" in low or "capture error" in low or "dsnoop" in low))


def _format_worth_retrying(log: str) -> bool:
    """Should start()'s fallback loop try the NEXT sample format, given the engine log?

    Classified from the WHOLE log passed in, not just the last line. CamillaDSP prints the
    real cause ("snd_pcm_hw_params_set_format failed") and THEN a generic "Message channel
    error" as the final line -- and poll_error only ever sees that final line. Reading
    last-line-only made a genuine format failure look non-format-shaped, so the loop gave up
    after the first (stale-cached) format and never reached the S24_3_LE a card actually
    supports. That is exactly how playback died silently on a USB card that does only S16/S24
    -- an afternoon of "AirPlay is connected but nothing comes out". Keep the classification
    over the whole log, and keep this guarded by test_camilla.

    A missing binary is never a format problem: no format conjures an engine that isn't there.
    """
    low = log.lower()
    if "binary not found" in low:
        return False
    return any(w in low for w in _FORMAT_HINTS)



#: SCHED_FIFO priority for the engine. It writes the DAC, so it is the process in this chain
#: closest to the hardware and gets the top of our band: engine 25 > antinode-tee 20 >
#: bluealsa-aplay 15. All well under the kernel's own audio threads.
RT_PRIORITY = 25

_rt_ok: bool | None = None


def _rt_prefix() -> list:
    """`chrt -f N` if -- and only if -- that actually works here, else nothing.

    CamillaDSP is the DSP loop that feeds the DAC and it ran at plain time-sharing while the tee
    that feeds IT ran real-time, which is the wrong way round: the process nearest the hardware
    has the least slack. It takes no flag of its own, so the scheduling class is applied at spawn.

    The probe matters more than the prefix. An unprivileged process may only ask for SCHED_FIFO
    within RLIMIT_RTPRIO, and if the limit is too low `chrt` exits non-zero -- which, as a command
    prefix, means the ENGINE NEVER STARTS. Silence is a far worse outcome than jitter, so this
    asks `chrt` to do the thing on /bin/true first and only prefixes when that succeeded. Probed
    once: the answer is a property of the service's limits, which do not change while it runs.
    """
    global _rt_ok
    if _rt_ok is None:
        try:
            _rt_ok = subprocess.run(["chrt", "-f", str(RT_PRIORITY), "true"],
                                    capture_output=True, timeout=5).returncode == 0
        except Exception:
            _rt_ok = False          # no chrt at all: macOS, or a stripped image
    return ["chrt", "-f", str(RT_PRIORITY)] if _rt_ok else []


def _preferred_format(output: str, formats: list, cached: str | None) -> str:
    """Which playback format to TRY FIRST on `output`.

    Asked of the device, not remembered. `_pb_format` caches whatever last worked, and that turns a
    transient failure into a permanent downgrade: a DAC switched off and on again is briefly absent,
    the first start attempt at 24-bit fails because the device is still enumerating, the fallback
    loop settles on S16_LE -- and every start after that prefers 16-bit forever, on hardware that
    advertises 24. Observed exactly that: "I turned the Mains DAC off and back on. Audio returned
    but volume dropped a lot", with the engine running S16_LE against a card whose stream0 lists
    both `Altset 1 Format: S16_LE` and `Altset 2 Format: S24_3LE`.

    So the device's own advertised formats win, in the engine's preference order. The cache is only
    consulted when the device will not say -- which is the case it was always really for.
    """
    try:
        from . import devices as _dev
        offered = {f.upper().replace("_", "") for f in
                   (_dev.offers(output, capture=False).formats_offered or ())}
    except Exception:
        offered = set()
    if offered:
        for f in formats:                       # engine order = best first
            if f.upper().replace("_", "") in offered:
                return f
    return cached or formats[0]


class ConfigRefused(RuntimeError):
    """The choke point said no. Distinct from a websocket that merely failed.

    Both used to raise `RuntimeError` and both were caught by `except Exception: pass  # fall
    through to a full restart` -- so a config `config_problems` had just REFUSED was then spawned
    by the restart path. The guard whose whole purpose is "playing on uncorrected is worse than not
    swapping" was, on that path, the thing that caused it.

    A transport failure genuinely should fall through: the engine may have died and a respawn is
    the recovery. A refusal must not, because the config is the problem and restarting changes
    nothing about it.
    """


class CamillaWS:
    """Minimal synchronous CamillaDSP WebSocket client.

    Protocol: request is a JSON string (no-arg) or {"Cmd": value}; response is
    {"Cmd": {"result": "Ok", "value": ...}}. One connection, guarded by a lock so
    a level-polling thread and control calls don't interleave on the socket.
    """

    def __init__(self, port: int = 1234) -> None:
        self.port = port
        self.ws = None
        self.lock = threading.Lock()
        #: The last config this engine was given, so a swap can be checked against what it
        #: REPLACES. Non-regression is the half of the invariant self-consistency cannot reach: a
        #: config with no Conv filters is perfectly well-formed, and wrong only relative to the
        #: one it displaces.
        self._last_cfg: dict | None = None

    def connect(self, retries: int = 25, delay: float = 0.1) -> bool:
        from websocket import create_connection
        for _ in range(retries):
            try:
                self.ws = create_connection(f"ws://127.0.0.1:{self.port}", timeout=3)
                return True
            except OSError:
                time.sleep(delay)
        self.ws = None
        return False

    def close(self) -> None:
        with self.lock:
            if self.ws:
                try:
                    self.ws.close()
                except Exception:
                    pass
            self.ws = None

    def _cmd(self, cmd):
        name = cmd if isinstance(cmd, str) else next(iter(cmd))
        with self.lock:
            if not self.ws:
                return None
            self.ws.send(json.dumps(cmd))
            r = json.loads(self.ws.recv()).get(name, {})
        if r.get("result") != "Ok":
            raise RuntimeError(f"{name}: {r}")
        return r.get("value")

    def state(self):
        return self._cmd("GetState")

    def capture_rms(self):
        return self._cmd("GetCaptureSignalRms")

    def playback_peak(self):
        return self._cmd("GetPlaybackSignalPeak")

    def clipped(self):
        return self._cmd("GetClippedSamples")

    def signal_levels(self):
        """Playback and capture RMS and peak for every channel, in ONE round trip.

        Measured on the appliance (CamillaDSP 4.1.3): 0.20 ms. `levels()` below makes three calls
        for less, which is fine at the status poll's rate and not at the live stream's 15 Hz.
        Deliberately not `GetSignalLevelsSinceLast`: "since last" is per-connection state, and this
        connection is shared by every caller in the service.
        """
        return self._cmd("GetSignalLevels")

    def get_volume(self):
        return self._cmd("GetVolume")

    def set_volume(self, db: float):
        return self._cmd({"SetVolume": float(db)})

    def set_config_json(self, cfg: dict, replaces_processing: bool = False):
        """Hot-swap the pipeline. CamillaDSP applies it seamlessly if the
        `devices` section is unchanged (no stream restart).

        THE choke point: every path that changes what an engine is doing comes through here, so
        this is where a config is checked before it can be believed. `export.config_problems`
        says what must never be sent; a config that would silently drop a channel's correction is
        REFUSED rather than applied, because playing on uncorrected is worse than not swapping.

        `replaces_processing=True` is for measurement, which legitimately rebuilds the whole
        chain. It is an explicit statement of intent rather than an exemption inferred from the
        caller, so a new caller has to say what it is doing instead of quietly inheriting a
        licence to strip filters.
        """
        from . import export
        problems = export.config_problems(
            cfg, previous=None if replaces_processing else self._last_cfg)
        if problems:
            raise ConfigRefused("refusing to apply this config: " + "; ".join(problems))
        r = self._cmd({"SetConfigJson": json.dumps(cfg)})
        self._last_cfg = cfg
        return r


def _filters_dir() -> str:
    """Absolute directory for the transient engine config and filter wavs.

    Under the app home, not the working directory. These files are regenerated on every
    start, so relocating them loses nothing - but a relative path meant the engine could
    only be started from the repo root.
    """
    from .store import home
    d = os.path.join(home(), "filters")
    os.makedirs(d, exist_ok=True)
    return d


class Camilla:
    def __init__(self, binary: str | None = None, port: int = 1234) -> None:
        # Search our bin dir, then PATH, then the working directory. abspath() on a bare
        # filename resolves against the CURRENT DIRECTORY, so the engine used to be
        # findable only when the app was launched from the repo root - every packaged
        # install and every desktop launcher starts elsewhere and failed.
        self.binary = (plat.find_camilla_binary(binary)
                       or os.path.abspath(binary or plat.camilla_binary_name()))
        self.port = port
        self.proc: subprocess.Popen | None = None
        self._tee_proc: subprocess.Popen | None = None
        self._steer_proc: subprocess.Popen | None = None
        self.ws = CamillaWS(port)
        self.mode = ""
        self.error = ""
        self.headroom = 0.0     # dB of boost baked out to avoid clipping
        #: The master fader level this engine should run at, remembered across respawns.
        #:
        #: CamillaDSP starts every process with its fader at UNITY, and the level was only
        #: re-asserted after `start()` returned -- so each restart played about a second at full
        #: level before dropping to the configured one. Reported as "when playback changes are
        #: applied there's about 1 second when volume is higher". None means nobody has said yet.
        self.master_db = None
        self._devices_key = None  # to decide hot-swap vs restart
        self._content_key = None  # non-volume config signature (structural changes → restart)
        # Per-playback-device known-good sample format. The CoreAudio backend needs
        # a format the device physically exposes; cheap USB DACs have no F32 stream,
        # so we fall back through formats on start and remember the winner here.
        self._pb_format: dict[str, str] = {}
        # Called just before the engine (re)opens the SHARED loopback capture. The remote sets
        # this to drop the live-spectrum tap: the tap and engine share one dsnoop ring, and the
        # engine MUST be its creator, so any tap still attached across a restart is released
        # first -- otherwise the new engine cannot take over the ring and its capture fails.
        self.pre_shared_capture = None
        # Serialize start/stop so a resume thread and a transport click can never
        # both spawn a subprocess (reentrant: start() calls stop()).
        self._lock = threading.RLock()
        home = os.environ.get("CORRECTOR_HOME", os.path.expanduser("~/.corrector"))
        self._pidfile = os.path.join(home, f"camilladsp-{port}.pid")
        # Per-instance config + log filenames so a group of engines (mains on 1234, sub on 1235,
        # ...) never clobber each other's files. The default port keeps the historic names so
        # anything that reads live.yml directly still finds it.
        self._cfg_name = "live.yml" if port == 1234 else f"live-{port}.yml"
        self._log_name = "camilladsp.log" if port == 1234 else f"camilladsp-{port}.log"

    # -- singleton bookkeeping ------------------------------------------------

    def _read_pidfile(self) -> int | None:
        try:
            with open(self._pidfile, encoding="utf-8") as fh:
                return int(fh.read().strip())
        except (OSError, ValueError):
            return None

    def _write_pidfile(self, pid: int) -> None:
        try:
            os.makedirs(os.path.dirname(self._pidfile), exist_ok=True)
            with open(self._pidfile, "w", encoding="utf-8") as fh:
                fh.write(str(pid))
        except OSError:
            pass

    def _clear_pidfile(self) -> None:
        try:
            os.remove(self._pidfile)
        except OSError:
            pass

    @staticmethod
    def _terminate(pid: int) -> None:
        """Graceful terminate, then force-kill if it doesn't exit within ~1 s.
        Cross-platform (SIGTERM/SIGKILL on Unix, taskkill on Windows)."""
        plat.terminate_pid(pid)
        for _ in range(20):
            if not plat.pid_alive(pid):
                return
            time.sleep(0.05)
        plat.terminate_pid(pid, force=True)

    # -- config assembly ------------------------------------------------------

    def _config(self, mode, fs, out_channels, corrections, capture, output,
                channel_gains, channel_delays, loudness, bass, makeup_db=0.0,
                lf_modes=None, playback_format=None, capture_loopback=False,
                strips=None, in_channels=2, cap_sections=None):
        from .export import save_corrections, build_config, headroom_volumes
        # The Alsa backend can only open an ALSA device string. A desktop hands us the device
        # by its PortAudio DISPLAY name ("USB HIFI Audio: Audio (hw:3,0)"), and picking a
        # remote engine's device meant a name that host cannot open -- snd_pcm_open failed.
        # Resolve display names to hw:CARD,DEV here, on the machine that will open them.
        backend = plat.camilla_backend()
        fmts = plat.camilla_formats(self.binary)
        playback_format = playback_format or fmts[0]
        # The capture side has to use the same SPELLING or the config never parses; it
        # keeps the widest PRECISION, since the fallback loop tunes playback only.
        capture_format = fmts[0]
        cap_rate = None
        if backend.startswith("Alsa"):
            capture, output = _alsa_device(capture), _alsa_device(output)
            # A snd-aloop loopback (AirPlay) is stuck at its source rate -- shairport cannot
            # emit 48 kHz -- so capture it at its OWN rate and resample up, rather than demand
            # 48 kHz of a 44.1 kHz device and fail snd_pcm_hw_params. Raw hw: (not plughw) so
            # ALSA does no resampling of its own; CamillaDSP does it, reliably.
            from . import devices as _dev, sources
            # The cable's CHANNEL count, like its format, is the tee's answer and not the routing's.
            # snd-aloop requires both ends of a subdevice to agree, so an 8-channel source fanned out
            # to an engine configured for the routing's two inputs fails to open at all. More
            # channels than the routing uses is harmless (the mixer simply ignores the extras);
            # fewer would make a send reference a source channel that does not exist, which is the
            # "Invalid source channel" refusal -- so the device's own count is the safe answer.
            dev_ch = _dev.running(capture).channels
            if dev_ch and int(dev_ch) > int(in_channels):
                in_channels = int(dev_ch)
            native = sources.loopback_native(capture)
            if native:
                # RATE and FORMAT are two separate facts about the device, and this used to read the
                # format only when the rate ALSO differed. That held for as long as the source was
                # AirPlay -- 44.1 kHz against a 48 kHz correction, so the branch always ran -- and
                # broke the moment the tee's source became a 48 kHz card: the rates matched, the
                # format was left at the default F32_LE, and a fan-out carrying S24_3LE refused it
                # with "snd_pcm_hw_params_set_format failed". Nothing played, from either card.
                capture_format = native[1] or capture_format
            if native and native[0] != fs:
                cap_rate = native[0]
                capture = capture.replace("plughw:", "hw:")
        files = save_corrections(_filters_dir(), corrections) if mode == "corrected" else {}
        cvol, pvol, self.headroom = headroom_volumes(corrections)
        #: Remembered for the same reason as `headroom`: a desktop asks the engine what level it is
        #: playing at so it can REFLECT rather than impose, and "what makeup is in force" has no
        #: other answer once the config is built.
        self.makeup_db = float(makeup_db or 0.0)
        cfg = build_config(
            fs=fs, out_channels=out_channels, corr_files=files,
            capture_device=capture, playback_device=output, backend=plat.camilla_backend(),
            capture_format=capture_format,
            # Never passed until now, so it defaulted to False on every start and the
            # WASAPI loopback capture path -- the whole point of which is capturing system
            # audio on Windows with NO virtual cable installed -- was unreachable code.
            capture_loopback=bool(capture_loopback),
            volume_db=cvol if mode == "corrected" else pvol,
            makeup_db=makeup_db,
            channel_gains=channel_gains if mode == "corrected" else None,
            channel_delays=channel_delays if mode == "corrected" else None,
            loudness=loudness, bass=bass,
            lf_modes=lf_modes if mode == "corrected" else None,
            # Modal decay shaping, and it was NEVER passed here. `build_config` has taken
            # `cap_sections` all along and only `_hotswap_pipeline` and the measurement path ever
            # supplied it, so a fresh START -- every boot resume, every profile change, every
            # desktop /api/start -- silently played without the shaping the profile was designed
            # with. Found on the reference appliance: its engaged profile carries a cap section for
            # channel 4 and the running engine's chain for that channel was
            # `corr_4, hp_4, volume, limiter`, with no `cap_4_0` anywhere.
            cap_sections=cap_sections if mode == "corrected" else None,
            playback_format=playback_format,
            # Routing applies in passthrough too: a crossover and a delay are properties of
            # the system, not of the correction, and bypassing them would send full-range
            # signal to a tweeter.
            strips=strips, in_channels=in_channels)
        if cap_rate:
            # Capture the loopback at its own rate; CamillaDSP resamples it up to fs AND disciplines
            # the clock. The AirPlay source and the DAC are independent crystals: with rate-adjust
            # OFF, AsyncSinc ran a FIXED 44.1->48k ratio and the drift (tens of ppm) walked the
            # buffer until it under/overran on a long session. ON, CamillaDSP nudges the loopback's
            # rate-shift control to track the DAC -- bounded, non-accumulating drift compensation,
            # exactly one async resampler per clock boundary. It only flapped before because the
            # capture went through a plug/dsnoop layer that could not be rate-shifted; the tee's raw
            # hw: single-reader fanout CAN (CamillaDSP logs "Capture device supports rate adjust").
            # Verified: a couple of settling nudges then steady, 0 underruns over a soak.
            cfg["devices"]["capture_samplerate"] = cap_rate
            cfg["devices"]["resampler"] = {"type": "AsyncSinc", "profile": "Balanced"}
        # rate-adjust is DERIVED from the resampler, never set alongside it: with no resampler the
        # servo shifts the capture device's rate instead, and engines sharing one snd-aloop card then
        # fight over its timer. See export.enforce_rate_adjust.
        from .export import enforce_rate_adjust
        cfg = enforce_rate_adjust(cfg)
        # DIRECT MODE, last and deliberately tiny: chunksize and the target_level derived from it.
        # Everything else must come out of the ordinary build above, or the two paths are not
        # comparable and an A/B between them says nothing. `tests/test_direct_mode.py` asserts the
        # whole difference is `direct.ALLOWED_DIFF` and that this call is a byte-for-byte no-op
        # when the mode is off.
        from . import direct
        return direct.overlay(cfg, capture)

    # -- lifecycle ------------------------------------------------------------

    def _reap_others(self, keep_pid: int | None = None) -> int:
        """Kill every CamillaDSP instance of our binary *except* keep_pid.

        Two independent guarantees against a lingering/duplicate instance:
        (1) the PID-file records the exact process we last spawned — killed
            deterministically even across a crash, force-quit or SIGKILL of the
            GUI (which orphans the child to launchd, PPID 1); and
        (2) `pgrep` on our absolute binary path sweeps up anything else — e.g. a
            manual `./camilladsp` launch or a PID-file we lost. An unrelated
            CamillaDSP install elsewhere is matched by neither.
        This is what makes "at most one CamillaDSP" an invariant rather than a
        best-effort: a second instance can never survive a start()."""
        victims = set()
        pid = self._read_pidfile()
        if pid:
            victims.add(pid)
        victims.update(plat.find_pids_by_binary(self.binary))   # pgrep / tasklist sweep
        victims.discard(keep_pid)
        victims.discard(os.getpid())
        # Group-aware: a SIBLING engine (mains on 1234, sub on 1235, ...) runs the same binary, so
        # the pgrep sweep would sweep it up and one instance's start() would murder the others.
        # Keep any live pid recorded in ANOTHER port's pidfile -- only this instance's own previous
        # process, and true strays with no pidfile, should die.
        victims -= self._sibling_pids()
        for v in victims:
            self._terminate(v)
        return len(victims)

    def _sibling_pids(self) -> set:
        """Live pids of OTHER corrector-managed engines, from their camilladsp-<port>.pid files."""
        import glob
        keep = set()
        mine = os.path.basename(self._pidfile)
        for pf in glob.glob(os.path.join(os.path.dirname(self._pidfile), "camilladsp-*.pid")):
            if os.path.basename(pf) == mine:
                continue
            try:
                p = int(open(pf, encoding="utf-8").read().strip())
            except (OSError, ValueError):
                continue
            if plat.pid_alive(p):
                keep.add(p)
        return keep

    def _keys(self, cfg) -> tuple:
        """(devices_key, content_key) for the hot-swap decision. content_key is the
        whole config EXCEPT the master gain value: a live SetConfigJson is only
        fully reliable for trivial changes; swapping FIRs, mode, loudness or bass
        over a running stream can leave stale filters loaded (audible as
        "passthrough still sounds corrected", or a volume that won't recover). So
        hot-swap ONLY when nothing but the volume/makeup gain changed; anything
        structural gets a clean restart — the same thing an app restart does."""
        import copy
        devices_key = json.dumps(cfg["devices"], sort_keys=True)
        cc = copy.deepcopy(cfg)
        try:
            cc["filters"]["volume"]["parameters"]["gain"] = 0.0
        except (KeyError, TypeError):
            pass
        return devices_key, json.dumps(cc, sort_keys=True)

    def _close_log(self) -> None:
        """Close the engine's stderr file if we hold it open.

        stop() already does this on the happy path; the failure paths in _spawn did not,
        and the fetch-and-retry path opened a SECOND handle over the first. Invisible on
        POSIX, where an open file can be unlinked -- on Windows it cannot, so the leaked
        handle surfaced as WinError 32 the first time the suite ran there, when a test's
        TemporaryDirectory tried to delete camilladsp.log out from under it.
        """
        if getattr(self, "_log", None):
            try:
                self._log.close()
            except Exception:
                pass
            self._log = None

    def _stop_tee(self) -> None:
        """Stop the analog-direct pipe tee and optional surround steerer child processes."""
        for attr in ("_steer_proc", "_tee_proc"):
            p = getattr(self, attr, None)
            setattr(self, attr, None)
            if p is None:
                continue
            try:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _analog_tap_spec(self, cfg: dict):
        """Return (exe, cap_dev, channels, fs, fmt) when analog-direct should pipe via antinode-tee.

        In analog-direct mode on Linux, CamillaDSP captures the same card it plays on (ADC8x ->
        DAC8x, one crystal). Running `antinode-tee` in front of CamillaDSP's `Stdin` keeps the
        exact same crystal lock (no resampler, no extra snd-aloop hop) while writing a non-blocking
        copy to `feeder.ANALOG_TAP_WRITE_PLUG` so the live spectrum and display stay live even when
        TOSLINK is silent or disconnected.
        """
        if not plat.IS_LINUX:
            return None
        from . import direct, feeder
        if not direct.analog_wanted():
            return None
        devs = cfg.get("devices") or {}
        cap = devs.get("capture") or {}
        pb = devs.get("playback") or {}
        cap_dev = str(cap.get("device") or "")
        pb_dev = str(pb.get("device") or "")
        if cap.get("type") != "Alsa" or pb.get("type") != "Alsa" or not cap_dev or cap_dev != pb_dev:
            return None
        exe = feeder.binary()
        if not exe:
            return None
        ch = int(cap.get("channels") or 0)
        fs = int(devs.get("samplerate") or 48000)
        fmt = str(cap.get("format") or "S32_LE")
        if ch < 1:
            return None
        return (exe, cap_dev, ch, fs, fmt)

    @staticmethod
    def _to_stdin_cfg(cfg: dict) -> dict:
        import copy
        out = copy.deepcopy(cfg)
        cap = (out.get("devices") or {}).get("capture") or {}
        out["devices"]["capture"] = {
            "type": "Stdin",
            "channels": int(cap.get("channels") or 2),
            "format": str(cap.get("format") or "S32_LE"),
        }
        return out

    def _spawn(self, cfg, mode) -> bool:
        """Write the config, launch CamillaDSP and verify it reached Running.
        Returns True if it is running; otherwise self.error holds the reason."""
        from .export import config_problems, write_config

        # The choke point, on the SPAWN path. It used to run only inside `set_config_json`, so a
        # hot-swap was checked and a fresh start was not -- and a fresh start is the boot resume,
        # every profile change, and every secondary-engine build. The bug this guard exists for
        # ("a channel that WAS corrected and now is not") shipped three times, and the path that
        # plays after a reboot was never covered.
        #
        # `previous=self._last_cfg` where there is one. On the very first spawn there is nothing to
        # regress FROM, so the non-regression half legitimately cannot fire; the structural half
        # (a mixer wider than its stream, a filter on a channel that does not exist) still does,
        # and that is the half that turns into "Invalid argument (22)" and silence.
        # `self.ws._last_cfg`, not `self._last_cfg`: the running config is tracked on the
        # websocket object, which is the thing that applies swaps. Writing the shorter one would
        # have been an AttributeError on every single spawn -- caught here only because the
        # attribute was looked up rather than assumed.
        # An explicit passthrough request intentionally bypasses corrections; every other
        # mode checks non-regression against the previous running config.
        spec = self._analog_tap_spec(cfg)
        run_cfg = self._to_stdin_cfg(cfg) if spec else cfg
        prev = None if mode == "passthrough" else getattr(self.ws, "_last_cfg", None)
        problems = config_problems(run_cfg, previous=prev)
        if problems:
            self.error = "refusing to start this config: " + "; ".join(problems)
            return False

        cfgpath = os.path.join(_filters_dir(), self._cfg_name)
        write_config(cfgpath, run_cfg)
        self._stop_tee()
        tee_stdin = None
        if spec:
            import shutil as _shutil
            from . import feeder, hardware as _hw
            exe, cap_dev, ch, fs, fmt = spec
            try:
                self._tee_proc = subprocess.Popen(
                    _rt_prefix() + [exe, "-b", "256", "-c", str(ch), "-r", str(fs),
                                    "-f", fmt, cap_dev, "-", feeder.ANALOG_TAP_WRITE_PLUG],
                    stdout=subprocess.PIPE, **plat.popen_kwargs())
                tee_stdin = self._tee_proc.stdout
                if ch == 8 and fmt == "S32_LE" and getattr(_hw.load(), "surround_steer", False):
                    from .store import home as _home
                    steer_exe = (
                        _shutil.which("antinode-steer")
                        or os.path.join(_home(), "bin", "antinode-steer")
                        or "/usr/local/bin/antinode-steer"
                    )
                    if not os.path.isfile(steer_exe):
                        steer_exe = "/usr/local/bin/antinode-steer"
                    if os.path.isfile(steer_exe):
                        self._steer_proc = subprocess.Popen(
                            [steer_exe, "--rate", str(fs)],
                            stdin=tee_stdin, stdout=subprocess.PIPE, **plat.popen_kwargs())
                        try:
                            tee_stdin.close()
                        except Exception:
                            pass
                        tee_stdin = self._steer_proc.stdout
            except OSError:
                self._stop_tee()
                run_cfg = cfg
                write_config(cfgpath, run_cfg)
                tee_stdin = None
        try:
            # stderr goes to a FILE, never to a pipe. With stderr=PIPE nobody drains the
            # pipe while the engine runs, so once CamillaDSP has written ~64 KB of log
            # (it logs on every start, config change and rate adjustment) it BLOCKS on
            # write. A blocked engine stops passing audio and cannot answer terminate(),
            # so stop() waited its full 2 s timeout and then had to SIGKILL -- which is
            # why quitting the app appeared to hang. A file also survives the process, so
            # the reason for a failed start is now on disk instead of being lost.
            self._logpath = os.path.join(_filters_dir(), self._log_name)
            self._close_log()          # a previous handle would leak -- see _close_log
            self._log = open(self._logpath, "w+b")
            self.proc = subprocess.Popen(
                _rt_prefix() + [self.binary, cfgpath, "-p", str(self.port)],
                stdin=tee_stdin,
                stdout=subprocess.DEVNULL, stderr=self._log,
                **plat.popen_kwargs())     # no console window on Windows
            if tee_stdin is not None:
                try:
                    tee_stdin.close()  # child owns the read end; parent closes so EPIPE propagates
                except Exception:
                    pass
            self.mode = mode
            self._write_pidfile(self.proc.pid)
        except FileNotFoundError:
            # A frozen build has no installer step, so the engine may simply never have been
            # fetched. Try once, here, rather than telling the user to run a script that does
            # not exist in that build.
            from . import engine
            got, why = engine.ensure_engine()
            if got:
                self.binary = got
                try:
                    self._close_log()
                    self._log = open(self._logpath, "w+b")
                    self.proc = subprocess.Popen(
                        _rt_prefix() + [self.binary, cfgpath, "-p", str(self.port)],
                        stdout=subprocess.DEVNULL, stderr=self._log,
                        **plat.popen_kwargs())
                    self.mode = mode
                    self._write_pidfile(self.proc.pid)
                except OSError as e:
                    self.error = f"{why}, but it would not start: {e}"
                    self.proc, self.mode = None, ""
                    self._close_log()
                    return False
            else:
                self.error = why
                self.proc, self.mode = None, ""
                self._close_log()
                return False
        if self.ws.connect():
            # BEFORE the Running poll below, which is the whole point: the control socket answers
            # while the audio devices are still opening, so this lands before a sample is played.
            # Asserting it after `start()` returned meant every restart began at unity.
            if self.master_db is not None:
                try:
                    self.ws.set_volume(self.master_db)
                except Exception:
                    pass
            # Opening the audio devices takes a moment, and a bad playback format
            # only fails a second or two in (CamillaDSP then exits). Poll until it
            # reaches Running or the process exits — checking once, immediately,
            # would wrongly accept a config that is about to die.
            import time
            deadline, st = time.time() + 4.0, None
            while time.time() < deadline:
                if self.proc.poll() is not None:      # exited during device open
                    self.poll_error()
                    break
                try:
                    st = self.ws.state()
                except Exception as e:
                    st = str(e)
                if st == "Running":
                    self.error = ""
                    break
                time.sleep(0.15)
            else:
                if not self.error:
                    self.error = f"camilladsp did not reach Running (last state {st})"
        else:
            self.poll_error()
            if not self.error and self.running():
                self.error = "camilladsp started but WebSocket did not respond"
        if not self.running():          # spawn failed/exited — no live pidfile
            self._stop_tee()
            self._clear_pidfile()
        ok = bool(self.running() and not self.error)
        if ok:
            # Record what is now running, so the NEXT config -- swap or spawn -- has something to
            # be judged a regression against. Without this the non-regression half of the choke
            # point only ever worked across hot-swaps, and a profile change that went through a
            # respawn reset the comparison to "no previous" every time.
            self.ws._last_cfg = run_cfg
        return ok

    def start(self, mode: str, fs: int, out_channels: int, corrections: dict,
              capture: str, output: str, channel_gains: dict | None = None,
              channel_delays: dict | None = None, loudness: dict | None = None,
              bass: dict | None = None, makeup_db: float = 0.0,
              lf_modes: dict | None = None, capture_loopback: bool = False,
              strips=None, in_channels: int = 2, cap_sections: dict | None = None) -> None:
        # NOTE: the engine captures the loopback DIRECTLY. A shared-capture (dsnoop) experiment
        # -- so a remote live-spectrum tap could read the same program -- was reverted: two
        # readers on one dsnoop ring jittered its delivery rate (CamillaDSP logged 40-48 kHz
        # "sample rate change" excursions and buffer underruns), which glitched and occasionally
        # killed playback. Reliable audio beats the remote graphs; the tap path is left inert.
        # The CoreAudio backend needs a sample format the playback device physically
        # exposes; cheap USB DACs have no F32 stream (CamillaDSP then fails with
        # "Failed to find matching physical playback format"). Try the last known-
        # good format first, then fall back through progressively-simpler formats.
        # Asked of the engine binary: the names changed between 3.x and 4.x and are
        # mutually exclusive, so a hardcoded list silently bricks one of them.
        FORMATS = plat.camilla_formats(self.binary)
        with self._lock:
            os.makedirs(_filters_dir(), exist_ok=True)
            pref = _preferred_format(output, FORMATS, self._pb_format.get(output))
            cfg = self._config(mode, fs, out_channels, corrections, capture, output,
                               channel_gains, channel_delays, loudness, bass, makeup_db,
                               lf_modes, playback_format=pref,
                               capture_loopback=capture_loopback,
                               strips=strips, in_channels=in_channels,
                               cap_sections=cap_sections)
            devices_key, content_key = self._keys(cfg)

            if (self.running() and self.ws.ws and devices_key == self._devices_key
                    and content_key == self._content_key):
                try:
                    swap_cfg = (self._to_stdin_cfg(cfg)
                                if (self._tee_proc is not None and self._tee_proc.poll() is None)
                                else cfg)
                    self.ws.set_config_json(swap_cfg)     # only the master gain changed
                    self.mode = mode
                    self.error = ""
                    self._reap_others(keep_pid=self.proc.pid)
                    return
                except ConfigRefused as e:
                    # The choke point said no. Restarting would spawn the very config it refused.
                    self.error = str(e)
                    return
                except Exception:
                    pass   # a transport failure: the engine may be dead, so respawn

            self.stop()
            self._reap_others()   # deterministically kill any prior/duplicate instance
            # A device's usable physical format is stateful in CoreAudio (F32 may
            # work one moment and only S16 the next), so just try each format until
            # one opens rather than trying to predict from the error text.
            last_err = ""
            for fmt in [pref] + [f for f in FORMATS if f != pref]:
                cfg_i = cfg if fmt == pref else self._config(
                    mode, fs, out_channels, corrections, capture, output,
                    channel_gains, channel_delays, loudness, bass, makeup_db,
                    lf_modes, playback_format=fmt,
                    capture_loopback=capture_loopback,
                    strips=strips, in_channels=in_channels)
                self.error = ""
                if self._spawn(cfg_i, mode):
                    self._pb_format[output] = fmt        # remember what worked
                    self._devices_key, self._content_key = self._keys(cfg_i)
                    return
                last_err = self.error
                # Classify from the WHOLE log, not self.error alone (see
                # _format_worth_retrying): a device that will not open fails identically for
                # every format, and trying anyway cost ~8 s of apparent hang before the UI
                # dropped back to stopped.
                worth_more = _format_worth_retrying(last_err + " " + self.read_log())
                self.stop()
                self._reap_others()
                if not worth_more:
                    break
            self.error = last_err or self.error

    def start_config(self, build, output: str, mode: str = "sub") -> None:
        """Start (or restart) this engine from a config assembled OUTSIDE the correction pipeline
        -- a secondary card's engine (build_device_config). `build(fmt)` returns the config for a format
        so the same format-fallback that start() does still applies. Hot-swaps when only the config
        content changed, else a clean restart; group-aware reaping keeps sibling engines alive."""
        FORMATS = plat.camilla_formats(self.binary)
        with self._lock:
            os.makedirs(_filters_dir(), exist_ok=True)
            pref = _preferred_format(output, FORMATS, self._pb_format.get(output))
            cfg = build(pref)
            devices_key, content_key = self._keys(cfg)
            if (self.running() and self.ws.ws and devices_key == self._devices_key
                    and content_key == self._content_key):
                try:
                    self.ws.set_config_json(cfg)
                    self.mode, self.error = mode, ""
                    self._reap_others(keep_pid=self.proc.pid)
                    return
                except ConfigRefused as e:
                    self.error = str(e)
                    return
                except Exception:
                    pass   # a transport failure: the engine may be dead, so respawn
            self.stop()
            self._reap_others()
            last_err = ""
            for fmt in [pref] + [f for f in FORMATS if f != pref]:
                cfg_i = cfg if fmt == pref else build(fmt)
                self.error = ""
                if self._spawn(cfg_i, mode):
                    self._pb_format[output] = fmt
                    self._devices_key, self._content_key = self._keys(cfg_i)
                    return
                last_err = self.error
                worth_more = _format_worth_retrying(last_err + " " + self.read_log())
                self.stop()
                self._reap_others()
                if not worth_more:
                    break
            self.error = last_err or self.error

    def current_config(self) -> dict:
        """The config this engine is running, parsed. {} when it has none.

        From the file it was spawned with, which is the same thing the process is reading. Callers
        that need to know what the engine is ACTUALLY doing -- which FIRs it convolves, on which
        channels -- have to ask this rather than reconstruct it, because a reconstruction is a
        second derivation and second derivations drift.
        """
        try:
            import yaml
            with open(os.path.join(_filters_dir(), self._cfg_name), encoding="utf-8") as fh:
                return yaml.safe_load(fh) or {}
        except Exception:
            return {}

    def read_log(self) -> str:
        """The engine's stderr for this run, ANSI codes stripped."""
        import re
        try:
            with open(getattr(self, "_logpath", "") or "", "rb") as fh:
                return re.sub(r"\x1b\[[0-9;]*m", "", fh.read().decode(errors="ignore"))
        except OSError:
            return ""

    def poll_error(self) -> None:
        if self.proc and self.proc.poll() is not None:
            self.error = (_best_error(self.read_log())
                          or f"camilladsp exited ({self.proc.returncode})")
            self.proc, self.mode = None, ""

    def stop(self) -> None:
        with self._lock:
            self.ws.close()
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    self.proc.kill()
            self.proc, self.mode, self._devices_key = None, "", None
            self._stop_tee()
            if getattr(self, "_log", None):
                try:
                    self._log.close()
                except Exception:
                    pass
                self._log = None
            # Sweep up any orphan (incl. one from a prior session via the pidfile)
            # so audio truly stops and nothing is left to double up on next start.
            self._reap_others()
            self._clear_pidfile()

    def running(self) -> str:
        return self.mode if self.proc and self.proc.poll() is None else ""

    # -- live telemetry -------------------------------------------------------

    def levels(self) -> dict | None:
        """{'capture_rms': [dB...], 'playback_peak': [dB...], 'clipped': int} or None."""
        if not self.running() or not self.ws.ws:
            return None
        try:
            return {"capture_rms": self.ws.capture_rms(),
                    "playback_peak": self.ws.playback_peak(),
                    "clipped": self.ws.clipped()}
        except Exception:
            return None

    def signal_levels(self) -> dict | None:
        """`GetSignalLevels`' value -- {'playback_rms': [...], 'playback_peak': [...], ...} -- or
        None when the engine is not up. Per HARDWARE channel of this engine's card."""
        if not self.running() or not self.ws.ws:
            return None
        try:
            return self.ws.signal_levels()
        except Exception:
            return None

    def set_volume(self, db: float) -> None:
        # Remembered as well as sent, so the next spawn can assert it BEFORE audio flows -- see
        # _spawn. Stored even if the send fails: the value is what the user asked for, and the
        # engine that could not take it is exactly the one that will be replaced.
        self.master_db = float(db)
        if self.ws.ws:
            try:
                self.ws.set_volume(db)
            except Exception:
                pass
