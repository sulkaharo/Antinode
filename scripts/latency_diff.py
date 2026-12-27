#!/usr/bin/env python3
"""Measure the output-latency difference between the two USB cards, electrically.

Run ON the Pi:   python3 scripts/latency_diff.py

Wiring (two patch cables into card A's stereo line/mic input):
    card A line-out L  ->  card A input LEFT      (its own loopback)
    card B line-out L  ->  card A input RIGHT

Both outputs are played as ONE stream through the merged `antinode4p` device (the same
device CamillaDSP uses), with an identical tone burst on card A's left and card B's left at
the same sample instant. Both arrivals are recorded by ONE capture stream — card A's stereo
input — so the two channels share a clock and every unknown stream-start offset cancels.
The inter-channel arrival difference IS the inter-card output offset, cable lengths aside.

The capture runs at 8 kHz because that is all card A's ADC does. That is enough: burst
onsets are located by matched filter with parabolic interpolation, giving ~±30 µs — and the
number this feeds (the sub strip's delay) only needs ±0.5 ms.

Two burst events 20 s apart also measure CLOCK DRIFT between the cards. That number decides
whether the two-card arrangement is livable at all: the ALSA `multi` device does no rate
compensation, so the offset you correct at startup walks away at the drift rate, and one
card eventually xruns. Tens of ppm = milliseconds per minute = audible sub misalignment
within a listening session.
"""
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

PLAY_DEV = "antinode4p"          # the merged 4-channel device (plug wrapper)
CAP_DEV = "plughw:Audio"         # card A's stereo input, 8 kHz is its ceiling
PLAY_FS = 48000
CAP_FS = 8000
BURSTS_AT = (1.0, 21.0)          # seconds; two events => static offset AND drift
TOTAL_S = 23.0
TONE_HZ = 900.0                  # inside the 8 kHz capture's band, away from hum harmonics
BURST_S = 0.05


def make_play_wav(path: str) -> None:
    n = int(TOTAL_S * PLAY_FS)
    out = np.zeros((n, 4), dtype=np.float64)
    t = np.arange(int(BURST_S * PLAY_FS)) / PLAY_FS
    burst = np.sin(2 * np.pi * TONE_HZ * t) * np.hanning(len(t)) * 0.7
    for at in BURSTS_AT:
        i = int(at * PLAY_FS)
        out[i:i + len(burst), 0] += burst        # card A left
        out[i:i + len(burst), 2] += burst        # card B left (same sample instant)
    pcm = (np.clip(out, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(4)
        w.setsampwidth(2)
        w.setframerate(PLAY_FS)
        w.writeframes(pcm.tobytes())


def burst_template() -> np.ndarray:
    t = np.arange(int(BURST_S * CAP_FS)) / CAP_FS
    return np.sin(2 * np.pi * TONE_HZ * t) * np.hanning(len(t))


def find_bursts(x: np.ndarray, tmpl: np.ndarray, n_expected: int) -> list[float]:
    """Sub-sample burst onset times (seconds) via matched-filter envelope peaks."""
    c = np.abs(np.correlate(x.astype(np.float64), tmpl, mode="valid"))
    floor = np.median(c) + 1e-9
    peaks = []
    guard = int(0.5 * CAP_FS)
    cc = c.copy()
    for _ in range(n_expected):
        i = int(np.argmax(cc))
        if cc[i] < 12 * floor:                   # nothing burst-like left
            break
        # Parabolic interpolation around the peak for sub-sample timing.
        if 0 < i < len(cc) - 1:
            denom = cc[i - 1] - 2 * cc[i] + cc[i + 1]
            d = 0.5 * (cc[i - 1] - cc[i + 1]) / denom if abs(denom) > 1e-12 else 0.0
            d = float(np.clip(d, -1, 1))
        else:
            d = 0.0
        peaks.append((i + d) / CAP_FS)
        cc[max(0, i - guard):i + guard] = 0.0
    return sorted(peaks)


def main() -> int:
    td = tempfile.mkdtemp(prefix="latdiff-")
    play_wav = os.path.join(td, "play.wav")
    cap_wav = os.path.join(td, "cap.wav")
    make_play_wav(play_wav)

    print(f"playing bursts through {PLAY_DEV} (both cards), recording {CAP_DEV} @ {CAP_FS} Hz")
    rec = subprocess.Popen(["arecord", "-D", CAP_DEV, "-f", "S16_LE", "-r", str(CAP_FS),
                            "-c", "2", "-d", str(int(TOTAL_S + 2)), cap_wav],
                           stderr=subprocess.DEVNULL)
    time.sleep(0.5)                              # capture is rolling before the first burst
    subprocess.run(["aplay", "-q", "-D", PLAY_DEV, play_wav], check=True)
    rec.wait(timeout=30)

    with wave.open(cap_wav, "rb") as w:
        raw = w.readframes(w.getnframes())
        x = np.frombuffer(raw, dtype="<i2").reshape(-1, 2).astype(np.float64) / 32768.0

    tmpl = burst_template()
    names = {0: "card A (self-loop, capture L)", 1: "card B (capture R)"}
    onsets = {}
    for ch in (0, 1):
        got = find_bursts(x[:, ch], tmpl, len(BURSTS_AT))
        onsets[ch] = got
        print(f"  {names[ch]}: {len(got)} burst(s) at "
              + ", ".join(f"{t:.4f}s" for t in got))
    if len(onsets[0]) < len(BURSTS_AT) or len(onsets[1]) < len(BURSTS_AT):
        print("\nNOT ENOUGH BURSTS DETECTED. Check the wiring:")
        print("  card A line-out L -> card A input LEFT")
        print("  card B line-out L -> card A input RIGHT")
        print("(and that the input is not muted in alsamixer)")
        return 1

    d1 = (onsets[1][0] - onsets[0][0]) * 1000.0
    d2 = (onsets[1][1] - onsets[0][1]) * 1000.0
    span = BURSTS_AT[1] - BURSTS_AT[0]
    drift_ppm = (d2 - d1) / 1000.0 / span * 1e6
    print(f"\ncard B output lags card A by {d1:+.3f} ms at t={BURSTS_AT[0]:.0f}s, "
          f"{d2:+.3f} ms at t={BURSTS_AT[1]:.0f}s")
    print(f"clock drift between the cards: {drift_ppm:+.1f} ppm "
          f"({abs(d2 - d1) / span * 60:.2f} ms per minute)")
    print(f"\nto align the sub NOW: set the sub strip's delay so the EARLIER card waits "
          f"{abs(d1):.2f} ms")
    if abs(drift_ppm) > 5:
        print("but note the drift: at this rate the alignment is off by a sub-relevant "
              "amount within the hour, which is the two-clock problem — see docs/backlog.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
