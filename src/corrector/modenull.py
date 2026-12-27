"""Mode-classified two-source nulling: decide which room modes a stereo pair can
refuse to excite at all, rather than damping them after the fact.

The idea, and why it is different from what we already do
--------------------------------------------------------
Near an isolated resonance the transfer function from source s to any point x is

    H_s(x, ω) ≈ ψ_m(x) · c_{m,s} / (jω − s_m) + (other modes)

where the pole s_m and the shape ψ_m(x) belong to the *room*, and c_{m,s} is how
strongly source s couples into that mode (for a dipole, essentially the projection
of its radiation onto ∇ψ_m at the speaker). With two independently driven sources
carrying complex weights q = [q_L, q_R], the mode is excited in proportion to

    c_{m,L}·q_L + c_{m,R}·q_R.

Choose q **orthogonal to the coupling vector** c_m and that inner product is zero —
so the mode is not excited *anywhere in the room*, because the position-dependent
part ψ_m(x) multiplies a zero. That is categorically stronger than damping: our CAP
stage shortens a mode's ring-down; this declines to ring it in the first place, and
is spatially robust by construction rather than by averaging over seats.

Why it is measurable from a single seat
--------------------------------------
The residue of mode m in channel s measured at the seat is r_{m,s} = ψ_m(x_seat)·c_{m,s}.
The seat-dependent factor is common to both channels, so the **ratio cancels**:

    ρ_m = r_{m,L} / r_{m,R} = c_{m,L} / c_{m,R}

ρ_m is therefore a property of the room and the speaker placement, not of where the
microphone was. One mic position with per-channel sweeps — which every capture
already has — is enough to classify every mode.

What two front sources can and cannot do
----------------------------------------
The null needs q ∝ [1, −ρ_m]:

* ρ_m ≈ −1 (odd-order lateral/oblique modes — the speakers sit on opposite sides of
  a nodal plane): q ∝ [1, 1], i.e. ordinary common-mode drive. Nullable, cheap.
* ρ_m ≈ +1 (even-order lateral, and every front-back or vertical mode — both
  speakers couple in phase): q ∝ [1, −1], pure differential, which radiates almost
  nothing toward a centre seat. **Not nullable** with two front loudspeakers; those
  modes get CAP damping and magnitude EQ, as before.

So this stage does not replace the modal stage — it triages. Modes it can null are
removed globally; the rest are handed on.

Status: experimental. The classifier and the null geometry are implemented and
tested here; wiring the resulting weights into the low-frequency solve is gated
behind the algorithm registry so the shipping path is untouched.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class ModeCoupling:
    f_hz: float
    ratio: complex             #: ρ = r_L / r_R, independent of mic position
    q: tuple                   #: null drive [q_L, q_R], unit norm
    commonality: float         #: 1 = pure common-mode drive, 0 = pure differential
    nullable: bool             #: is the null drive far enough from differential?
    strength_db: float         #: how strongly the mode shows at the seat (worth acting on?)
    residuals: tuple = ()      #: (|r_L|, |r_R|) for reporting

    @property
    def kind(self) -> str:
        if not self.nullable:
            return "damp-only (in-phase coupling: needs differential drive)"
        return "nullable (anti-phase coupling: common-mode drive)"


def mode_residue(ir: np.ndarray, fs: int, f_hz: float, t60_s: float,
                 skip_ms: float = 5.0) -> complex:
    """Complex amplitude of one damped mode in an impulse response.

    Least-squares projection of the decay onto the known damped complex exponential
    exp(j2πft)·exp(−t/τ). Starting a few ms after the direct sound keeps the
    broadband arrival (which is not modal) out of the estimate. Only the *ratio*
    between channels is used downstream, so the normalisation convention cancels.
    """
    x = np.asarray(ir, dtype=float)
    pk = int(np.argmax(np.abs(x)))
    start = pk + int(skip_ms * 1e-3 * fs)
    tau = max(t60_s, 1e-3) / 6.9078                      # T60 -> exponential time const
    n = min(len(x) - start, int(max(t60_s, 0.05) * fs))
    if n <= 16 or start >= len(x):
        return 0.0 + 0.0j
    seg = x[start:start + n]
    t = np.arange(n) / fs
    z = np.exp(2j * np.pi * f_hz * t) * np.exp(-t / tau)
    denom = float(np.vdot(z, z).real) + 1e-30
    return complex(np.vdot(z, seg) / denom)


def classify_modes(irs_by_channel: dict, modes, fs: int, *, left: int = 0,
                   right: int = 1, min_commonality: float = 0.30,
                   min_strength_db: float = -18.0) -> list[ModeCoupling]:
    """Classify each mode by how the two sources couple into it.

    irs_by_channel: {channel -> impulse response} at ONE seat (per-channel sweeps).
    modes: objects with .f_hz and .t60_s (as produced by the CAP modal stage).

    A mode is marked nullable when the drive that cancels it stays far enough from
    pure differential to still deliver sound to the seat — `commonality` is
    |q_L+q_R| / (|q_L|+|q_R|), which is 1 for common-mode and 0 for differential.
    """
    if left not in irs_by_channel or right not in irs_by_channel:
        return []
    out = []
    strengths = []
    for m in modes or []:
        f = float(getattr(m, "f_hz", np.nan))
        t60 = float(getattr(m, "t60_s", 0.3))
        if not np.isfinite(f) or f <= 0:
            continue
        rl = mode_residue(irs_by_channel[left], fs, f, t60)
        rr = mode_residue(irs_by_channel[right], fs, f, t60)
        if abs(rr) < 1e-18:
            continue
        rho = rl / rr
        # null drive: q_L·c_L + q_R·c_R = 0 with ρ = c_L/c_R  ->  q ∝ [1, −ρ]
        q = np.array([1.0 + 0j, -rho])
        q = q / (np.linalg.norm(q) + 1e-30)
        commonality = float(abs(q[0] + q[1]) / (abs(q[0]) + abs(q[1]) + 1e-30))
        strength = float(np.hypot(abs(rl), abs(rr)))
        strengths.append(strength)
        out.append(ModeCoupling(f_hz=f, ratio=rho, q=(complex(q[0]), complex(q[1])),
                                commonality=commonality,
                                nullable=commonality >= min_commonality,
                                strength_db=strength,
                                residuals=(abs(rl), abs(rr))))
    # express strength in dB relative to the strongest mode, and drop the negligible
    if strengths:
        ref = max(strengths) + 1e-30
        for mc in out:
            mc.strength_db = float(20.0 * np.log10(max(mc.strength_db, 1e-30) / ref))
            if mc.strength_db < min_strength_db:
                mc.nullable = False
    return out


def differential_allowance(freqs: np.ndarray, couplings: list,
                           base: float = 0.0, peak: float = 1.0,
                           q_width: float = 12.0) -> np.ndarray:
    """Frequency-dependent permission for the low-frequency solve to drive L and R
    *asymmetrically*, in [0, 1].

    Our multi-source stage applies a global differential penalty (following
    Brännmark's robustness argument: asymmetric bass is usually a bad trade). But
    asymmetry is exactly the degree of freedom a mode null needs — so instead of one
    global penalty, permit asymmetry only in narrow bands around modes that are
    genuinely nullable, and keep it suppressed everywhere else.

    Each nullable mode contributes a resonance-shaped bump of width f/q_width.
    """
    f = np.asarray(freqs, dtype=float)
    w = np.full_like(f, float(base))
    for mc in couplings or []:
        if not mc.nullable:
            continue
        bw = max(mc.f_hz / max(q_width, 1e-6), 1.0)
        w = np.maximum(w, peak / (1.0 + ((f - mc.f_hz) / bw) ** 2))
    return np.clip(w, 0.0, 1.0)


def report(couplings: list) -> dict:
    """Human-readable summary for the Diagnose view and for experiment logs."""
    rows = []
    for mc in sorted(couplings or [], key=lambda c: c.f_hz):
        rows.append({
            "f_hz": round(mc.f_hz, 1),
            "ratio_db": round(20.0 * np.log10(max(abs(mc.ratio), 1e-12)), 1),
            "ratio_phase_deg": round(float(np.degrees(np.angle(mc.ratio))), 1),
            "commonality": round(mc.commonality, 3),
            "strength_db": round(mc.strength_db, 1),
            "nullable": mc.nullable,
            "kind": mc.kind,
        })
    n = sum(1 for r in rows if r["nullable"])
    return {"modes": rows, "n_nullable": n, "n_total": len(rows)}


# ---- N-source generalisation (mains + subwoofer(s)) -------------------------
# With N independently driven sources the coupling becomes an N-vector c_m and the
# null space of c_m^H is (N−1)-dimensional. That is the whole argument for adding a
# sub: with two sources the null space is 1-D, so nulling a mode fully determines the
# drive and you take whatever seat output that leaves you. With three, it is 2-D —
# enough to null the mode AND still steer seat pressure to the target. Each extra
# source buys one more simultaneous constraint, which is why sub separation is worth
# real money acoustically and not just as a bass extension.

_SOURCE_NAMES = {0: "left speaker", 1: "right speaker", 2: "subwoofer"}


@dataclass
class SourceCoupling:
    """How every source couples into one mode, referenced to a chosen source."""
    f_hz: float
    sources: tuple                 #: channel indices, in the order of `c`
    c: np.ndarray                  #: complex coupling vector, unit norm
    dispersion: float              #: spread of the estimate across seats (confidence)
    strength_db: float             #: level at the seat, re the strongest mode
    nullable: bool = True
    retained_db: float = 0.0       #: seat output kept by the null drive, dB re naive
    alignment: float = 0.0         #: |ĉ·q̂₀| - 1 means only the seat's own drive excites it
    audibility: float = 0.0        #: 0..1, from decay over threshold x level at the seat
    atten_db: float = 0.0          #: planned excitation attenuation


def coupling_vectors(irs_by_position: list, modes, fs: int, sources: tuple,
                     ref: int | None = None, min_strength_db: float = -18.0,
                     max_dispersion: float = 0.45) -> list[SourceCoupling]:
    """Estimate each mode's N-source coupling vector, pooling over seats.

    irs_by_position: [{source -> ir}, ...] — one dict per measured seat.
    The residue of mode m for source s at seat p is psi_m(x_p)·c_{m,s}: the seat
    factor is common to all sources, so ratios to a reference source are
    seat-invariant and can be pooled. We take the complex median over seats and use
    the spread as the confidence — a mode whose ratios disagree between seats is one
    where the model is failing (overlapping modes, a seat near a nodal line, noise),
    and we decline to act on it.

    The reference is the source that couples most STRONGLY to that mode, chosen per
    mode rather than taken from the head of the list. Every ratio is divided by it, so
    a weak reference amplifies both the ratios and their noise — and `sources[0]` is an
    arbitrary ordering, which made whether a mode was nullable depend on which channel
    happened to be listed first. Measured on a real 2.1: referencing a main gave a
    relative spread of 0.451 against a 0.45 limit and the mode was refused; referencing
    the subwoofer, which coupled 2.5x more strongly, gave 0.338 on the same data. The
    normalised coupling vector is identical either way — this is conditioning, not
    physics, and it decided the answer.
    """
    srcs = tuple(sources)
    out, strengths = [], []
    for m in modes or []:
        f = float(getattr(m, "f_hz", np.nan))
        t60 = float(getattr(m, "t60_s", 0.3))
        if not np.isfinite(f) or f <= 0:
            continue
        if ref is None:
            mean_res = {}
            for s in srcs:
                vals = [abs(mode_residue(p[s], fs, f, t60)) for p in irs_by_position if s in p]
                if vals:
                    mean_res[s] = float(np.mean(vals))
            m_ref = max(mean_res, key=mean_res.get) if mean_res else srcs[0]
        else:
            m_ref = ref
        per_seat = []
        for pos in irs_by_position:
            if m_ref not in pos or any(s not in pos for s in srcs):
                continue
            a_ref = mode_residue(pos[m_ref], fs, f, t60)
            if abs(a_ref) < 1e-18:
                continue
            per_seat.append(np.array([mode_residue(pos[s], fs, f, t60) / a_ref
                                      for s in srcs]))
        if not per_seat:
            continue
        stack = np.stack(per_seat)                       # (seats, sources)
        # complex median: median of real and imaginary parts (robust, cheap)
        cvec = np.median(stack.real, axis=0) + 1j * np.median(stack.imag, axis=0)
        nrm = np.linalg.norm(cvec)
        # Spread RELATIVE to the vector it is a spread of. An absolute figure means
        # something different for every source set: adding a strongly-coupled subwoofer
        # lengthens the vector, so the same proportional agreement crosses a fixed
        # threshold purely because there is now more vector to disagree about.
        disp = (float(np.mean(np.abs(stack - cvec))) / float(max(nrm, 1e-18))
                if len(stack) > 1 else 0.0)
        if nrm < 1e-18:
            continue
        strength = float(np.mean([abs(mode_residue(p[m_ref], fs, f, t60))
                                  for p in irs_by_position if m_ref in p]))
        strengths.append(strength)
        out.append(SourceCoupling(f_hz=f, sources=srcs, c=cvec / nrm,
                                  dispersion=disp, strength_db=strength))
    if strengths:
        ref_s = max(strengths) + 1e-30
        for sc in out:
            sc.strength_db = float(20.0 * np.log10(max(sc.strength_db, 1e-30) / ref_s))
            if sc.strength_db < min_strength_db or sc.dispersion > max_dispersion:
                sc.nullable = False
    return out


def null_drive(c: np.ndarray, q0: np.ndarray | None = None,
               depth: float = 1.0) -> np.ndarray:
    """Drive vector with mode `c` projected out: q = (I − depth·ĉĉᴴ)·q0.

    depth=1 is a full null; less trades null depth for whatever else the remaining
    degrees of freedom are wanted for. Returned unnormalised in level — the caller
    rescales to hit the seat target, which is what consumes the next degree of
    freedom.
    """
    c = np.asarray(c, dtype=complex).ravel()
    n = c.size
    ch = c / (np.linalg.norm(c) + 1e-30)
    q = np.full(n, 1.0 / n, dtype=complex) if q0 is None else np.asarray(q0, complex).ravel()
    return q - float(depth) * ch * np.vdot(ch, q)


def retained_gain_db(c: np.ndarray, q_null: np.ndarray,
                     q0: np.ndarray | None = None) -> float:
    """How much of the naive drive's magnitude survives the projection, in dB.

    This is the cost meter for a null. Near 0 dB the null is nearly free (the mode
    was being driven by a component the seat did not need). Very negative means the
    null is cancelling most of the drive — with 2 sources that happens whenever the
    required drive is close to differential, and it is the signal to back off rather
    than silence the seat.
    """
    c = np.asarray(c, complex).ravel()
    q0 = np.full(c.size, 1.0 / c.size, dtype=complex) if q0 is None else np.asarray(q0, complex)
    a = np.linalg.norm(q_null) / (np.linalg.norm(q0) + 1e-30)
    return float(20.0 * np.log10(max(a, 1e-6)))


def common_mode_alignment(c: np.ndarray, q0: np.ndarray | None = None) -> float:
    """|ĉ·q̂₀| — how parallel a mode's coupling is to the naive (equal-drive) vector.

    Near 1, the mode is excited by exactly the component the listener needs, so
    projecting it out removes the sound itself: no drive vector can cancel that mode
    while still delivering bass. Near 0, it is excited by a component the seat does not
    need, and cancelling it is nearly free. This is the geometric statement of what a
    stereo pair can and cannot do, and it is what should decide "nullable" — not how
    large a dent a heavily shrunk projection still happens to make.
    """
    c = np.asarray(c, dtype=complex).ravel()
    n = c.size
    q = np.full(n, 1.0 / n, dtype=complex) if q0 is None else np.asarray(q0, complex).ravel()
    ch = c / (np.linalg.norm(c) + 1e-30)
    qh = q / (np.linalg.norm(q) + 1e-30)
    return float(abs(np.vdot(ch, qh)))


def alignment_limit(min_retained_db: float) -> float:
    """The largest common-mode alignment consistent with a retained-drive budget.

    Projecting the mode direction out of the drive leaves sqrt(1 - a²) of it, so an alignment `a`
    IS a retained level: a = 0.70 is -2.9 dB, a = 0.866 is -6 dB. The two were separate constants
    with different values -- `max_alignment=0.70` beside `min_retained_db=-6.0` -- which are two
    spellings of one decision that disagreed, and the stricter silently won. The stated -6 dB
    budget was therefore never reachable: a mode costing -3.0 dB, well inside it, was refused for
    an alignment of 0.705 against a limit of 0.70.
    """
    lim = 1.0 - 10.0 ** (float(min_retained_db) / 10.0)
    return float(np.sqrt(max(lim, 0.0)))


def plan_nulls(couplings: list, *, min_retained_db: float = -6.0,
               max_alignment: float | None = None,
               q0: np.ndarray | None = None) -> list[SourceCoupling]:
    """Decide which modes to null and how deeply, given the cost of each null.

    A null is accepted when enough drive survives it; otherwise depth is reduced
    until it does, so the stage degrades gracefully instead of gutting the seat. With
    N ≥ 3 sources most nulls are cheap, because the null space is large enough to
    contain a drive that still reaches the listener — the concrete benefit of running
    a subwoofer as its own corrected source rather than a summed low-pass.

    `max_alignment` is DERIVED from `min_retained_db` unless a caller insists, so the
    two cannot disagree — see `alignment_limit`.
    """
    if max_alignment is None:
        max_alignment = alignment_limit(min_retained_db)
    planned = []
    for sc in couplings or []:
        if not sc.nullable:
            planned.append(sc)
            continue
        depth = 1.0
        for _ in range(8):
            q = null_drive(sc.c, q0, depth)
            r = retained_gain_db(sc.c, q, q0)
            if r >= min_retained_db:
                break
            depth *= 0.6
        sc.retained_db = r
        sc.alignment = common_mode_alignment(sc.c, q0)
        # a null is real only if the projection survives at meaningful depth AND the
        # mode is not driven by the very component the seat needs
        sc.nullable = (depth > 0.7 and r >= min_retained_db
                       and sc.alignment <= max_alignment)
        planned.append(sc)
    return planned


def source_weights(freqs: np.ndarray, couplings: list, sources: tuple,
                   q_width: float = 10.0, q0: np.ndarray | None = None) -> dict:
    """Per-source complex weight curves implementing the planned nulls.

    Each accepted mode contributes its projection inside a resonance-shaped band
    around its own frequency, so away from modes the drive returns to the naive
    distribution — the correction is surgical, not a global re-pan of the bass.
    """
    f = np.asarray(freqs, dtype=float)
    n = len(sources)
    base = np.full(n, 1.0 / n, dtype=complex) if q0 is None else np.asarray(q0, complex)
    w = np.tile(base.reshape(n, 1), (1, f.size)).astype(complex)
    for sc in couplings or []:
        if not sc.nullable:
            continue
        bw = max(sc.f_hz / max(q_width, 1e-6), 1.0)
        shape = 1.0 / (1.0 + ((f - sc.f_hz) / bw) ** 2)          # 0..1
        q = null_drive(sc.c, base, 1.0)
        delta = (q - base).reshape(n, 1) * shape.reshape(1, f.size)
        w = w + delta
    return {s: w[i] for i, s in enumerate(sources)}


def solve_drive(h: np.ndarray, couplings: list, freqs: np.ndarray, sources: tuple,
                target: np.ndarray | None = None, effort_w: np.ndarray | None = None,
                lam: float = 1e4, q_width: float = 10.0):
    """Constrained minimum-effort drive: null the classified modes while delivering
    the target at the seat.

    Per frequency solve
        min qᴴWq + Σ_m λ_m(ω)|ĉ_mᵀq|²   subject to   hᵀq = T(ω)
    whose Lagrange solution is, with A = W + Σ_m λ_m ĉ_m* ĉ_mᵀ,
        q = A⁻¹h* · (hᵀA⁻¹h*)⁻¹ · T.

    Note what is NOT here: any term measuring pressure error at sampled positions.
    The objective is drive effort; the room enters as *constraints* derived from
    identified modal physics, and the measured positions are used to estimate those
    parameters and their confidence, not as error samples. That is the substantive
    difference from least-squares-over-seats formulations.

    h: (N, F) complex per-source transfer at the seat. effort_w: (N,) or (N, F) real
    weights — the excursion/effort policy, and also what makes bass management fall
    out (a source weighted heavily in a band simply isn't used there).
    Returns (q, effort) with q (N, F) complex and effort (F,) = |q| relative to the
    naive equal split, in dB — the cost meter, which rises where a null and the seat
    constraint start to conflict.
    """
    h = np.atleast_2d(np.asarray(h, dtype=complex))
    n, nf = h.shape
    f = np.asarray(freqs, dtype=float)
    T = np.ones(nf, dtype=complex) if target is None else np.asarray(target, complex)
    W = np.ones((n, nf)) if effort_w is None else np.broadcast_to(
        np.asarray(effort_w, float).reshape(n, -1), (n, nf))
    # per-mode null penalty, active only within the mode's own band
    lams = []
    for sc in couplings or []:
        if not getattr(sc, "nullable", False):
            continue
        c = np.asarray(sc.c, complex).ravel()
        if c.size != n:
            continue
        bw = max(sc.f_hz / max(q_width, 1e-6), 1.0)
        lams.append((c / (np.linalg.norm(c) + 1e-30),
                     lam / (1.0 + ((f - sc.f_hz) / bw) ** 2)))
    q = np.zeros((n, nf), dtype=complex)
    for k in range(nf):
        A = np.diag(W[:, k].astype(complex))
        for c, prof in lams:
            A = A + prof[k] * np.outer(np.conj(c), c)
        hk = h[:, k]
        try:
            z = np.linalg.solve(A, np.conj(hk))
        except np.linalg.LinAlgError:
            z = np.conj(hk)
        denom = complex(hk @ z)
        q[:, k] = z * (T[k] / denom) if abs(denom) > 1e-30 else 0.0
    naive = np.abs(T) / (np.abs(np.sum(h, axis=0)) + 1e-30) / n
    effort = 20.0 * np.log10(
        np.maximum(np.linalg.norm(q, axis=0), 1e-30) / np.maximum(naive * np.sqrt(n), 1e-30))
    return q, effort


# ---- runtime design: turn the drive solution into playable filters -----------

@dataclass
class LFNullDesign:
    firs: dict                     #: source -> FIR applied to the mono-folded bass
    fs: int
    f_xo: float
    latency_samples: int
    couplings: list
    report: dict
    effort_db: float               #: worst-case drive increase vs a naive mono fold
    #: Mode frequencies this stage took on. The rest were declined as infeasible and belong to
    #: the decay-shaping stage; see `report["admitted_hz"]`.
    admitted_hz: tuple = ()
    #: Worst LEVEL the seat loses below the crossover against the naive mono fold, dB.
    #: The point of the seat target is that this stays near zero; measuring it is how we
    #: found out it did not. Reported so a design can be judged on what it COSTS as well
    #: as on what it fixes.
    level_cost_db: float = 0.0
    #: How far the null had to be backed off to fit `max_level_cost_db`. 1.0 = untouched.
    level_scale: float = 1.0


def design_mode_null_lf(position_irs: list, modes, fs: int, sources=(0, 1),
                        f_xo: float = 120.0, taps: int = 8192, nfft: int = 8192,
                        max_boost_db: float = 6.0, pre_samples: int = 2048,
                        max_effort_db: float = 10.0, max_atten_db: float = 12.0,
                        min_nullable: int = 1, max_level_cost_db: float = 3.0):
    """Design per-source low-frequency drive filters that leave classified modes
    unexcited while preserving what the seat already hears.

    The seat target is set to whatever the *naive* mono fold delivers, T = hᵀq₀, so
    this stage only redistributes bass between the sources — it does not change level
    or tonal balance. That makes it independently auditionable: any audible difference
    is the modal behaviour, not a level or EQ change.

    Realisation matches the existing multi-source playback topology: bass is
    mono-folded, each source gets its own FIR, and the results are summed back — so
    the FIR for source s is simply q_s(ω)/q₀_s, tapering to unity above the crossover
    so nothing outside the bass is touched.

    Returns None when no mode is confidently nullable, which is the honest outcome in
    a symmetric room with two sources.
    """
    if not position_irs or len(sources) < 2:
        return None
    cps = plan_nulls(coupling_vectors(position_irs, modes, fs, sources=tuple(sources)))
    # Rank by audibility and assign each mode a target attenuation, so the budget goes
    # to modes that ring audibly long rather than to whichever happens to be nullable.
    cps = plan_shaping(cps, modes, max_atten_db=max_atten_db)
    if sum(1 for c in cps if c.nullable and c.atten_db >= 1.0) < min_nullable:
        return None

    srcs = tuple(sources)
    n = len(srcs)
    seat = position_irs[0]
    if any(s not in seat for s in srcs):
        return None
    # Common (not per-source) time alignment: removing each source's own delay would
    # destroy the inter-source phase the whole method depends on.
    lead = min(int(np.argmax(np.abs(np.asarray(seat[s], float)))) for s in srcs)
    H = []
    for s in srcs:
        x = np.roll(np.asarray(seat[s], float), -max(lead - 8, 0))[:nfft]
        H.append(np.fft.rfft(x, nfft))
    h = np.stack(H)                                  # (N, F) seat transfer
    freqs = np.fft.rfftfreq(nfft, 1.0 / fs)

    q0 = np.full(n, 1.0 / n, dtype=complex)
    naive_seat = np.einsum("if,i->f", h, q0)
    # The seat target must follow the SMOOTH trend of the naive response, not the
    # response itself: at a mode's peak the seat response *is* the mode, so demanding
    # that it be preserved would force the resonance to stay and make the null
    # unachievable at any effort. Smoothing the magnitude (phase kept) lets the mode
    # go while broad level and tonal balance are held.
    from .analyze import smooth_fractional_octave
    mag = np.abs(naive_seat)
    pos_f = freqs > 0
    sm = np.array(mag)
    sm[pos_f] = 10.0 ** (smooth_fractional_octave(
        freqs[pos_f], 20.0 * np.log10(mag[pos_f] + 1e-12), fraction=3.0) / 20.0)
    target = sm * np.exp(1j * np.angle(naive_seat))
    # Shaping rather than all-or-nothing nulling: admit modes worst-first, each to its
    # planned attenuation, stopping when the effort ceiling binds.
    q, effort, admitted, achieved = shape_drive(h, cps, freqs, srcs, target=target,
                                                max_effort_db=max_effort_db)
    if not admitted:
        return None

    # Only act in the bass, and only as hard as the boost budget allows.
    ratio = q / q0.reshape(n, 1)                     # 1.0 == naive mono fold
    band = 1.0 / (1.0 + (freqs / max(f_xo, 1.0)) ** 8)          # smooth LF-only window
    ratio = 1.0 + (ratio - 1.0) * band
    cap = 10.0 ** (max_boost_db / 20.0)
    mag = np.abs(ratio)
    over = mag > cap
    if over.any():                                   # rein in, keep the phase
        ratio[over] = ratio[over] / mag[over] * cap

    # --- the stage must not COST LEVEL ---------------------------------------------
    #
    # The seat target is the smoothed naive response precisely so this stage only
    # redistributes bass between sources -- "it does not change level or tonal balance",
    # as the docstring says. That was a claim about the design and was never checked
    # against what the drive actually achieves, and in a real room it was wrong by 11 dB
    # at 36 Hz: mode nulling had removed most of the deep bass. Measured against Dirac on
    # the same speakers, which keeps it: "substantially more bass on the very low
    # frequencies".
    #
    # Attenuating a mode necessarily attenuates its OUTPUT, and below ~50 Hz in a small
    # room the modes are not a defect on top of the bass -- they very largely ARE the
    # bass. Shortening decay 15% is not worth 11 dB of level there, however good the
    # decay number looks on its own.
    #
    # So the null is backed off, as a whole, until the worst level it costs anywhere
    # below the crossover fits the budget. Scaling `ratio` toward 1.0 is the honest knob:
    # it keeps the drive's shape and phase relationships and only reduces how hard it is
    # applied, so a mode that can be attenuated cheaply still is.
    # SMOOTHED, and that distinction is the whole design of this check. At a mode's own
    # peak the response IS the mode, so a null is supposed to pull it down -- charging the
    # stage for that would forbid it from doing anything at all. What must not happen is
    # the BROADBAND level going with it. So both sides are third-octave smoothed, the same
    # smoothing the seat target itself uses: a narrow notch costs almost nothing here, and
    # a null that drags a whole octave of bass down with it is caught.
    def seat_loss_db(rat):
        got = np.einsum("if,if->f", h, q0.reshape(n, 1) * rat)

        def sm_db(x):
            db = 20.0 * np.log10(np.abs(x) + 1e-30)
            out = np.array(db)
            out[pos_f] = smooth_fractional_octave(freqs[pos_f], db[pos_f], fraction=3.0)
            return out

        with np.errstate(divide="ignore", invalid="ignore"):
            return sm_db(got) - sm_db(naive_seat)

    lf_band = (freqs > 0) & (freqs <= max(f_xo, 1.0))
    level_scale, level_cost = 1.0, 0.0
    if lf_band.any():
        for _ in range(16):
            loss = seat_loss_db(1.0 + (ratio - 1.0) * level_scale)[lf_band]
            level_cost = float(-np.nanmin(loss)) if loss.size else 0.0
            if level_cost <= float(max_level_cost_db) or level_scale < 0.02:
                break
            level_scale *= 0.8
        ratio = 1.0 + (ratio - 1.0) * level_scale

    lat = min(pre_samples, taps // 2)
    win = np.hanning(2 * lat + 1)

    def synth(rat):
        out = {}
        for i, s in enumerate(srcs):
            ir = np.fft.irfft(rat[i], nfft)
            ir = np.roll(ir, lat)[: taps]
            # taper the pre-arrival side so truncation can't leave audible pre-ring
            ir[:lat] *= win[:lat]
            if len(ir) > 2 * lat:
                ir[-lat:] *= win[lat + 1:][:lat]
            out[s] = ir.astype(np.float64)
        return out

    # Enforce the boost budget on the REALISED filters, not just on the frequency
    # response we asked for: windowing and truncation move peaks, so a cap applied
    # only pre-synthesis can be exceeded by the filter that actually ships.
    lo_band = freqs <= max(f_xo * 2.0, 200.0)
    firs = synth(ratio)
    for _ in range(6):
        peak = max(float(np.max(20.0 * np.log10(
            np.abs(np.fft.rfft(firs[s], nfft))[lo_band] + 1e-12))) for s in srcs)
        if peak <= max_boost_db + 0.2:
            break
        ratio = 1.0 + (ratio - 1.0) * 0.8          # back off uniformly, keep the shape
        firs = synth(ratio)
    # The boost-budget loop above may have backed the drive off further, so the level
    # cost is re-measured on what actually ships rather than on what was planned.
    if lf_band.any():
        level_cost = float(-np.nanmin(seat_loss_db(ratio)[lf_band]))
    rep = report_n(cps)
    rep["achieved_db"] = {k: round(v, 1) for k, v in achieved.items()}
    rep["level_cost_db"] = round(level_cost, 1)
    rep["level_scale"] = round(level_scale, 3)
    # WHICH modes this stage actually took on. Everything else it looked at and declined --
    # because the null would not survive (retained_db) or because the mode is driven by the very
    # component the seat needs (alignment) -- is not handled here and should be handed to the
    # decay shaping instead. Without this both stages received the same mode list and a mode
    # could be nulled AND shaped, which is two corrections for one problem.
    rep["admitted_hz"] = sorted(round(float(getattr(sc, "f_hz", 0.0)), 1) for sc in admitted)
    rep["advice"] = placement_advice(cps, srcs,
                                     labels=[_SOURCE_NAMES.get(s, f"source {s}") for s in srcs])
    return LFNullDesign(firs=firs, fs=fs, f_xo=float(f_xo), latency_samples=int(lat),
                        couplings=cps, report=rep,
                        effort_db=float(np.max(effort[freqs <= f_xo], initial=0.0)),
                        level_cost_db=round(float(level_cost), 2),
                        level_scale=round(float(level_scale), 3),
                        admitted_hz=tuple(rep["admitted_hz"]))


def report_n(couplings: list) -> dict:
    """Summary for the UI and for experiment logs (N-source form)."""
    rows = []
    for sc in sorted(couplings or [], key=lambda c: c.f_hz):
        c = np.asarray(sc.c, complex)
        rel = c / (c[0] + 1e-30)
        rows.append({"f_hz": round(sc.f_hz, 1),
                     # "@" and a degree sign rather than the angle symbol: both are inside Latin-1, which is as
                     # far as the GUI's built-in font goes.
                     "coupling": [f"{abs(v):.2f}@{np.degrees(np.angle(v)):+.0f}\N{DEGREE SIGN}"
                                  for v in rel],
                     "dispersion": round(sc.dispersion, 3),
                     "strength_db": round(sc.strength_db, 1),
                     "retained_db": round(sc.retained_db, 1),
                     "nullable": sc.nullable})
    return {"modes": rows, "n_nullable": sum(1 for r in rows if r["nullable"]),
            "n_total": len(rows)}


# ---- modal-amplitude shaping ------------------------------------------------
# Nulling is all-or-nothing: a mode is either projected out or left alone, and with
# few sources most modes fall on the "left alone" side. Shaping generalises it —
# attenuate each mode's excitation by as much as the degrees of freedom and the effort
# budget allow, allocating that budget by audibility rather than by arithmetic
# convenience.
#
# The objective stays in MODAL-COEFFICIENT space: we weight |c_m^T q|^2 per mode, which
# is a position-independent physical quantity, and constrain the seat. There is still
# no term measuring pressure error at sampled positions, so this reduces variance at
# every seat by reducing modal amplitude everywhere rather than by fitting the seats
# we happened to measure.

#: Decay-time audibility thresholds, s, at octave centres — Fazenda, Stephenson &
#: Goldberg, JASA 137(3):1088-1098, 2015 (level-controlled, music program). Below these
#: a mode's decay is not detectable, so there is nothing to spend effort on.
_DECAY_THRESH_HZ = np.array([32.0, 63.0, 125.0, 250.0])
_DECAY_THRESH_S = np.array([0.90, 0.51, 0.30, 0.12])


def audibility(f_hz: float, t60_s: float, strength_db: float) -> float:
    """How much a mode is worth acting on, in [0, ~1].

    Three measured factors, multiplied: how far its decay exceeds the audibility
    threshold at its frequency, how strongly it shows at the seat, and nothing else.
    A mode that decays below threshold scores zero however loud it is, because
    shortening it further buys nothing a listener can hear.
    """
    lim = float(np.interp(np.log2(max(f_hz, 1e-6)),
                          np.log2(_DECAY_THRESH_HZ), _DECAY_THRESH_S))
    # saturate at twice the threshold: a mode ringing 2x longer than the audibility
    # limit is unambiguously worth acting on, and scaling beyond that just compresses
    # the ranking of modes that all need attention anyway.
    decay_excess = float(np.clip(t60_s / max(lim, 1e-6) - 1.0, 0.0, 1.0))
    loudness = float(np.clip((strength_db + 24.0) / 24.0, 0.0, 1.0))
    return decay_excess * loudness


def plan_shaping(couplings: list, modes=None, max_atten_db: float = 12.0) -> list:
    """Assign each mode a target excitation attenuation, ranked by audibility.

    Modes we can null outright get the full target; the rest get a share scaled by
    audibility, because partial attenuation of a strongly audible mode is usually
    worth more than a perfect null of an inaudible one. Sets `.atten_db` on each
    coupling and returns them sorted worst-first.
    """
    by_f = {round(float(getattr(m, "f_hz", -1)), 1): m for m in (modes or [])}
    for sc in couplings or []:
        m = by_f.get(round(sc.f_hz, 1))
        t60 = float(getattr(m, "t60_s", 0.4)) if m is not None else 0.4
        sc.audibility = audibility(sc.f_hz, t60, sc.strength_db)
        sc.atten_db = float(max_atten_db) * sc.audibility
        if sc.dispersion > 0.45:              # untrusted estimate: do not act hard
            sc.atten_db *= 0.3
    return sorted(couplings or [], key=lambda c: -getattr(c, "audibility", 0.0))


def shape_drive(h: np.ndarray, couplings: list, freqs: np.ndarray, sources: tuple,
                target: np.ndarray | None = None, effort_w: np.ndarray | None = None,
                max_effort_db: float = 10.0, q_width: float = 10.0):
    """Drive vector attenuating each mode toward its planned target.

    The penalty for mode m is chosen from its requested attenuation rather than being
    a hard null: |c^T q| falls roughly as 1/(1+lambda) for a well-conditioned mode, so
    lambda ~ 10^(atten/20) - 1 lands near the request, and the seat constraint plus the
    effort ceiling take care of the rest. Modes are admitted worst-first and the loop
    stops when effort would exceed the ceiling — so the budget goes to the modes that
    matter, and a mode that cannot be attenuated cheaply is simply not.
    """
    admitted, achieved = [], {}
    q, effort = solve_drive(h, [], freqs, sources, target=target, effort_w=effort_w)
    # Measure each null's cost as the INCREASE over the no-null solution. The absolute
    # figure is not the right yardstick: hitting a smoothed seat target already needs
    # drive that differs from a naive equal split, so comparing against the naive split
    # charged every mode for effort it had not caused and admitted nothing.
    base_effort = float(np.max(effort)) if effort.size else 0.0
    for sc in couplings or []:
        want = float(getattr(sc, "atten_db", 0.0))
        if want < 1.0 or not getattr(sc, "nullable", True):
            continue
        # Ask for less rather than give up. The planned attenuation is what the mode DESERVES on
        # audibility grounds; what it can have is whatever the effort budget affords. Treating that
        # as all-or-nothing threw away the whole mode whenever the full request did not fit -- on a
        # real 2.1 the one mode in the room asked for 11 dB, cost 12.5 dB of extra drive against a
        # 10 dB ceiling, and was dropped, so the stage did nothing at all rather than the 6 dB it
        # could comfortably have had. `plan_nulls` already backs off like this for the retained-
        # drive constraint; the effort constraint had no equivalent.
        trial = admitted + [sc]
        fitted = None
        for _ in range(6):
            lam = 10.0 ** (want / 20.0) - 1.0
            q_t, eff_t = solve_drive(h, trial, freqs, sources, target=target,
                                     effort_w=effort_w, lam=max(lam, 0.1) * 100.0,
                                     q_width=q_width)
            peak = (float(np.max(eff_t)) - base_effort) if eff_t.size else 0.0
            if peak <= max_effort_db:
                fitted = (q_t, eff_t)
                break
            want *= 0.6
            if want < 1.0:                     # below this it is not worth the filter
                break
        if fitted is None:                     # too expensive at any useful depth: skip it
            sc.atten_db = 0.0
            continue
        sc.atten_db = float(want)              # what it actually got, not what it asked for
        q_t, eff_t = fitted
        admitted, q, effort = trial, q_t, eff_t
        k = int(np.argmin(np.abs(freqs - sc.f_hz)))
        c = np.asarray(sc.c, complex)
        c = c / (np.linalg.norm(c) + 1e-30)
        q0 = np.full(len(sources), 1.0 / len(sources), dtype=complex)
        ref = abs(complex(c @ q0))
        got = abs(complex(c @ q[:, k]))
        achieved[round(sc.f_hz, 1)] = (20.0 * np.log10(max(got, 1e-12) / max(ref, 1e-12))
                                       if ref > 1e-12 else 0.0)
    return q, effort, admitted, achieved


def placement_advice(couplings: list, sources: tuple, labels=None) -> list[dict]:
    """Turn measured coupling into physical-placement suggestions.

    The coupling vector says how strongly each loudspeaker drives each mode, and that
    is a property of where the loudspeakers are — so it is directly actionable in a way
    a filter is not. Moving a source 30 cm changes its coupling; no amount of DSP buys
    back a mode that both sources drive identically, whereas a placement change can.

    Returns one entry per mode worth commenting on, worst first.
    """
    names = list(labels) if labels else [f"source {s}" for s in sources]
    out = []
    for sc in sorted(couplings or [], key=lambda c: -getattr(c, "audibility",
                                                             c.strength_db)):
        c = np.abs(np.asarray(sc.c, complex))
        if c.size < 2 or float(np.max(c)) <= 0:
            continue
        i_hi, i_lo = int(np.argmax(c)), int(np.argmin(c))
        spread_db = float(20.0 * np.log10(max(c[i_hi], 1e-12) / max(c[i_lo], 1e-12)))
        nullable = bool(getattr(sc, "nullable", False))
        align = getattr(sc, "alignment", common_mode_alignment(sc.c))
        if align > 0.9:            # driven by exactly the component the seat needs
            nullable = False
        if getattr(sc, "audibility", 1.0) < 0.05:
            note = ("decays fast enough not to be audible as ringing - nothing to do "
                    "here")
        elif nullable:
            note = ("this mode can be cancelled electrically - no placement change "
                    "needed")
        elif spread_db < 2.0:
            note = (f"both sources drive it almost equally, so no stereo drive can "
                    f"cancel it. Moving one of them, or adding a subwoofer as a third "
                    f"source, would make it controllable; a bass trap also works.")
        else:
            note = (f"{names[i_hi]} drives it {spread_db:.0f} dB harder than "
                    f"{names[i_lo]}. Moving or rotating {names[i_hi]} changes that "
                    f"coupling - a 20-30 cm shift is usually enough to test.")
        out.append({"f_hz": round(sc.f_hz, 1), "spread_db": round(spread_db, 1),
                    "driven_hardest_by": names[i_hi], "nullable": nullable,
                    "confidence": "low" if sc.dispersion > 0.45 else "ok",
                    "advice": note})
    return out
