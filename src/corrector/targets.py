"""Selectable in-room target curves.

The research consensus is a gentle downward tilt with frequency (~1 dB/oct;
Bruel & Kjaer 1974, Olive/Welti Harman 2013) - a flat measured in-room response
sounds too bright because a real room adds direct+reflected energy that a flat
target double-counts. The bass treatment and exact slope are where taste and
speaker directivity come in: dead rooms / high-directivity or dipole (open
baffle) speakers want *less* tilt and a smaller, more linear bass lift, because
their in-room response is closer to the (flat) direct sound.

Each curve is a tilt above a pivot plus optional low/high shelves, in dB
relative to the midrange.

Provenance, which matters for the licence (see docs/psychoacoustic-licensing.md):
every curve here is OUR OWN parametric function with our own coefficients, chosen to land
near the published consensus. Nothing is traced off a published figure and no table from a
standard or a paper is embedded — which is what keeps this file distributable. If you
improve a curve, fit the parameters; do not digitise someone's plot.

"Harman" and "B&K" name what a curve *approximates*. Both are other companies'
trademarks (HARMAN International; Brüel & Kjær / HBK) and neither curve is theirs — the
descriptions say so, because a bare menu entry could otherwise read as the genuine article.
The dictionary keys are deliberately NOT renamed: profiles store their target by name, so
renaming a key would make every saved profile silently fall back to whatever target happens
to be selected.
"""

from __future__ import annotations

import numpy as np


def _curve(freqs, tilt=-0.8, pivot=200.0, bass_db=0.0, bass_f=100.0, bass_pow=3.0,
           treble_db=0.0, treble_f=6000.0, treble_pow=2.0,
           pres_db=0.0, pres_f=3000.0, pres_oct=2.0):
    f = np.asarray(freqs, dtype=float)
    t = np.zeros_like(f)
    hi = f > pivot
    t[hi] = tilt * np.log2(f[hi] / pivot)
    if bass_db:
        t += bass_db / (1.0 + (f / bass_f) ** bass_pow)          # low shelf
    if treble_db:
        t += treble_db / (1.0 + (treble_f / np.maximum(f, 1e-6)) ** treble_pow)  # high shelf
    if pres_db:
        # broad log-Gaussian presence bell (+ lifts vocals forward, - scoops mids)
        sigma = max(pres_oct, 1e-3) / 2.355                      # octave FWHM -> sigma
        t += pres_db * np.exp(-0.5 * (np.log2(np.maximum(f, 1e-6) / pres_f) / sigma) ** 2)
    return t


# name -> parameters. Order defines the picker order. Append new curves at the
# end so a saved target index keeps pointing at the same curve.
TARGETS: dict[str, dict] = {
    "Flat":          dict(tilt=0.0,  pivot=1000.0, bass_db=0.0),
    "Harman":        dict(tilt=-0.8, pivot=200.0,  bass_db=4.0, bass_f=100.0),
    "B&K":           dict(tilt=-1.0, pivot=400.0,  bass_db=0.0),
    "Gentle tilt":   dict(tilt=-1.0, pivot=120.0,  bass_db=0.0),
    "Open baffle":   dict(tilt=-1.2, pivot=45.0,   bass_db=3.0, bass_f=60.0),
    "Loudness":      dict(tilt=-0.5, pivot=300.0,  bass_db=8.0, bass_f=120.0,
                          treble_db=3.0, treble_f=6000.0),
    # --- psychoacoustic / preference curves -------------------------------
    "Vocal clarity": dict(tilt=-0.8, pivot=200.0,  bass_db=3.5, bass_f=100.0,
                          pres_db=2.5, pres_f=3000.0, pres_oct=2.2),
    "Warm":          dict(tilt=-1.0, pivot=250.0,  bass_db=3.5, bass_f=110.0,
                          treble_db=-3.0, treble_f=9000.0),
    "V-shape":       dict(tilt=-0.2, pivot=700.0,  bass_db=5.0, bass_f=90.0,
                          bass_pow=2.5, treble_db=3.5, treble_f=6000.0,
                          treble_pow=1.6, pres_db=-2.0, pres_f=800.0, pres_oct=1.8),
    "Bass boost":    dict(tilt=-0.7, pivot=200.0,  bass_db=7.0, bass_f=110.0),
}

DEFAULT = "Harman"

DESCRIPTIONS = {
    "Flat":          "Literal flat - reference / very dead rooms / high-directivity speakers",
    "Harman":        "Research default: gentle tilt + ~4 dB bass shelf. Our parametric "
                     "approximation of the shape Olive/Welti published - not Harman's own "
                     "curve.",
    "B&K":           "The 1974 classic shape: flat to 400 Hz then -1 dB/oct, neutral bass. "
                     "Our approximation, not Bruel & Kjaer's own curve.",
    "Gentle tilt":   "Pure -1 dB/oct downslope, no bass shelf",
    "Open baffle":   "Modest bass lift + linear -1.2 dB/oct - suits dipoles",
    "Loudness":      "Boosted bass + treble for low-volume listening",
    "Vocal clarity": "Harman base + a gentle ~3 kHz presence lift - voices forward and "
                     "intelligible (the presence/articulation band). Great for vocal music, "
                     "podcasts, film dialogue.",
    "Warm":          "Relaxed and non-fatiguing: soft bass warmth with a smooth top-end "
                     "rolloff. Easy for long sessions and tames bright rooms.",
    "V-shape":       "The popular 'smiley' - boosted bass and treble with a scooped midrange. "
                     "Exciting for pop/electronic at moderate volume; not for critical listening "
                     "(it recesses vocals).",
    "Bass boost":    "Harman mids/treble with a stronger low shelf - bass-forward for "
                     "hip-hop/electronic without drowning the vocals.",
}


def names() -> list[str]:
    return list(TARGETS)


def build(name: str, freqs: np.ndarray) -> np.ndarray:
    """Target level (dB re midrange) at the given frequencies for a named curve."""
    return _curve(freqs, **TARGETS.get(name, TARGETS[DEFAULT]))


def target_fn(name: str):
    """Return a freqs -> dB callable for `design_channel(target_fn=...)`."""
    return lambda f: build(name, f)
