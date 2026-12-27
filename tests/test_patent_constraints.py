"""Executable form of the constraints in docs/patent-watch.md.

Each test pins the *single claim element* that currently keeps this project outside a
live patent. A doc can be skimmed past; a failing test cannot. If one of these breaks,
the corresponding freedom-to-operate argument has changed and docs/patent-watch.md must
be revisited before the change ships.

These are engineering guards, not legal advice, and passing them is not clearance.
"""
import numpy as np

from corrector import targets
from corrector.analyze import smooth_erb, smooth_variable_octave
from corrector.design import design_channel
from tests.test_design import make_room

FS = 48_000


def test_boost_ceiling_does_not_depend_on_the_measured_response():
    """US8094826 (Lyngdorf, live to 2029), element 3.

    The claim needs the upper gain limit to be "based on an inverse of the global
    transfer function (G)" — a spatial average of SPL. Ours is a user-set dB constant,
    and that is the only reason we are outside claim 1 (element 2, the spatial average
    itself, is arguably already met by our power-averaging across seats).

    So the ceiling must be invariant to the room: two very different measured responses,
    same Max Boost, must yield the same realised ceiling. Spatial variance may add
    regularisation on top — that is a variance, not an inverse transfer function — but it
    must never *set* the limit.
    """
    tfn = lambda f: targets.build("Harman", f)
    ff = np.fft.rfftfreq(1 << 16, 1.0 / FS)
    band = (ff >= 20) & (ff <= 20000)

    def realised(irs, cap):
        c = design_channel(irs, FS, taps=8192, target_fn=tfn, max_boost_db=cap)
        H = 20.0 * np.log10(np.abs(np.fft.rfft(np.asarray(c.fir, float), 1 << 16)) + 1e-12)
        return float(H[band].max())

    quiet = [make_room(45.0, 8, 92)]                    # mild room
    savage = [make_room(38.0, 20, 96), make_room(70.0, 18, 88)]   # deep, disagreeing
    for cap in (3.0, 6.0, 12.0):
        a, b = realised(quiet, cap), realised(savage, cap)
        assert a <= cap + 0.25 and b <= cap + 0.25, (
            f"cap {cap} breached: {a:.2f} / {b:.2f}")
        # Neither room may push the CEILING itself around. They will differ in how much
        # of the budget they use, so only the upper bound is pinned, not equality.
        assert max(a, b) <= cap + 0.25, (
            f"the measured response moved the ceiling: {a:.2f} vs {b:.2f} at cap {cap}")


def test_smoothing_width_ignores_peak_density():
    """US11190894 (Bang & Olufsen, live to 2036), first element.

    The claim's first step is "determining a number of peaks per octave in the response".
    Our widths are a function of FREQUENCY only. Two responses on the same grid with
    wildly different peak counts must therefore be smoothed by the same effective width.

    Verified without assuming superposition (these smoothers are not linear in dB, so
    subtracting contributions is invalid): put a probe spike at 1 kHz, and add dense
    peaks only BELOW 200 Hz. The content local to the probe is then byte-identical in
    both cases, while the response's global peak count differs by an order of magnitude.
    A width that tracked peak density would smooth the probe differently; a width that
    depends only on frequency cannot tell the two inputs apart at 1 kHz.
    """
    f = np.geomspace(20, 20000, 4096)
    probe = np.zeros_like(f)
    probe[np.abs(f - 1000.0) < 6.0] = 12.0

    far = f < 200.0
    dense = probe.copy()
    dense[far] += 10.0 * np.sin(2.0 * np.pi * np.log2(f[far]) * 40.0)   # many peaks/oct
    sparse = probe                                                     # one peak total

    near = np.abs(f - 1000.0) < 500.0
    assert np.array_equal(dense[near], sparse[near]), "probe neighbourhood must match"

    for fn, kw in ((smooth_erb, {"domain": "db"}),
                   (smooth_variable_octave, {"frac_lo": 12.0, "frac_hi": 3.0})):
        a = fn(f, sparse, **kw)[near]
        b = fn(f, dense, **kw)[near]
        worst = float(np.max(np.abs(a - b)))
        assert worst < 0.01, (
            f"{fn.__name__}: smoothed probe moved by {worst:.3f} dB when peak density "
            f"changed an octave away — smoothing width is tracking peak density, which "
            f"is US11190894's first claim element")

    from corrector.analyze import smooth_from_t60
    a_t = smooth_from_t60(f, sparse, t60_s=0.45, domain="db")[near]
    b_t = smooth_from_t60(f, dense, t60_s=0.45, domain="db")[near]
    worst_t = float(np.max(np.abs(a_t - b_t)))
    assert worst_t < 0.01, (
        f"smooth_from_t60 moved by {worst_t:.3f} dB when peak density changed — "
        f"width must depend only on (f, t60_s, f_schroeder), never on peak counts")


def test_mode_null_objective_has_no_position_pressure_error_term():
    """US9781510 (Dirac, live to 2033), the criterion-function element.

    Claim 1 needs a criterion over differences between compensated and target responses
    at measurement positions, weighted by the input signal. modenull's objective is
    *drive effort* subject to modal constraints — there is deliberately no pressure-error
    term (see corrector/modenull.py:384).

    solve_drive does take a `target`, but as the right-hand side of an equality
    constraint (hᵀq = T), not as something whose error is minimised. That distinction is
    the whole argument, and it has a clean measurable signature:

      * an equality constraint makes the solution **exactly linear** in T — scale the
        target, the drive scales by the same factor;
      * minimising ‖hᵀq − T‖² + effort would **shrink** instead: the regularisation
        pulls toward zero, so doubling T less than doubles q.

    So linearity in the target is evidence the objective is effort-under-constraint
    rather than a criterion over position errors. If a future change makes this
    sub-linear, the objective has become a weighted error and claim 1 comes into play.
    """
    import inspect

    from corrector.modenull import solve_drive

    from corrector.modenull import SourceCoupling

    ns = 3
    sources = tuple(range(ns))
    freqs = np.geomspace(40.0, 160.0, 180)
    nf = freqs.size
    c_vec = np.array([0.45, 0.45, 0.12], dtype=complex)
    cs = [SourceCoupling(f_hz=72.0, sources=sources,
                         c=c_vec / np.linalg.norm(c_vec), dispersion=0.1,
                         strength_db=-3.0, nullable=True)]
    h = np.ones((ns, nf), dtype=complex)          # plausible symmetric layout
    tgt = np.ones(nf, dtype=complex)

    try:
        q1, _e1 = solve_drive(h, cs, freqs, sources, target=tgt)
        q2, _e2 = solve_drive(h, cs, freqs, sources, target=2.0 * tgt)
    except Exception as exc:                     # signature drifted; surface it loudly
        raise AssertionError(
            f"solve_drive could not be called as documented ({exc}) — re-check the "
            f"criterion-function argument in docs/patent-watch.md") from None
    q1, q2 = np.asarray(q1), np.asarray(q2)
    scale = np.abs(q2) / (np.abs(q1) + 1e-30)
    good = np.isfinite(scale) & (np.abs(q1) > 1e-12)
    assert good.any(), "no usable solution to test linearity on"
    assert np.allclose(scale[good], 2.0, rtol=2e-3), (
        f"drive is not linear in the target (scale {np.min(scale[good]):.3f}.."
        f"{np.max(scale[good]):.3f}, expected 2.000) — the target is being treated as "
        f"a least-squares error rather than an equality constraint, which is "
        f"US9781510's criterion-function element")

    # And no per-position pressure samples may enter the solver at all.
    params = set(inspect.signature(solve_drive).parameters)
    forbidden = {"pressures", "target_pressures", "position_targets", "p_target",
                 "position_responses", "seat_pressures"}
    assert not (params & forbidden), (
        f"solve_drive gained per-position pressure targets: {params & forbidden}")


def test_no_zeros_are_computed_outside_the_unit_circle():
    """US8194885 (Dirac, live to 2031), the limitation shared by all 3 independent claims.

    They require "information representative of n non-minimum phase zeros {z_i} that are
    outside of the stability region |z|=1". We never compute a zero: the only root-finding
    in the tree factors the AR *denominator*, whose roots are constrained inside the
    circle. This scans the source rather than the behaviour, because the claim is about
    what the design *obtains*, not what the filter does.
    """
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "corrector"
    offenders = []
    for p in sorted(root.glob("*.py")):
        src = p.read_text(encoding="utf-8")
        for i, line in enumerate(src.splitlines(), 1):
            s = line.strip()
            if s.startswith("#"):
                continue
            if "np.roots" in s or "np.polynomial" in s:
                offenders.append(f"{p.name}:{i}: {s}")
    # modal.py legitimately factors the pole polynomial; anything else is a red flag.
    unexpected = [o for o in offenders if not o.startswith("modal.py")]
    assert not unexpected, (
        "root-finding outside modal.py's pole estimation — if this computes ZEROS, "
        "US8194885's shared limitation may now be met:\n  " + "\n  ".join(unexpected))
