"""Real-time analysis helpers for live visualization.

- SpectrumMonitor: a parallel capture stream on the program device (e.g. the same
  BlackHole CamillaDSP reads — CoreAudio allows concurrent capture) with a rolling
  Hann FFT, giving the *uncorrected* program spectrum.
- corrected_bands: the *corrected* spectrum is the uncorrected one times the known
  FIR magnitude — the pipeline is LTI, so this is exact with no second audio tap.
"""

from __future__ import annotations

import re
import sys
import threading

import numpy as np

from . import devices as _dev
from . import display_constants as _dc

from .analyze import smooth_variable_octave, _EPS


def _norm(f, db):
    m = (f >= _dc.NORM_BAND_LO_HZ) & (f <= _dc.NORM_BAND_HI_HZ)
    ref = np.median(db[m]) if np.any(m) else 0.0
    return db - ref


def _portaudio_input(device):
    """Map a CamillaDSP-style ALSA capture string to a sounddevice INPUT device index.

    The live tap runs through sounddevice (PortAudio), which matches its OWN enumerated names
    ("Loopback: PCM (hw:2,1)") and CANNOT resolve an ALSA string like "plughw:Loopback,1,0" or
    "hw:2,1" -- it raises "No input device matching". The appliance's --capture is exactly such
    a string (it is what CamillaDSP's ALSA backend opens), so the tap opened it as-is, failed,
    and every live graph stayed dark on the Pi -- even though PortAudio reads that very loopback
    (snd-aloop's capture side takes multiple readers, so it coexists with the running engine).

    A plain PortAudio name (macOS "BlackHole 2ch") has no hw token and passes straight through.
    An int index passes through. Only hw/plughw ALSA strings are translated; if no enumerated
    input matches, the original is returned so the caller's own error still surfaces.
    """
    if not isinstance(device, str):
        return device
    a = _dev.address(device)
    if a is None:
        return device                       # already a PortAudio name (e.g. "BlackHole 2ch")
    card, dev = a.card, str(a.device)
    try:
        import sounddevice as sd
        cands = [(i, d["name"]) for i, d in enumerate(sd.query_devices())
                 if d["max_input_channels"] > 0]
    except Exception:
        return device
    for i, name in cands:
        hw = _dev.address(name)             # the "(hw:CARD,DEV)" PortAudio suffix
        if hw and str(hw.device) == dev and (card == hw.card or card.lower() in name.lower()):
            return i
    return device


#: What the raw tap can unpack: the chain's formats and their byte widths, from the one table that
#: defines them. It used to be a local tuple here, a preference list in tee.py, a spelling map in
#: sources.py and a vocabulary list in plat.py -- four lists that had to agree and did not.
_TAP_FORMATS = tuple((f, w) for f, (_c, w) in _dev.FORMATS.items())


def _device_format(device) -> str | None:
    """The ALSA sample format an exact hw: (sub)device is running at, or None.

    The tap used to ask for S32_LE and nothing else, which was true for exactly as long as the program
    arrived over AirPlay. The tee's source follows the routing now, so a DAC's optical input at
    S24_3LE means arecord is refused outright and every graph goes dark -- the same symptom this whole
    change set out to fix, one layer further down. Ask the device.
    """
    return _dev.running(device).format


def _device_channels(device) -> int | None:
    """The channel count an exact hw: (sub)device is running at, or None.

    The exact sibling of `_device_format`, and missing for the same reason: the tap asked the
    device what FORMAT it was running at and then guessed its WIDTH, which was true for as long as
    the bus was stereo. It stopped being true the moment the programme source became a
    multichannel input -- the fan-outs pinned to 8 channels, the tap tried 2 then 1, arecord
    refused both, and every graph went dark while the VU meters (which come from CamillaDSP's own
    level reporting, not from the tap) carried on looking healthy.

    A cable's parameters are fixed while either end is open, so this is a fact to read, not a
    preference to express -- the same rule the tee lives by.
    """
    return _dev.running(device).channels


def tap_channel_order(own: int | None, want: int) -> list:
    """Channel counts for the raw tap to try, the device's OWN first. Extracted to be testable.

    `want` stays in the list as a fallback for a device that could not be asked, but it must never
    come first: a guess that happens to open on a cable pinned to something else reads a frame
    layout that is not the one being written, which is worse than not opening at all.
    """
    order, seen = [], set()
    for c in (own, want, 2, 1):
        if c and int(c) > 0 and int(c) not in seen:
            seen.add(int(c))
            order.append(int(c))
    return order


def tap_format_order(own: str | None) -> list:
    """[(format, bytes)] for the raw tap to try, the device's OWN first. Extracted to be testable:
    which format the tap asks for first is the whole difference between live graphs and dark ones."""
    widths = dict(_TAP_FORMATS)
    head = [(own, widths[own])] if own in widths else []
    return head + [f for f in _TAP_FORMATS if f[0] != own]


def _to_float(raw: bytes, width: int):
    """Interleaved little-endian PCM of `width` bytes per sample -> float32 in -1..1.

    S24_3LE is three bytes with no padding, so there is no numpy dtype for it: the top byte is read
    as signed and shifted, which sign-extends for free.
    """
    if width == 4:
        return np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    if width == 2:
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
    v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2].astype(np.int8).astype(np.int32) << 16)
    return (v.astype(np.float32) / 8388608.0)


class SpectrumMonitor:
    """Live tap on the capture device: a spectrum, and the stereo pair for a goniometer.

    Captures TWO channels where the device offers them, keeping both rather than collapsing
    to mono at the callback. The spectrum only ever wanted the mix, but a goniometer needs
    L and R separately, and re-opening the device to get them is not an option while
    CamillaDSP is reading the same endpoint.
    """

    def __init__(self, device, fs: int, seconds: float = 0.19, channels: int = 2) -> None:
        self.device = device
        self.fs = fs
        self.n = 1 << int(np.ceil(np.log2(seconds * fs)))
        self.req_ch = max(1, min(int(channels), 8))
        self.ch = 2
        self.ring = np.zeros((self.n, 2), dtype=np.float32)
        #: The mix of EVERY channel, which is what both spectra read. The ring above keeps only L/R
        #: for the goniometer; the spectra used to be folded from those same two, which on the
        #: appliance's 6-channel bus meant the programme could be playing and the graphs silent --
        #: measured with a film and a stereo album both arriving on bus channels 2 and 4.
        self.mix = np.zeros(self.n, dtype=np.float32)
        self.stream = None
        self._arec = None                        # arecord subprocess (raw-ALSA tap path)
        #: The spectrum, computed by the reader thread and served to whoever asks. `_want_grid` is
        #: the grid the last caller wanted -- the pump cannot know it otherwise.
        self._want_grid = None
        self._bands_cached = None
        self._bands_at = 0.0
        #: A little faster than the 15 Hz telemetry, so a frame never waits for one, and far
        #: slower than the ~47 blocks/s the pump delivers, so most blocks cost nothing extra.
        self._bands_period = 1.0 / 20.0
        #: Where the READER thread's time goes: the spectrum it now computes, and the decode of
        #: each arriving block. Accumulated microseconds and counts, read via /agent/stacks --
        #: moving work off the streaming thread only helps if it is then accounted for here.
        self.cost = {"bands_us": 0.0, "bands_n": 0, "decode_us": 0.0, "decode_n": 0,
                     "haze_us": 0.0, "haze_n": 0}
        #: Every channel, as it arrived, for the views that need the programme's channels one by
        #: one: the dialogue readout and HAZE. A circular buffer rather than np.roll -- it is six
        #: or eight columns wide and written ~47 times a second, and a roll allocates a copy of
        #: the whole thing each time. Sized for the haze transform, which is the longest reader.
        self._chan = None
        self._chan_head = 0
        #: HAZE is computed on the pump thread, like the spectrum, and only while somebody asked
        #: in the last two seconds -- the transforms cost nothing when no panel shows the view.
        self._want_haze = 0.0
        self._haze_at = 0.0
        self._haze_cached = None
        self.fmt, self.width = "S32_LE", 4       # whichever arecord accepted; see _start_arecord
        self._arec_stop = False
        self.lock = threading.Lock()

    def _push(self, x) -> None:
        """Roll `x` (n, C float32) in: its first two channels to the ring (L/R, for the goniometer),
        and the mix of ALL of them to `mix` (for the spectra). The one place the fold is decided."""
        if x.ndim == 1:
            x = x[:, None]
        c = x.shape[1]
        self._push_channels(x)
        # The mix as a matrix-vector product rather than `mean(axis=1)`: the generic reduction was
        # measured at 184 us on a strided view here, and a fold across all channels is exactly the
        # wide case it was slow on. On two channels this is the same (L+R)/2 as before.
        mx = x @ np.full(c, 1.0 / c, dtype=np.float32) if c > 1 else x[:, 0]
        if c == 1:
            x = np.repeat(x, 2, axis=1)          # mono source: both eyes see the same thing
        m = min(x.shape[0], self.n)
        if m <= 0:
            return
        with self.lock:
            self.ring = np.roll(self.ring, -m, axis=0)
            self.ring[-m:, :] = x[-m:, :2]
            self.mix = np.roll(self.mix, -m)
            self.mix[-m:] = mx[-m:]
        # The spectrum is computed HERE, on the thread that just filled the ring, rather than on
        # the HTTP thread that streams it -- see bands_on. Rate-limited so a fast reader does not
        # turn every block into an FFT: a little above the telemetry rate, so a frame always has
        # something fresh without computing more often than anyone looks.
        if self._want_grid is not None:
            import time as _t
            if _t.monotonic() - self._bands_at >= self._bands_period:
                self._compute_bands(self._want_grid)
        if self._want_haze:
            import time as _t
            now = _t.monotonic()
            if now - self._want_haze > 2.0:
                self._want_haze = 0.0            # nobody has asked lately: stop paying for it
                self._haze_cached = None
            elif now - self._haze_at >= 1.0 / 15.0:
                self._compute_haze()

    def _push_channels(self, x) -> None:
        """Write the newest samples of every channel into the circular per-channel buffer."""
        from .display_constants import HAZE_FFT
        n, c = x.shape
        with self.lock:
            if self._chan is None or self._chan.shape[1] != c:
                self._chan = np.zeros((HAZE_FFT, c), dtype=np.float32)
                self._chan_head = 0
            cap = self._chan.shape[0]
            x = x[-cap:]
            m = x.shape[0]
            h = self._chan_head
            first = min(m, cap - h)
            self._chan[h:h + first] = x[:first]
            if m > first:
                self._chan[:m - first] = x[first:]
            self._chan_head = (h + m) % cap

    def _recent_parts(self, n: int):
        """The last `n` samples of every channel as one or two contiguous (k, C) slices, oldest
        first, copied under the lock -- or None. Two slices where the circle wraps, and never a
        gather: `self._chan[np.arange(...) % cap]` was measured at 194 us per call on the Pi."""
        with self.lock:
            if self._chan is None:
                return None
            cap = self._chan.shape[0]
            n = min(int(n), cap)
            h = self._chan_head
            if n <= h:
                return [self._chan[h - n:h].copy()]
            return [self._chan[cap - (n - h):].copy(), self._chan[:h].copy()]

    def _recent_channels(self, n: int):
        """The last `n` samples of every channel, oldest first, as (n, C) -- or None."""
        parts = self._recent_parts(n)
        if parts is None:
            return None
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def channel_levels(self, n: int = 3200):
        """[RMS dBFS] per channel over the last `n` samples (default one 15 Hz frame at 48 kHz), or
        None before anything has arrived. -120 is the floor, so a silent channel still reads."""
        parts = self._recent_parts(n)
        if parts is None:
            return None
        ms = sum(np.einsum("ij,ij->j", p, p, dtype=np.float64) for p in parts)
        ms = ms / max(1, sum(p.shape[0] for p in parts))
        return [round(float(10.0 * np.log10(v + 1e-12)), 1) for v in ms]

    def haze_on(self):
        """(C, HAZE_BANDS) band powers in dBFS, computed by the pump thread, or None. Asking is what
        keeps it computed; stop asking for two seconds and it stops."""
        import time as _t
        first = not self._want_haze
        self._want_haze = _t.monotonic()
        if first and self._haze_cached is None:
            self._compute_haze()                 # first ask: do not hand back an empty view
        return self._haze_cached

    def _compute_haze(self) -> None:
        import time as _t
        self._haze_at = _t.monotonic()
        _a = self._haze_at
        self._haze_cached = self._haze_now()
        self.cost["haze_us"] += (_t.monotonic() - _a) * 1e6
        self.cost["haze_n"] += 1

    def _haze_now(self):
        """Band power per channel on the HAZE grid, dBFS (a full-scale sine reads -3), or None."""
        from .display_constants import HAZE_BANDS, HAZE_F0, HAZE_F1, HAZE_FFT
        x = self._recent_channels(HAZE_FFT)
        if x is None or x.shape[0] < HAZE_FFT or not np.any(x):
            return None
        key = (x.shape[0], float(self.fs))
        cached = getattr(self, "_haze_cache", None)
        if cached is None or cached[0] != key:
            win = np.hanning(x.shape[0]).astype(np.float32)
            f = np.fft.rfftfreq(x.shape[0], 1.0 / self.fs)
            edges = HAZE_F0 * (HAZE_F1 / HAZE_F0) ** (np.arange(HAZE_BANDS + 1) / HAZE_BANDS)
            # A (bins, bands) summing matrix. A band too narrow to hold a bin -- the bottom one
            # at 11.7 Hz resolution -- takes the bin nearest its centre instead of reading -inf.
            m = np.zeros((f.size, HAZE_BANDS), dtype=np.float64)
            for b in range(HAZE_BANDS):
                sel = (f >= edges[b]) & (f < edges[b + 1])
                if sel.any():
                    m[sel, b] = 1.0
                else:
                    m[int(np.argmin(np.abs(f - np.sqrt(edges[b] * edges[b + 1])))), b] = 1.0
            # Parseval with the window's energy, so the number is the band's share of the signal
            # power: a sine of amplitude A reads 10*log10(A^2/2).
            scale = 2.0 / (x.shape[0] * float(np.sum(win.astype(np.float64) ** 2)))
            cached = (key, win, m, scale)
            self._haze_cache = cached
        _k, win, m, scale = cached
        X = np.fft.rfft(x * win[:, None], axis=0)
        p = (X.real ** 2 + X.imag ** 2) * scale
        bands = p.T @ m                           # (C, bands)
        return (10.0 * np.log10(bands + 1e-12)).astype(np.float32)

    def start(self) -> bool:
        # PortAudio cannot address an ALSA SUBDEVICE (hw:Loopback,1,2) -- its device model stops
        # at card,device -- so on the Pi, where the tee hands each consumer its own loopback
        # subdevice, a PortAudio open lands on the wrong (or a silent) sub. arecord addresses the
        # exact subdevice the way it was built to, so the raw-ALSA path is used for hw:/plughw:
        # strings on Linux; the desktop's named PortAudio devices (BlackHole) keep PortAudio.
        if sys.platform.startswith("linux") and re.match(r"(plug)?hw:", str(self.device or "")):
            return self._start_arecord(str(self.device))
        return self._start_portaudio()

    def _start_portaudio(self) -> bool:
        import sounddevice as sd
        dev = _portaudio_input(self.device)

        def cb(indata, frames, t, status):
            x = np.atleast_2d(indata)
            if x.shape[0] < x.shape[1]:          # (ch, n) -> (n, ch)
                x = x.T
            self._push(x)

        for ch in (2, 1):                        # prefer stereo, accept mono
            try:
                self.stream = sd.InputStream(device=dev, channels=ch,
                                             samplerate=self.fs, blocksize=1024,
                                             dtype="float32", callback=cb)
                self.stream.start()
                self.ch = ch
                return True
            except Exception:
                self.stream = None
        return False

    def _start_arecord(self, dev: str) -> bool:
        """Fill the ring from `arecord -t raw` on an exact ALSA (sub)device. Self-heals: if
        arecord dies (the tee restarts, the device vanishes), the reader relaunches it."""
        import subprocess
        self._arec_stop = False
        # The device's OWN format first -- a raw hw: capture accepts nothing else, and which format
        # that is now depends on the routing's source rather than always being AirPlay's S32_LE.
        # Then the rest, widest first. Channel count likewise: the source's, then stereo, then mono.
        fmts = tap_format_order(_device_format(dev))
        # The device's OWN width first, for the same reason as its own format just above.
        for ch in tap_channel_order(_device_channels(dev), self.req_ch):
            p, fmt, width = None, "", 0
            for fmt, width in fmts:
                cmd = ["arecord", "-D", dev, "-t", "raw", "-f", fmt,
                       "-c", str(ch), "-r", str(int(self.fs)), "-q", "-"]
                try:
                    p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=0)
                except FileNotFoundError:
                    return False                 # no arecord -> caller reports no tap
                try:
                    p.wait(timeout=0.3)          # exited already -> these params were rejected
                    p = None
                    continue
                except subprocess.TimeoutExpired:
                    break                        # still running -> it accepted the params
            if p is None:
                continue
            self._arec = p
            self.ch = ch
            self.fmt, self.width = fmt, width
            self._reader = threading.Thread(target=self._arecord_pump,
                                            args=(dev, ch), daemon=True)
            self._reader.start()
            return True
        return False

    def _arecord_pump(self, dev: str, ch: int) -> None:
        import subprocess
        import time
        frame_bytes = ch * self.width
        want = frame_bytes * 1024
        p = self._arec
        while not self._arec_stop:
            try:
                chunk = p.stdout.read(want) if p and p.stdout else b""
            except Exception:
                chunk = b""
            if not chunk:                        # arecord exited -- relaunch unless we are stopping
                if self._arec_stop:
                    break
                try:
                    p.kill()
                except Exception:
                    pass
                time.sleep(0.3)
                # RE-ASK the device rather than relaunching with what worked last time. arecord dying
                # is the symptom of the source having CHANGED as often as of it going away: the tee
                # renegotiates when an S/PDIF input relocks to 44.1 kHz or AirPlay reconnects, and
                # the fan-out is then a different rate and format. Reusing the old pair would fail
                # every 0.3 s forever, with dark graphs and nothing in the log to say why.
                own = _device_format(dev)
                if own and (own != self.fmt or _dev.width(own) != self.width):
                    self.fmt, self.width = own, _dev.width(own)
                    frame_bytes = ch * self.width
                    want = frame_bytes * 1024
                live = _dev.running(dev)
                if live.rate and int(live.rate) != int(self.fs):
                    self.fs = int(live.rate)     # the FFT's bin spacing follows the source too
                if live.channels and int(live.channels) != ch:
                    ch = int(live.channels)
                    frame_bytes = ch * self.width
                    want = frame_bytes * 1024
                cmd = ["arecord", "-D", dev, "-t", "raw", "-f", self.fmt,
                       "-c", str(ch), "-r", str(int(self.fs)), "-q", "-"]
                try:
                    p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=0)
                    self._arec = p
                except Exception:
                    time.sleep(0.5)
                continue
            nfr = len(chunk) // frame_bytes
            if nfr:
                # Drop the channels the graphs do not use BEFORE converting to float. `_push`
                # keeps L/R, so on a wide bus this was decoding eight channels to keep two -- four
                # times the work, every block, whether or not anything is playing. On the 8-channel
                # appliance bus that is 1.5 MB/s through a Python float conversion, and it showed
                # up as the service sitting at ~10% of a core while idle.
                #
                # Sliced on the raw bytes as (frames, channels, width) so it costs one strided
                # copy of a quarter of the data instead of a full decode. Byte-level, so it is
                # independent of the sample format -- S24_3LE is three bytes and has no numpy
                # dtype, which is exactly the case a smarter dtype trick would break on.
                import time as _t
                _a = _t.monotonic()
                # EVERY channel is decoded now. This used to slice to the first two at the byte
                # level to save the decode, on the reasoning that the graphs only used L/R -- which
                # made every graph blind to a programme on any other channel. The spectrum needs the
                # mix of all of them; the cost is measured in `decode_us` and reported by
                # /agent/stacks, so it can be judged rather than assumed.
                self._push(_to_float(chunk[:nfr * frame_bytes],
                                     self.width).reshape(nfr, ch))
                self.cost["decode_us"] += (_t.monotonic() - _a) * 1e6
                self.cost["decode_n"] += 1
                continue

    def pump(self) -> None:
        """No-op: a local tap reads the live ring, so there is nothing to release. Exists so the
        GUI can call pump() uniformly on whatever tap it holds (see runtime.RemoteTap.pump)."""

    def stereo(self, n: int = 2048):
        """(left, right): the most recent `n` CONSECUTIVE samples, or None.

        Consecutive, not decimated. Striding the whole ring (every 8th sample) is what a
        first version did, and it destroys the very thing a goniometer draws: successive
        points in a Lissajous figure have to be successive in TIME, or the trace stops being
        a trajectory and becomes a scatter of unrelated pairs -- which renders as a noise
        cloud however clean the signal is. A vectorscope shows a short recent window at full
        rate, so that is what this returns.
        """
        with self.lock:
            x = self.ring[-int(max(n, 16)):].copy()
        if not np.any(x):
            return None
        return x[:, 0], x[:, 1]

    def stop(self) -> None:
        self._arec_stop = True
        if self._arec:
            try:
                self._arec.kill()
            except Exception:
                pass
        self._arec = None
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
        self.stream = None

    #: Ring RMS below this (dBFS) counts as silence. `np.any(x)` was the only guard, and it
    #: only rejects a ring of exact zeros -- a converter's own noise floor, a DC trickle or a
    #: paused player is nonzero, so a spectrum of nothing was returned and plotted. Worse, it
    #: was then normalised to its own midrange, which turns a noise floor into a full-scale
    #: garbage curve and ratchets the caller's expand-only y-range down to -100 dB, where it
    #: stays for the rest of the session.
    SILENCE_DBFS = -70.0

    def bands(self):
        """Return (freqs, smoothed magnitude dB) of the current program, or None.

        None means "nothing to show" -- no signal, or only a noise floor. Callers must treat
        that as no data rather than as a flat spectrum.
        """
        with self.lock:
            x = self.mix.copy()                  # every channel, mixed once in _push
        if not np.any(x):
            return None
        rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
        if 20.0 * np.log10(rms + 1e-20) < self.SILENCE_DBFS:
            return None
        X = np.abs(np.fft.rfft(x * np.hanning(len(x))))
        f = np.fft.rfftfreq(len(x), 1.0 / self.fs)
        db = 20.0 * np.log10(X + _EPS)
        db = smooth_variable_octave(f, db, frac_lo=6, frac_hi=6, domain="power")
        return f.astype(np.float32), _norm(f, db).astype(np.float32)

    def bands_on(self, grid):
        """The most recent spectrum on `grid`, computed by the READER thread. None until there is
        one, or when the input is silent.

        Serving a cache rather than computing here is the point. This is called from the HTTP
        thread that streams telemetry, and the ring is filled by `_arecord_pump`; measured on the
        appliance, the computation took 543 us with the thread to itself and 1198 us in service --
        so two thirds of it was not arithmetic but contention with the pump for the ring lock and
        the GIL. Computing it in the pump, which already holds the data and the lock, removes both
        the contention and the copy: the reader was going to be woken by the arriving samples
        anyway, so the work rides along on a wakeup that has already happened.

        The grid is remembered rather than passed in, because the pump has no idea what a caller
        wants. The first call computes synchronously so the first frame is not blank.
        """
        self._want_grid = grid
        got = self._bands_cached
        if got is None and self._bands_at == 0.0:
            self._compute_bands(grid)            # first ask: do not hand back an empty graph
            got = self._bands_cached
        return got

    def _compute_bands(self, grid):
        """Compute the spectrum on `grid` and cache it. Called from the pump thread."""
        import time as _t
        self._bands_at = _t.monotonic()
        _a = _t.monotonic()
        self._bands_cached = self._bands_now(grid)
        self.cost["bands_us"] += (_t.monotonic() - _a) * 1e6
        self.cost["bands_n"] += 1

    def _bands_now(self, grid):
        """A CHEAP spectrum sampled straight onto `grid` (a coarse log grid), or None.

        bands() smooths the full 8193-point spectrum with a per-point variable-octave kernel
        that costs ~35 ms on a Pi -- run at 30 Hz for the network telemetry it pegged a core and
        cooked the board, and the result was then thrown away by downsampling to exactly this
        grid. Bin the FFT power into the grid's log bands instead: the binning IS the smoothing
        at the grid's own resolution, ~7x cheaper, and what crosses the wire is identical in
        shape. Used by the remote telemetry; the local panels keep the finer bands().
        """
        # Trim to the transform length FIRST, then fold to mono. Both were done the other way
        # round, so an eighth of the samples were averaged and then thrown away -- and the fold
        # itself was `mean(axis=1)`, whose generic reduction machinery cost 184 us on a strided
        # (n, 2) float32 view against ~30 for an add. Measured on the appliance: 543 us for this
        # function with the thread to itself, of which the fold was a third.
        with self.lock:
            n = self.mix.shape[0]
            n2 = 1 << (int(n).bit_length() - 1)
            x = self.mix[-n2:].copy() if n2 >= 256 else self.mix.copy()
        if not np.any(x):
            return None
        rms = float(np.sqrt(x.dot(x) / x.size))
        if 20.0 * np.log10(rms + 1e-20) < self.SILENCE_DBFS:
            return None
        # A POWER-OF-TWO transform, and everything constant computed once.
        #
        # Measured at 30 Hz on the appliance: 2438 us per frame, against 96 for the goniometer and
        # 55 for the encoding -- 94% of the telemetry's cost, and ~7.8% of a core purely for having
        # the graphs open. An 8192-point FFT is ~100 us on this hardware, so the transform was
        # never the expense. Two things were:
        #
        #  * the ring is 0.19 s = 9120 samples, whose factors include 19, so numpy fell onto a slow
        #    mixed-radix path. Trimming to the largest power of two is a shorter window AND a much
        #    faster one;
        #  * the window, the bin frequencies and the FFT-bin-to-log-grid map were rebuilt every
        #    frame although all three depend only on (length, rate, grid) -- and the map is a
        #    searchsorted plus a clip over ~4600 points, thirty times a second, for an answer that
        #    never changes.
        grid = np.asarray(grid, dtype=np.float64)
        key = (x.size, float(self.fs), grid.size, float(grid[0]), float(grid[-1]))
        cached = getattr(self, "_bands_cache", None)
        if cached is None or cached[0] != key:
            win = np.hanning(x.size)
            f = np.fft.rfftfreq(x.size, 1.0 / self.fs)
            # Bin FFT power into bands centred on the grid points (geometric-mean edges), average
            # the power in each, and fill any empty low-frequency bin from its neighbour so a
            # sparse bass end does not read as -inf.
            edges = np.empty(grid.size + 1)
            edges[1:-1] = np.sqrt(grid[:-1] * grid[1:])
            edges[0], edges[-1] = grid[0] * grid[0] / edges[1], grid[-1] * grid[-1] / edges[-2]
            idx = np.clip(np.searchsorted(edges, f) - 1, 0, grid.size - 1)
            cached = (key, win, f, idx)
            self._bands_cache = cached
        _k, win, f, idx = cached
        X = np.abs(np.fft.rfft(x * win))
        power = (X * X).astype(np.float64)
        psum = np.bincount(idx, weights=power, minlength=grid.size)
        cnt = np.bincount(idx, minlength=grid.size)
        with np.errstate(divide="ignore", invalid="ignore"):
            mean = np.where(cnt > 0, psum / np.maximum(cnt, 1), np.nan)
        # carry the nearest lower band into empties (interp over the log axis)
        good = ~np.isnan(mean)
        if not good.any():
            return None
        mean = np.interp(np.log(grid), np.log(grid[good]), mean[good])
        db = 10.0 * np.log10(mean + _EPS)
        return grid.astype(np.float32), _norm(grid, db).astype(np.float32)


_corr_cache: dict = {"corrs": None, "nf": 0, "db": None}


def corrected_bands(f: np.ndarray, uncorrected_db: np.ndarray, corrections: dict):
    """Uncorrected spectrum × mean FIR magnitude = corrected spectrum (exact,
    since the pipeline is linear).

    The gap between the two traces IS this filter magnitude, so how it is smoothed
    decides how much correction the panel appears to apply — and it has to be smoothed
    the same way the Correction Result graph does it, or the two graphs disagree about
    the same filter.

    They did. This used 1/6 octave in the POWER domain, which fills in narrow notches:
    power averaging inside a window is dominated by its loudest bins, so a modal cut
    reads shallower than it is. Measured against the result graph's kernel (1/12 octave
    in the bass, widening to 1/3 above 2 kHz, dB domain) on a real design: peak-to-peak
    correction in 80-160 Hz showed 3.13 dB instead of 4.89, in 160-320 Hz 1.76 instead
    of 2.69, and the deepest cut below 300 Hz read -4.02 dB instead of -5.27 (raw filter
    -5.93). So the live panel consistently understated the correction by up to ~1.8 dB
    in the modal region, which is exactly where it matters.

    The original rationale — that 1/6 octave was needed to stop HF filter ripple near
    the excess-phase transition jittering against the monitor grid — does not survive
    contact: the monitor grid is 2.9 Hz, finer than the design grid, and the result
    graph's kernel smooths 1/3 octave above 2 kHz, i.e. MORE than 1/6, not less.

    Static per playback, so it's cached across frames."""
    if not corrections:
        return uncorrected_db
    if _corr_cache["corrs"] is not corrections or _corr_cache["nf"] != len(f):
        mags = []
        for c in corrections.values():
            nfft = 1 << 16
            H = 20.0 * np.log10(np.abs(np.fft.rfft(c.fir, nfft)) + _EPS)
            ff = np.fft.rfftfreq(nfft, 1.0 / c.fs)
            mags.append(np.interp(f, ff, H))
        # Same kernel as the Correction Result graph's display smoothing, so the two
        # graphs cannot disagree about how much this filter corrects.
        corr_db = smooth_variable_octave(f, np.mean(mags, axis=0),
                                         frac_lo=12.0, frac_hi=3.0, f_hi=2000.0,
                                         domain="db")
        _corr_cache.update(corrs=corrections, nf=len(f), db=corr_db)
    total = uncorrected_db + _corr_cache["db"]
    return _norm(f, total).astype(np.float32)
