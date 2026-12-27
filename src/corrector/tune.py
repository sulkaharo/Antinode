"""Closing the loop: measure the corrected system, and let what it says change the filters.

A design pass is open-loop. It predicts what the correction will achieve, and the prediction is
wrong in ways it cannot know about -- engine gain and latency, the difference between the modelled
convolution and the real one, driver nonlinearity. `design.refine_from_measured` has always folded
that residual back, but only when a person pressed Verify and then Refine, once, with nothing
deciding whether the result was actually better.

Two things are added here.

**A loop that knows when to stop.** Iteration on measured data does not monotonically improve: past
a point it chases the microphone's own repeatability and the room's deep nulls, and each pass costs
headroom. So a pass is kept only if it measurably beat the best so far, the best is what ships, and
the loop stops as soon as the improvement drops below what a re-measurement would move anyway.

**Crossover alignment, which no per-channel pass can do.** The design measures each speaker ALONE,
but what a listener hears through a crossover is the acoustic SUM, and that depends on the relative
delay and polarity of two speakers at the seat. Nothing in a per-channel design measures it, which
is exactly why a single measure-and-correct pass cannot get a 2.1 right however good the filters
are: the mains and the sub can each be flat alone and still cancel where they meet. Reported as
"I have hard time believing a single measure & correction calculation can fix issues optimally".

The alignment is COMPUTED from the two impulse responses already measured rather than searched for
by playing more sweeps: summing them at a trial delay is arithmetic, so a thousand candidates cost
less than one sweep. The winner is then confirmed by measurement like everything else.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

#: Below this, a pass has not really improved anything: it is inside what simply re-measuring the
#: same room moves (mic placement, chair, air). Iterating past it fits noise and spends headroom.
CONVERGED_DB = 0.15

#: A pass that scores WORSE than the best by more than this is a regression, not scatter, and the
#: loop stops and keeps the best. Slightly loose so ordinary measurement scatter does not end a run
#: that is still making progress.
REGRESSED_DB = 0.10

#: How much of the measured residual to apply per pass. Less than all of it: the verification is one
#: microphone position, the loop will get another look next pass, and a full-strength correction of
#: a partly-random error overshoots and then oscillates around the target instead of settling.
DAMPING = 0.7

#: The band the score is computed over. Below 40 Hz a single seat says more about the mode than the
#: speaker; above 16 kHz the mic calibration and the seats stop agreeing.
SCORE_BAND = (40.0, 16000.0)


def deviation_db(freqs, achieved_db, target_fn, band: tuple = SCORE_BAND) -> float:
    """RMS deviation from target, ERB-smoothed and level-independent. Lower is better.

    THE score, so that "better" means one thing everywhere: the loop's accept/reject, the
    convergence test and what the Verify panel reports are the same number. Level is removed first
    because the master fader owns it -- a correction is not worse for being quieter.
    """
    from .analyze import smooth_erb
    f = np.asarray(freqs, float)
    got = np.asarray(achieved_db, float)
    err = got - np.asarray(target_fn(f), float)
    mid = (f >= 200) & (f <= 2000)
    if mid.any():
        err = err - np.median(err[mid])
    err = smooth_erb(f, err, "db")
    m = (f >= band[0]) & (f <= band[1]) & np.isfinite(err)
    if not m.any():
        return float("nan")
    return float(np.sqrt(np.mean(err[m] ** 2)))


@dataclass
class Alignment:
    """How a band-limited output should be timed against the one it crosses over with."""

    delay_ms: float = 0.0
    invert: bool = False
    score_db: float = 0.0          # summed level in the overlap band, higher is better
    gain_db: float = 0.0           # ...at this trim, if one was searched
    baseline_db: float = 0.0       # what the CURRENT setting scores, for "is this worth doing"

    @property
    def improvement_db(self) -> float:
        return self.score_db - self.baseline_db


def align_crossover(ir_main, ir_sub, fs: int, xo_hz: float, *,
                    search_ms: float = 8.0, step_ms: float = 0.05,
                    gains_db=(0.0,), octaves: float = 1.0) -> Alignment:
    """The delay and polarity that make `ir_sub` sum best with `ir_main` through the crossover.

    Scored on the MEAN dB of the summed response across the overlap band. Mean-of-dB rather than
    summed energy on purpose: a cancellation notch is a very large negative number in dB and barely
    moves a linear energy total, so this refuses an alignment that buys level either side of the
    crossover by digging a hole in the middle of it -- which is the failure the whole exercise is
    about.

    Sub-sample delays are applied as a phase ramp in the frequency domain, so the search is not
    quantised to the sample grid: at 48 kHz one sample is 21 microseconds but 0.02 ms of error still
    turns into degrees of phase at 80 Hz, and phase is the thing being fixed.

    Both polarities are always tried. A subwoofer whose driver or wiring is inverted is common, the
    correct answer is then a polarity flip rather than a 6.25 ms delay that only looks equivalent at
    one frequency, and the two are indistinguishable unless both are on the table.
    """
    a = np.asarray(ir_main, float)
    b = np.asarray(ir_sub, float)
    n = max(len(a), len(b))
    nfft = 1 << int(np.ceil(np.log2(max(n * 2, 1024))))
    A = np.fft.rfft(a, nfft)
    B = np.fft.rfft(b, nfft)
    f = np.fft.rfftfreq(nfft, 1.0 / float(fs))
    lo, hi = xo_hz / (2.0 ** octaves), xo_hz * (2.0 ** octaves)
    band = (f >= lo) & (f <= hi)
    if not band.any():
        return Alignment()

    def score(tau_s: float, invert: bool, gain_db: float) -> float:
        shift = np.exp(-2j * np.pi * f[band] * tau_s)
        g = (10.0 ** (gain_db / 20.0)) * (-1.0 if invert else 1.0)
        total = A[band] + g * B[band] * shift
        return float(np.mean(20.0 * np.log10(np.abs(total) + 1e-12)))

    best = Alignment(baseline_db=score(0.0, False, 0.0))
    best.score_db = -np.inf
    taus = np.arange(-search_ms, search_ms + step_ms / 2, step_ms) * 1e-3
    for inv in (False, True):
        for g in gains_db:
            for tau in taus:
                s = score(float(tau), inv, float(g))
                if s > best.score_db:
                    best.score_db = s
                    best.delay_ms = float(tau * 1e3)
                    best.invert = bool(inv)
                    best.gain_db = float(g)
    return best


@dataclass
class Pass:
    """One trip round the loop, kept so the run can be explained afterwards."""

    index: int
    score_db: float
    accepted: bool = False
    note: str = ""


@dataclass
class Run:
    """The state a tuning run carries between passes."""

    passes: list = field(default_factory=list)
    best_index: int = -1
    best_score: float = float("inf")
    stopped: str = ""              # "" while running, else why it ended

    def record(self, score: float) -> Pass:
        p = Pass(index=len(self.passes), score_db=float(score))
        self.passes.append(p)
        return p


def decide(run: Run, score: float, max_passes: int,
           converged_db: float = CONVERGED_DB,
           regressed_db: float = REGRESSED_DB) -> tuple:
    """(keep, stop_reason) for a pass that just measured `score`.

    `keep` says whether this pass becomes the new best -- what ships if the run ends here. The
    accept/reject is the safeguard that makes iteration safe to automate at all: without it a run
    that wanders off ships whatever it happened to end on, which is strictly worse than not
    iterating. With it, the worst case of five passes is the result of one.
    """
    p = run.record(score)
    if not np.isfinite(score):
        p.note = "the verification did not produce a usable measurement"
        return False, p.note
    improvement = run.best_score - score
    if score < run.best_score:
        run.best_score, run.best_index = score, p.index
        p.accepted = True
        p.note = f"{score:.2f} dB from target"
    else:
        p.note = f"{score:.2f} dB from target, no better than {run.best_score:.2f}"
    if p.index > 0 and score > run.best_score + regressed_db:
        return p.accepted, (f"stopped: pass {p.index + 1} measured {score:.2f} dB against the best "
                            f"{run.best_score:.2f} dB, so the best one is kept")
    if p.index > 0 and improvement < converged_db:
        return p.accepted, (f"converged: {improvement:+.2f} dB is inside what re-measuring the "
                            f"same room moves, so there is nothing left to chase")
    if p.index + 1 >= max_passes:
        return p.accepted, f"stopped: {max_passes} passes, best {run.best_score:.2f} dB from target"
    return p.accepted, ""
