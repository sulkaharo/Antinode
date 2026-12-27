"""What band each output actually radiates, and which band two outputs share.

This is the piece that makes time-alignment general. The old alignment looked for a direct-sound
onset in every output's impulse response, which is right for a full-range main and meaningless for
a subwoofer: an 80 Hz-limited impulse has no sharp onset, one cycle is 12.5 ms, and "first peak
above threshold" lands a half-cycle out and jitters run to run.

Two outputs can only be compared in time within a band they BOTH reproduce. So instead of special-
casing "the sub", derive every output's passband from its own filters and intersect:

    full-range main      20 Hz – 20 kHz
    sub (lowpass 80)     20 – 80 Hz
    satellite (hp 80)    80 Hz – 20 kHz
    tactile (20–60)      20 – 60 Hz

A sub and a main then share the crossover overlap, and aligning there is not a compromise -- it is
the audible criterion, because coherent summation through the overlap is exactly what a crossover
has to get right. A tweeter and a sub in a 3-way active system share nothing, and that is fine:
`sync.solve_delays` links them transitively through the midrange, which overlaps both.

Pure and hardware-free, so the whole idea is testable without a room.
"""
from __future__ import annotations

#: The audible span an unfiltered output is taken to cover. The low end is where a normal woofer
#: gives up rather than DC, and the high end is nominal 20 kHz -- both only ever used as the outer
#: bound of an intersection, so precision here does not matter.
FULL_RANGE = (20.0, 20000.0)

#: A shared band narrower than this (in octaves) carries too little information to time-align on:
#: the correlation peak broadens as the band narrows, so below roughly a third of an octave the lag
#: is not resolvable to better than a large fraction of a cycle. Reported rather than silently used.
MIN_SHARED_OCTAVES = 0.33


def strip_passband(strip, fs: int = 48000) -> tuple:
    """(low_hz, high_hz) this output radiates, from its own crossover settings.

    Reads the strip's highpass/lowpass rather than its role, so a "main" that the user has
    high-passed at 80 Hz is treated as the satellite it now is, and a role renamed tomorrow does not
    change the arithmetic. Clamped to the audible span and to below Nyquist.
    """
    lo, hi = FULL_RANGE
    hp = getattr(strip, "highpass", None)
    lp = getattr(strip, "lowpass", None)
    if hp is not None and getattr(hp, "freq", None):
        lo = max(lo, float(hp.freq))
    if lp is not None and getattr(lp, "freq", None):
        hi = min(hi, float(lp.freq))
    hi = min(hi, 0.45 * float(fs))          # keep clear of Nyquist
    return (lo, hi) if hi > lo else (lo, lo)


#: A crossover corner is a −6 dB point, not a brick wall: a driver low-passed at 80 Hz still
#: radiates usefully above it, and its partner high-passed at 80 Hz still radiates below. So a
#: filtered edge is stretched by this much when looking for common ground. Half an octave puts the
#: far driver around −12 dB (LR4) -- still real, correlated output -- and it is what makes two
#: ADJACENT drivers in a 3-way system comparable at all: their nominal bands merely touch, and
#: without the stretch the crossover chain has no links and nothing can be aligned.
OVERLAP_OCTAVES = 0.5


def shared_band(a: tuple, b: tuple, slop_octaves: float = OVERLAP_OCTAVES) -> tuple | None:
    """The band two outputs have usefully in common, or None when there is none.

    Edges are stretched by `slop_octaves` to account for the crossover slope, then clamped back to
    the audible span -- so a full-range output's nominal 20 Hz/20 kHz bounds do not move (there is
    no filter there to have a skirt), while a filtered edge does.

    A sub (20–80) and an 80 Hz satellite therefore share ~57–113 Hz: precisely the crossover region
    where both contribute, which is the band the alignment must get right.
    """
    k = 2.0 ** float(slop_octaves)
    lo_a, hi_a = max(FULL_RANGE[0], a[0] / k), min(FULL_RANGE[1], a[1] * k)
    lo_b, hi_b = max(FULL_RANGE[0], b[0] / k), min(FULL_RANGE[1], b[1] * k)
    lo, hi = max(lo_a, lo_b), min(hi_a, hi_b)
    return (lo, hi) if hi > lo * 1.02 else None      # need real width, not a touching edge


def octaves(band: tuple) -> float:
    """Width of a band in octaves -- how much information a correlation has to work with."""
    lo, hi = band
    if lo <= 0 or hi <= lo:
        return 0.0
    import math
    return math.log2(hi / lo)


def usable(band: tuple | None) -> bool:
    """Is this shared band wide enough to time-align on? See MIN_SHARED_OCTAVES."""
    return band is not None and octaves(band) >= MIN_SHARED_OCTAVES


def pair_bands(strips, fs: int = 48000) -> dict:
    """{(out_a, out_b): shared_band} for every pair of outputs that shares a usable band.

    Keyed by the strips' own output numbers, lower first. Pairs with no overlap -- or an overlap too
    narrow to resolve -- are simply absent; the solver treats the graph's connectivity as the
    answer to "can these be aligned at all", which is the honest way to report a 3-way active
    system whose tweeter never meets its sub.
    """
    bands = {int(s.out): strip_passband(s, fs) for s in strips}
    out = {}
    outs = sorted(bands)
    for i, a in enumerate(outs):
        for b in outs[i + 1:]:
            sb = shared_band(bands[a], bands[b])
            if usable(sb):
                out[(a, b)] = sb
    return out


def describe(strips, fs: int = 48000) -> list:
    """Human-readable passband per output, for the wizard to show before it measures."""
    rows = []
    for s in sorted(strips, key=lambda x: x.out):
        lo, hi = strip_passband(s, fs)
        label = getattr(s, "name", "") or f"out {int(s.out) + 1}"
        # ASCII "-", not an en dash: this line is drawn by the alignment wizard, and Dear ImGui's
        # built-in font stops at Latin-1 -- everything above it comes out as the fallback glyph, a
        # literal "?". Reported as "the frequency range uses some non-reproducable character".
        span = (f"{lo:.0f}-{hi / 1000:.0f}k Hz" if hi >= 2000 else f"{lo:.0f}-{hi:.0f} Hz")
        rows.append(f"{label}: {span}")
    return rows
