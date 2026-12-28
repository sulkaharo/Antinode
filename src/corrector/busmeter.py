"""Per-input levels read from the bus itself, where the routing cannot erase them.

**The trap this exists to escape.** The programme-format tracker needs to know which inputs carry
signal, and the obvious source is the engine's own capture RMS -- it reports it anyway for the
meters, so reading it looks free. It is not free, it is circular:

    CamillaDSP computes capture RMS only for channels its pipeline CONSUMES.

So the moment the tracker narrows the mixer to 2.0, inputs 2..7 stop being consumed, their RMS
reads exact digital zero, and the tracker's own evidence that a surround ever returns is destroyed
by the narrowing it just did. It can never widen again. Measured on this appliance with a 5.1 film
playing: the raw bus carried C at -20.9 dBFS, LFE at -42.6, RL at -35.6 and RR at -37.7, while the
engine reported -1000 (exact zero) for every one of them. The correlation was exact in both
directions -- with the mixer using inputs {0,1,4} exactly those three reported a level, and with it
using {0,1} exactly those two did.

A level of -35 dBFS cannot read as zero unless nothing is measuring it. That is the whole proof.

**Why a spare fan-out.** `antinode-tee` already writes the captured bus to three destinations so
that several consumers can read the same frames from one reader -- that is the entire reason it
exists. Two of those had no consumer at all, so this costs no extra read of the sound card, no
extra clock, and nothing on the audio path: it is a second reader of frames already being written,
and it gives the fan-out a consumer that was previously being written into a void.

**Why not the graph tap.** The tap keeps L/R only, by design -- the graphs draw a stereo pair.

Deliberately not clever: block RMS, no FFT, no filtering. It answers one question ("is this channel
carrying anything") and the threshold it feeds is 35 dB away from the levels involved.
"""
from __future__ import annotations

from .swallowed import swallowed

import subprocess
import threading
import time

import numpy as np

#: dB below full scale, per channel, of a block this long. 100 ms is short enough that a surround
#: arriving is noticed within one block and long enough that the RMS is not measuring one cycle of
#: a bass note.
BLOCK_S = 0.1

#: How old a reading may be before `levels()` refuses it. Two blocks' grace, then callers fall back
#: to whatever they used before rather than steering off a stale picture of the programme.
STALE_AFTER_S = 2.0

#: Full scale for the sample width read. S32_LE is what the tee is configured to write.
_FULL_SCALE = 2.0 ** 31

#: Reported for a channel whose block is all zeros, matching what the engine reports for silence so
#: the two sources are interchangeable to every caller.
SILENT_DB = -1000.0


def _read_exact(stream, n: int) -> bytes:
    """Read exactly `n` bytes, or fewer only at genuine end of stream.

    `Popen(..., bufsize=0)` hands back a RAW FileIO, and its `read(n)` returns whatever one pipe
    read produced -- routinely less than a full block. Treating a short read as EOF killed and
    relaunched `arecord` on the first block every time, so the meter never produced a single
    reading and the format follower silently fell back to the engine levels this exists to escape.
    """
    if stream is None:
        return b""
    parts, got = [], 0
    while got < n:
        try:
            chunk = stream.read(n - got)
        except OSError as e:
            # Distinct from the `if not chunk: break` below, which is a real EOF (arecord exited)
            # and is expected. This one is the cable erroring, and it looks identical from outside:
            # the meter goes stale and the format follower stops seeing the wide channels.
            swallowed("bus meter read", e)
            break
        if not chunk:
            break                       # real EOF: arecord exited
        parts.append(chunk)
        got += len(chunk)
    return b"".join(parts)


class BusMeter:
    """Reads one fan-out and keeps the latest per-channel RMS. Start it and forget it.

    Self-healing in the same way as the graph tap: if `arecord` dies because the tee restarted or
    the device went away, the reader waits a moment and relaunches it. A meter that stops for good
    on the first hiccup would strand the format tracker on its last reading.
    """

    def __init__(self, device: str, channels: int, fs: int, fmt: str = "S32_LE",
                 block_s: float = BLOCK_S, log=lambda _m: None) -> None:
        self.device, self.channels, self.fs = str(device), int(channels), int(fs)
        self.fmt, self.block_s, self.log = str(fmt), float(block_s), log
        self._levels: list | None = None
        self._at = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._said = ""                 # last thing logged, so a flapping device is not a log flood

    def start(self) -> str:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return f"bus meter: reading {self.channels}ch from {self.device}"

    def stop(self) -> None:
        self._stop.set()

    def levels(self) -> list | None:
        """Latest per-channel dBFS, or None if there is no fresh reading.

        None rather than an empty list or zeros: a caller must be able to tell "the bus says every
        channel is silent" from "the bus is not answering", because those two want opposite
        behaviour from the format tracker.
        """
        with self._lock:
            if self._levels is None or (time.monotonic() - self._at) > STALE_AFTER_S:
                return None
            return list(self._levels)

    @property
    def alive(self) -> bool:
        return self.levels() is not None

    def _say(self, msg: str) -> None:
        if msg != self._said:           # only on a CHANGE of state; see CLAUDE.md on log volume
            self._said = msg
            self.log(msg)

    def _adopt_cable_params(self) -> None:
        """Match the loopback cable's pinned rate, channel count, and format before opening it."""
        try:
            from . import devices as _dev
            p = _dev.running(self.device)
            if not getattr(p, "channels", 0) and ",1," in self.device:
                p = _dev.running(self.device.replace(",1,", ",0,", 1))
            if getattr(p, "channels", 0):
                self.channels = int(p.channels)
            if getattr(p, "rate", 0):
                self.fs = int(p.rate)
            fmt = str(getattr(p, "format", "") or "")
            if fmt in ("S16_LE", "S32_LE"):
                self.fmt = fmt
        except Exception:
            pass

    def _spawn(self):
        self._adopt_cable_params()
        cmd = ["arecord", "-D", self.device, "-t", "raw", "-f", self.fmt,
               "-c", str(self.channels), "-r", str(self.fs), "-q", "-"]
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, bufsize=0)
        except FileNotFoundError:
            self._say("  bus meter: no arecord, so per-input levels come from the engine")
            return None
        try:
            p.wait(timeout=0.3)         # exited already -> the device refused these params
            self._say(f"  bus meter: {self.device} refused "
                      f"{self.channels}ch {self.fmt} @{self.fs}")
            return None
        except subprocess.TimeoutExpired:
            return p                    # still running -> it took them

    def _run(self) -> None:
        p = None
        nbytes = 0
        try:
            while not self._stop.is_set():
                if p is None:
                    p = self._spawn()
                    if p is None:
                        self._stop.wait(2.0)
                        continue
                    samp_bytes = 2 if self.fmt == "S16_LE" else 4
                    nbytes = int(self.block_s * self.fs) * self.channels * samp_bytes
                    self._say(f"  bus meter: reading {self.channels}ch {self.fmt} @{self.fs} from {self.device}")
                buf = _read_exact(p.stdout, nbytes)
                if len(buf) < nbytes:
                    try:
                        p.kill()
                    except Exception:
                        # Deliberately silent: we are here BECAUSE the read came up short, whose
                        # commonest cause is that arecord already exited. Killing a dead process
                        # failing is the expected path, not a fault, and the retry below is the
                        # response either way.
                        pass
                    p = None
                    with self._lock:
                        self._levels = None        # go stale rather than serve the last picture
                    self._say(f"  bus meter: {self.device} ended, retrying")
                    self._stop.wait(1.0)   # let ALSA release the sub before asking for it again
                    continue
                self._measure(buf)
        finally:
            if p is not None:
                try:
                    p.kill()
                except Exception:
                    pass

    def _measure(self, buf: bytes) -> None:
        if self.fmt == "S16_LE":
            x = np.frombuffer(buf, dtype="<i2").reshape(-1, self.channels)
            full_scale = float(1 << 15)
        else:
            x = np.frombuffer(buf, dtype="<i4").reshape(-1, self.channels)
            full_scale = _FULL_SCALE
        # float32 and mean-of-squares: 100 ms of 8 channels is 38k samples, so this is a few
        # hundred microseconds per block and runs on its own thread, never on an audio path.
        p = np.mean(np.square(x.astype(np.float32) / full_scale), axis=0)
        db = [float(10.0 * np.log10(v)) if v > 0 else SILENT_DB for v in p]
        with self._lock:
            self._levels, self._at = db, time.monotonic()
