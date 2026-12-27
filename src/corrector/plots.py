"""Server-side plots (matplotlib -> PNG bytes) for the GUI.

Frequency response, before/after correction, and the impulse response / energy-
time curve — the last is how you *see* reflections in the measurement.
"""

from __future__ import annotations

import io

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from scipy.signal import hilbert  # noqa: E402

from .analyze import next_pow2, magnitude_db, smooth_variable_octave  # noqa: E402
from .design import spatial_stats, default_target  # noqa: E402


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()


def _style(ax, ylabel="Level (dB)"):
    ax.set_xscale("log")
    ax.set_xlim(20, 20_000)
    ax.set_xticks([20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000])
    ax.set_xticklabels(["20", "50", "100", "200", "500", "1k", "2k", "5k", "10k", "20k"])
    ax.grid(True, which="both", alpha=0.3)
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel(ylabel)


def response_png(group_irs: dict[str, list[np.ndarray]], fs: int, cal=None) -> bytes:
    """Frequency response per group (energy-averaged over positions, smoothed)."""
    fig, ax = plt.subplots(figsize=(9, 4.2))
    for label, irs in group_irs.items():
        if not irs:
            continue
        nfft = next_pow2(max(len(ir) for ir in irs) * 2)
        freqs, mean_db, _ = spatial_stats(irs, fs, nfft)
        if cal is not None:
            mean_db = cal.correct_magnitude_db(freqs, mean_db)
        mean_db -= np.median(mean_db[(freqs >= 200) & (freqs <= 2000)])
        sm = smooth_variable_octave(freqs, mean_db)
        ax.plot(freqs, sm, label=label, lw=1.6)
    ax.legend(loc="lower center", ncol=4, fontsize=9)
    ax.set_ylim(-30, 15)
    _style(ax)
    fig.suptitle("Measured room response", fontsize=11)
    return _png(fig)


def correction_png(corr, label: str = "") -> bytes:
    """Before / after / target for one channel's correction."""
    fig, ax = plt.subplots(figsize=(9, 4.2))
    f = corr.freqs
    ax.plot(f, corr.measured_db, label="measured", color="#c0392b", lw=1.3, alpha=0.9)
    ax.plot(f, corr.predicted_db, label="corrected", color="#2471a3", lw=1.8)
    ax.plot(f, default_target(f), label="target", color="#555", ls="--", lw=1.1)
    ax.fill_between(f, corr.measured_db, corr.predicted_db, color="#2471a3", alpha=0.10)
    ax.legend(loc="lower center", ncol=3, fontsize=9)
    ax.set_ylim(-24, 15)
    _style(ax)
    fig.suptitle(f"Correction {label}".strip(), fontsize=11)
    return _png(fig)


def impulse_png(ir: np.ndarray, fs: int, label: str = "", window_ms: float = 40.0) -> bytes:
    """Energy-time curve (dB envelope) — reflections show as spikes after the
    direct-sound peak."""
    peak = int(np.argmax(np.abs(ir)))
    n = int(window_ms * 1e-3 * fs)
    seg = ir[peak: peak + n]
    env = np.abs(hilbert(seg))
    env_db = 20 * np.log10(env / (np.max(env) + 1e-12) + 1e-6)
    t = np.arange(len(seg)) / fs * 1e3

    fig, ax = plt.subplots(figsize=(9, 3.6))
    ax.plot(t, env_db, color="#2471a3", lw=1.2)
    ax.set_xlim(0, window_ms)
    ax.set_ylim(-60, 3)
    ax.grid(True, alpha=0.3)
    ax.set_xlabel("Time after direct sound (ms)")
    ax.set_ylabel("Level (dB)")
    fig.suptitle(f"Energy-time curve {label}".strip(), fontsize=11)
    return _png(fig)
