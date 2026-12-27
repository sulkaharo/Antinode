"""Antinode's audible signature: a short, original branding motif.

Played before the calibration sweep and before the device timing sync, so the system audibly
"comes alive" before the harsher sweep, and so the app has a recognisable sound of its own. It
is deliberately gentle and consonant -- a warm bell/marimba timbre -- because it plays at
measurement level through speakers a listener is sitting in front of.

Pure NumPy, no dependencies, generated on the fly rather than shipping an audio asset (which
would be another licence to track and another file to package). `tune()` returns float32
samples in [-amplitude, amplitude]; `stereo()` duplicates to two channels.
"""
from __future__ import annotations

import numpy as np

#: The motif, as (frequency Hz, onset seconds). A rising major-ninth arpeggio that lifts and
#: then settles back a step -- five notes, memorable, and consonant in any room. A(4) up to
#: A(5), then E and a warm resolve to D. Change these to change the tune; nothing else depends
#: on the exact notes.
_MOTIF = [
    (440.00, 0.00),   # A4
    (554.37, 0.26),   # C#5
    (659.25, 0.52),   # E5
    (880.00, 0.80),   # A5  -- the peak of the lift
    (659.25, 1.20),   # E5
    (587.33, 1.52),   # D5  -- settles
]
_DURATION = 2.9       # seconds, the whole phrase including the tail


def tune(fs: int = 48000, amplitude: float = 0.22) -> np.ndarray:
    """The branding motif as mono float32, ~3 s, peak-normalised to `amplitude`.

    Each note is a struck tone: a fast attack, an exponential decay, and a few harmonics whose
    upper partials decay faster -- the recipe for a bell/marimba pluck rather than an organ
    hold. Notes overlap and ring into each other, which is what makes a phrase out of points.
    """
    n = int(_DURATION * fs)
    out = np.zeros(n, dtype=np.float64)
    for f0, onset in _MOTIF:
        i0 = int(onset * fs)
        m = n - i0
        if m <= 0:
            continue
        te = np.arange(m) / fs
        # A struck-note amplitude envelope: near-instant attack, ~1 s ring.
        env = (1.0 - np.exp(-te / 0.004)) * np.exp(-3.4 * te)
        partials = np.zeros(m)
        for h, amp in ((1, 1.0), (2, 0.32), (3, 0.13), (4, 0.05)):
            # Upper partials fade faster, as a real struck body does.
            partials += amp * np.sin(2 * np.pi * f0 * h * te) * np.exp(-3.4 * h * 0.35 * te)
        out[i0:] += partials * env
    peak = float(np.max(np.abs(out))) or 1.0
    out = out / peak * float(amplitude)
    fade = int(0.06 * fs)                      # a clean fade so the tail never clicks
    if fade and fade < n:
        out[-fade:] *= np.linspace(1.0, 0.0, fade)
    return out.astype(np.float32)


def stereo(fs: int = 48000, amplitude: float = 0.22) -> np.ndarray:
    """The motif as (N, 2) float32 -- the same phrase in both channels."""
    mono = tune(fs, amplitude)
    return np.column_stack([mono, mono])
