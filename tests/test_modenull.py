"""Mode-classified two-source nulling: does the classifier recover known coupling?"""
import numpy as np
from corrector.modenull import (classify_modes, differential_allowance, mode_residue,
                                report)
FS = 48_000


class M:
    def __init__(self, f, t60):
        self.f_hz, self.t60_s = f, t60


def _pair(specs, n=48000):
    """Build L/R IRs that SHARE poles but have per-channel residue signs/amplitudes.
    specs: [(f_hz, t60, amp_L, amp_R)]"""
    t = np.arange(n) / FS
    irs = {}
    for ch, idx in ((0, 2), (1, 3)):
        x = np.zeros(n)
        x[100] = 1.0
        for f, t60, *amps in specs:
            a = amps[idx - 2]
            tau = t60 / 6.9078
            env = np.zeros(n)
            env[100:] = np.exp(-t[: n - 100] / tau)
            x += a * np.sin(2 * np.pi * f * t) * env
        irs[ch] = x
    return irs


def test_classifier_recovers_known_coupling():
    # 45 Hz anti-phase (odd-order-like): nullable by common-mode drive
    # 80 Hz in-phase (even/front-back-like): needs differential -> NOT nullable
    irs = _pair([(45.0, 0.6, +0.5, -0.5), (80.0, 0.5, +0.5, +0.5)])
    cps = classify_modes(irs, [M(45.0, 0.6), M(80.0, 0.5)], FS)
    by = {round(c.f_hz): c for c in cps}
    assert set(by) == {45, 80}
    lo, hi = by[45], by[80]
    assert lo.ratio.real < -0.5, f"45 Hz should be anti-phase, got rho={lo.ratio:.2f}"
    assert hi.ratio.real > 0.5, f"80 Hz should be in-phase, got rho={hi.ratio:.2f}"
    assert lo.commonality > 0.7 and lo.nullable, f"45 Hz should be nullable ({lo.commonality:.2f})"
    assert hi.commonality < 0.3 and not hi.nullable, f"80 Hz must not be ({hi.commonality:.2f})"
    # the null drive really does cancel the mode: q . c = 0
    for c in cps:
        cvec = np.array([c.ratio, 1.0 + 0j])          # c ∝ [rho, 1]
        assert abs(complex(c.q[0]) * cvec[0] + complex(c.q[1]) * cvec[1]) < 1e-9


def test_ratio_is_independent_of_seat():
    """The whole point: rho is a room/placement property, so a second seat (different
    psi_m, hence different absolute residues) must give the same ratio."""
    a = _pair([(52.0, 0.6, +0.60, -0.30)])
    b = {ch: ir * 0.25 for ch, ir in a.items()}       # another seat: psi_m scaled
    ra = classify_modes(a, [M(52.0, 0.6)], FS)[0].ratio
    rb = classify_modes(b, [M(52.0, 0.6)], FS)[0].ratio
    assert abs(ra - rb) < 1e-6, f"ratio moved with the seat: {ra:.3f} vs {rb:.3f}"
    assert abs(abs(ra) - 2.0) < 0.15, f"expected |rho|~2 (0.60/0.30), got {abs(ra):.2f}"


def test_differential_allowance_is_narrow_and_targeted():
    irs = _pair([(45.0, 0.6, +0.5, -0.5), (80.0, 0.5, +0.5, +0.5)])
    cps = classify_modes(irs, [M(45.0, 0.6), M(80.0, 0.5)], FS)
    f = np.geomspace(20, 500, 2000)
    w = differential_allowance(f, cps)
    at = lambda x: float(np.interp(x, f, w))
    assert at(45) > 0.9, "asymmetry must be permitted at the nullable mode"
    assert at(80) < 0.15, "and withheld at the mode that cannot be nulled"
    assert at(200) < 0.05 and at(25) < 0.2, "and suppressed away from nullable modes"
    r = report(cps)
    assert r["n_nullable"] == 1 and r["n_total"] == 2


def test_weak_modes_are_left_alone():
    irs = _pair([(45.0, 0.6, +0.5, -0.5), (140.0, 0.4, +0.002, -0.002)])
    cps = classify_modes(irs, [M(45.0, 0.6), M(140.0, 0.4)], FS)
    weak = next(c for c in cps if round(c.f_hz) == 140)
    assert not weak.nullable, "a mode 40+ dB down at the seat is not worth acting on"


# ---- N-source (mains + subwoofer) ------------------------------------------

def _multiseat(specs, seats=(1.0, 0.55, -0.30), n=48000, sources=(0, 1, 2)):
    """Synthesise per-source IRs at several seats sharing poles.
    specs: [(f_hz, t60, {source: coupling})]; each seat scales ALL sources by psi_m."""
    t = np.arange(n) / FS
    out = []
    for psi in seats:
        pos = {}
        for s in sources:
            x = np.zeros(n)
            x[100] = 1.0
            for f, t60, cmap in specs:
                tau = t60 / 6.9078
                env = np.zeros(n)
                env[100:] = np.exp(-t[: n - 100] / tau)
                x += psi * cmap.get(s, 0.0) * np.sin(2 * np.pi * f * t) * env
            pos[s] = x
        out.append(pos)
    return out


def test_n_source_coupling_is_seat_invariant():
    from corrector.modenull import coupling_vectors
    # a mode the SUB drives hard and the mains drive weakly and anti-phase
    specs = [(48.0, 0.6, {0: +0.20, 1: -0.20, 2: +0.60})]
    pos = _multiseat(specs)
    cs = coupling_vectors(pos, [M(48.0, 0.6)], FS, sources=(0, 1, 2))
    assert len(cs) == 1
    c = cs[0]
    # recovered coupling, referenced to source 0 then normalised
    rel = c.c / c.c[0]
    assert abs(rel[1] - (-1.0)) < 0.1, f"L/R should be anti-phase, got {rel[1]:.2f}"
    assert abs(rel[2] - 3.0) < 0.3, f"sub should couple 3x the main, got {rel[2]:.2f}"
    # pooled across three seats with very different (even sign-flipped) mode shapes
    assert c.dispersion < 0.05, f"seat-invariance broken: dispersion {c.dispersion:.3f}"


def test_extra_source_makes_in_phase_modes_nullable():
    """The concrete reason to drive a sub as its own corrected source.

    An in-phase mode (both mains couple with the same sign) has a null direction that
    is differential for a stereo pair — which delivers no pressure to a centre seat,
    so the null and the seat target fight and the required drive explodes. Add a third
    source coupling differently (it sits elsewhere in the room) and the null space
    becomes 2-D: the mode can be left unexcited AND the seat still served.
    """
    from corrector.modenull import coupling_vectors, plan_nulls, solve_drive
    # mains couple in phase; the sub sits nearer a node of this mode, so it couples
    # to it far more weakly - a different direction in coupling space
    spec2 = [(72.0, 0.5, {0: +0.45, 1: +0.45})]
    spec3 = [(72.0, 0.5, {0: +0.45, 1: +0.45, 2: +0.12})]
    f = np.geomspace(40, 160, 240)
    at72 = np.argmin(np.abs(f - 72.0))

    def null_depth_db(sources, specs):
        """Achieved modal excitation, dB re the naive equal-split drive, WHILE the
        seat target is met exactly. More negative = the mode is actually nulled."""
        pos = _multiseat(specs, sources=sources)
        cs = plan_nulls(coupling_vectors(pos, [M(72.0, 0.5)], FS, sources=sources))
        for c in cs:                       # this test is about geometry, not gating
            c.nullable = True
        n = len(sources)
        h = np.ones((n, f.size), dtype=complex)   # plausible symmetric layout
        q, _eff = solve_drive(h, cs, f, sources)
        c = np.asarray(cs[0].c, complex)
        c = c / np.linalg.norm(c)
        naive = np.full(n, 1.0 / n, dtype=complex)
        got = abs(complex(c @ q[:, at72]))
        ref = abs(complex(c @ naive))
        # seat target must still be satisfied
        assert abs(complex(h[:, at72] @ q[:, at72]) - 1.0) < 1e-6
        return 20.0 * np.log10(max(got, 1e-12) / max(ref, 1e-12))

    d2 = null_depth_db((0, 1), spec2)
    d3 = null_depth_db((0, 1, 2), spec3)
    assert d2 > -6.0, f"2 sources: an in-phase mode cannot be nulled while serving the seat ({d2:.1f} dB)"
    assert d3 < -20.0, f"a differently-coupled 3rd source should null it deeply ({d3:.1f} dB)"


def test_solve_drive_nulls_and_hits_target():
    from corrector.modenull import coupling_vectors, plan_nulls, solve_drive
    specs = [(50.0, 0.6, {0: +0.30, 1: -0.30, 2: +0.55})]
    pos = _multiseat(specs, sources=(0, 1, 2))
    cs = plan_nulls(coupling_vectors(pos, [M(50.0, 0.6)], FS, sources=(0, 1, 2)))
    f = np.geomspace(30, 200, 300)
    h = np.stack([np.ones_like(f), np.ones_like(f), 0.8 * np.ones_like(f)]).astype(complex)
    q, eff = solve_drive(h, cs, f, (0, 1, 2))
    k = np.argmin(np.abs(f - 50.0))
    # the seat constraint is met exactly at every frequency
    assert abs(complex(h[:, k] @ q[:, k]) - 1.0) < 1e-6
    # and the mode is not excited
    c = np.asarray(cs[0].c, complex)
    c = c / np.linalg.norm(c)
    assert abs(complex(c @ q[:, k])) < 5e-2, "mode should be (near) unexcited at its peak"
    # away from the mode the drive relaxes back toward the naive split
    far = np.argmin(np.abs(f - 190.0))
    assert abs(complex(c @ q[:, far])) > abs(complex(c @ q[:, k])), "action is band-limited"


def test_dispersion_gate_rejects_inconsistent_modes():
    """A mode whose coupling direction disagrees between seats is one where the modal
    model is failing (overlapping modes, a seat on a nodal surface, misidentified
    pole). Decline to act rather than aim a null wrongly — a wrong null can make some
    locations worse, which is this method's characteristic risk."""
    from corrector.modenull import coupling_vectors
    # each seat implies a DIFFERENT coupling ratio -> invariance violated
    seats = [{0: +0.40, 1: -0.40}, {0: +0.40, 1: +0.10}, {0: +0.40, 1: -0.90}]
    t = np.arange(48000) / FS
    pos = []
    for cmap in seats:
        p = {}
        for sset in (0, 1):
            x = np.zeros(48000)
            x[100] = 1.0
            env = np.zeros(48000)
            env[100:] = np.exp(-t[: 48000 - 100] / (0.5 / 6.9078))
            x += cmap[sset] * np.sin(2 * np.pi * 60.0 * t) * env
            p[sset] = x
        pos.append(p)
    cs = coupling_vectors(pos, [M(60.0, 0.5)], FS, sources=(0, 1), max_dispersion=0.15)
    assert cs, "the mode should still be reported"
    assert cs[0].dispersion > 0.15, f"dispersion should be high, got {cs[0].dispersion:.3f}"
    assert not cs[0].nullable, "inconsistent coupling must not be acted on"
    # a consistent room passes the same gate
    ok = coupling_vectors(_multiseat([(60.0, 0.5, {0: 0.4, 1: -0.4})], sources=(0, 1)),
                          [M(60.0, 0.5)], FS, sources=(0, 1), max_dispersion=0.15)
    assert ok[0].nullable, "a consistent mode must survive the gate"


def test_source_weights_are_surgical():
    from corrector.modenull import coupling_vectors, plan_nulls, source_weights
    specs = [(45.0, 0.6, {0: +0.3, 1: -0.3, 2: +0.5})]
    pos = _multiseat(specs, sources=(0, 1, 2))
    cs = plan_nulls(coupling_vectors(pos, [M(45.0, 0.6)], FS, sources=(0, 1, 2)))
    f = np.geomspace(20, 400, 1500)
    w = source_weights(f, cs, (0, 1, 2))
    assert set(w) == {0, 1, 2}
    base = 1.0 / 3.0
    # far from the mode the drive is untouched; at the mode it is re-panned
    far = np.argmin(np.abs(f - 300.0))
    near = np.argmin(np.abs(f - 45.0))
    assert all(abs(w[s][far] - base) < 0.02 for s in w), "must not re-pan the whole bass"
    assert max(abs(w[s][near] - base) for s in w) > 0.05, "should act at the mode"


def test_runtime_design_is_playable_and_surgical():
    """The design must produce usable filters: unity outside the bass, bounded boost,
    and measurably less excitation of the modes it claims to null."""
    from corrector.modenull import (coupling_vectors, design_mode_null_lf, plan_nulls)
    # ASYMMETRIC coupling: in a perfectly symmetric room a symmetric mono fold already
    # fails to excite an anti-phase mode, so there is nothing to demonstrate. Real rooms
    # are asymmetric, and measuring that asymmetry is what this stage is actually for.
    # T60 must exceed the audibility threshold at this frequency (~0.56 s at 58 Hz,
    # Fazenda et al. 2015) or shaping correctly declines to spend any budget on it.
    pos = _multiseat([(58.0, 1.10, {0: +0.42, 1: -0.24})], sources=(0, 1))
    modes = [M(58.0, 1.10)]
    d = design_mode_null_lf(pos, modes, FS, sources=(0, 1), f_xo=120.0, max_boost_db=6.0)
    assert d is not None and set(d.firs) == {0, 1}
    assert d.report["achieved_db"], "the admitted mode's achieved attenuation is reported"
    assert d.report["advice"], "placement advice accompanies the design"
    nfft = 1 << 15
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    for fir in d.firs.values():
        H = 20 * np.log10(np.abs(np.fft.rfft(fir, nfft)) + 1e-12)
        above = (ff >= 500) & (ff <= 15000)
        assert np.abs(H[above]).max() < 0.5, "must not touch anything above the crossover"
        assert H[(ff >= 20) & (ff <= 200)].max() < 6.6, "boost budget must be respected"
    # excitation of the nulled mode is reduced versus a naive mono fold
    cs = plan_nulls(coupling_vectors(pos, modes, FS, sources=(0, 1)))
    c = np.asarray(cs[0].c, complex)
    c = c / np.linalg.norm(c)
    k = np.argmin(np.abs(ff - 58.0))
    q = np.array([np.fft.rfft(d.firs[s], nfft)[k] / 2 for s in (0, 1)])
    reduction = 20 * np.log10(abs(complex(c @ q)) / abs(complex(c @ np.array([0.5, 0.5]))))
    assert reduction < -3.0, f"should reduce modal excitation, got {reduction:+.1f} dB"
    assert d.latency_samples > 0 and d.effort_db == d.effort_db


def test_does_not_pretend_to_fix_an_unnullable_mode():
    """An in-phase mode's null direction is differential, which delivers nothing to a
    centre seat — two sources cannot both null it and serve the listener. The stage
    must either decline outright or leave it essentially untouched; what it must never
    do is claim a null it did not achieve."""
    from corrector.modenull import (coupling_vectors, design_mode_null_lf, plan_nulls)
    pos = _multiseat([(80.0, 1.10, {0: +0.40, 1: +0.40})], sources=(0, 1))
    modes = [M(80.0, 1.10)]
    d = design_mode_null_lf(pos, modes, FS, sources=(0, 1), f_xo=120.0)
    if d is None:
        return                                  # declined: the cleanest outcome
    cs = plan_nulls(coupling_vectors(pos, modes, FS, sources=(0, 1)))
    c = np.asarray(cs[0].c, complex)
    c = c / np.linalg.norm(c)
    nfft = 1 << 15
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    k = np.argmin(np.abs(ff - 80.0))
    q = np.array([np.fft.rfft(d.firs[s], nfft)[k] / 2 for s in (0, 1)])
    naive = abs(complex(c @ np.array([0.5, 0.5])))
    got = abs(complex(c @ q))
    if naive > 1e-9:
        assert got / naive > 0.5, (
            "must not report a deep null for an in-phase mode with only two sources")
    # and whatever it did must stay inside the budget
    for fir in d.firs.values():
        H = 20 * np.log10(np.abs(np.fft.rfft(fir, nfft)) + 1e-12)
        assert H[ff <= 240].max() < 6.6


# ---- modal-amplitude shaping + placement advice ------------------------------

def test_alignment_decides_what_a_stereo_pair_can_cancel():
    """The geometric criterion: a mode driven by exactly the component the seat needs
    cannot be cancelled by any drive vector, however the arithmetic is arranged."""
    from corrector.modenull import common_mode_alignment
    assert common_mode_alignment(np.array([1 + 0j, 1 + 0j])) > 0.99, "in-phase: hopeless"
    assert common_mode_alignment(np.array([1 + 0j, -1 + 0j])) < 0.01, "anti-phase: free"
    # and a partial null must not be reported as nullable just because it dents the mode
    from corrector.modenull import coupling_vectors, plan_nulls
    inphase = _multiseat([(78.0, 0.9, {0: +0.35, 1: +0.35})], sources=(0, 1))
    sc = plan_nulls(coupling_vectors(inphase, [M(78.0, 0.9)], FS, sources=(0, 1)))[0]
    assert sc.alignment > 0.9 and not sc.nullable


def test_audibility_ranks_by_decay_over_threshold_and_level():
    """Effort should go to modes that ring audibly long, not merely loud ones."""
    from corrector.modenull import audibility
    # 63 Hz threshold is ~0.51 s (Fazenda et al. 2015)
    assert audibility(63.0, 1.10, 0.0) > 0.9, "ringing 2x the threshold: act"
    assert audibility(63.0, 0.30, 0.0) == 0.0, "decays below threshold: nothing to gain"
    # a quiet mode is worth less than a loud one at equal decay
    assert audibility(63.0, 1.10, -20.0) < audibility(63.0, 1.10, 0.0)


def test_shaping_spends_the_budget_on_the_audible_mode():
    """Modal-amplitude shaping: partial attenuation allocated by audibility, with the
    seat target met and the effort ceiling respected."""
    from corrector.modenull import (coupling_vectors, plan_nulls, plan_shaping,
                                    shape_drive)
    specs = [(48.0, 1.20, {0: +0.40, 1: -0.22}),      # long ring, cancellable
             (78.0, 0.95, {0: +0.35, 1: +0.35}),      # long ring, NOT cancellable
             (140.0, 0.20, {0: +0.02, 1: -0.01})]     # fast decay, inaudible
    modes = [M(48.0, 1.20), M(78.0, 0.95), M(140.0, 0.20)]
    cs = plan_shaping(plan_nulls(coupling_vectors(_multiseat(specs, sources=(0, 1)),
                                                 modes, FS, sources=(0, 1))),
                      modes, max_atten_db=12.0)
    by = {round(c.f_hz): c for c in cs}
    assert by[140].atten_db == 0.0, "an inaudible mode must not consume budget"
    assert by[78].audibility > by[48].audibility * 0.8, "both long modes rank high"
    f = np.geomspace(25, 200, 240)
    h = np.ones((2, f.size), dtype=complex)
    q, eff, admitted, achieved = shape_drive(h, cs, f, (0, 1), max_effort_db=10.0)
    assert 48.0 in achieved and achieved[48.0] < -6.0, (
        f"the cancellable audible mode should be attenuated: {achieved}")
    assert float(np.max(eff)) <= 10.5, "effort ceiling must hold"
    # the seat constraint still holds everywhere
    for k in range(0, f.size, 40):
        assert abs(complex(h[:, k] @ q[:, k]) - 1.0) < 1e-6


def test_placement_advice_is_actionable_and_honest():
    from corrector.modenull import (coupling_vectors, placement_advice, plan_nulls,
                                    plan_shaping)
    specs = [(48.0, 1.20, {0: +0.40, 1: -0.22}),
             (78.0, 0.95, {0: +0.35, 1: +0.35}),
             (140.0, 0.20, {0: +0.02, 1: -0.01})]
    modes = [M(48.0, 1.20), M(78.0, 0.95), M(140.0, 0.20)]
    cs = plan_shaping(plan_nulls(coupling_vectors(_multiseat(specs, sources=(0, 1)),
                                                 modes, FS, sources=(0, 1))), modes)
    adv = {round(a["f_hz"]): a for a in placement_advice(cs, (0, 1),
                                                        labels=("left", "right"))}
    assert "subwoofer" in adv[78]["advice"], (
        "an in-phase mode should be reported as needing placement change or a sub")
    assert adv[48]["nullable"] and "cancelled electrically" in adv[48]["advice"]
    assert "nothing to do" in adv[140]["advice"], "inaudible mode needs no advice"
    for a in adv.values():
        assert a["confidence"] in ("ok", "low")


def test_the_null_is_backed_off_until_it_stops_costing_bass():
    """Nulling a mode attenuates its OUTPUT, and below ~50 Hz in a small room the modes
    very largely ARE the bass.

    The seat target is the smoothed naive response precisely so this stage "does not change
    level or tonal balance" -- but that was a claim about the design and was never checked
    against what the drive achieves. Measured in a real room it was wrong by 11 dB at 36 Hz:
    mode nulling had removed most of the deep bass, which is why the same speakers under
    Dirac had "substantially more bass on the very low frequencies".

    So the drive is scaled back as a whole until the worst SMOOTHED level it costs below the
    crossover fits a budget. Smoothed, because at a mode's own peak the response is the mode
    and pulling it down is the entire point -- charging the stage for that would forbid it
    from working at all.
    """
    from corrector.modenull import design_mode_null_lf
    pos = _multiseat([(58.0, 1.10, {0: +0.42, 1: -0.24})], sources=(0, 1))
    modes = [M(58.0, 1.10)]

    generous = design_mode_null_lf(pos, modes, FS, sources=(0, 1), f_xo=120.0,
                                   max_boost_db=6.0, max_level_cost_db=12.0)
    strict = design_mode_null_lf(pos, modes, FS, sources=(0, 1), f_xo=120.0,
                                 max_boost_db=6.0, max_level_cost_db=0.5)
    assert generous is not None and strict is not None

    # The cost is MEASURED and reported, so a design can be judged on what it takes away
    # as well as on what it fixes. Nothing reported this before; the only detector was a
    # listener comparing against another product.
    for d in (generous, strict):
        assert hasattr(d, "level_cost_db") and d.report.get("level_cost_db") is not None
        assert d.level_cost_db <= 12.01

    # A tighter budget must actually bind: the same room, backed off harder.
    assert strict.level_scale <= generous.level_scale
    assert strict.level_cost_db <= max(generous.level_cost_db, 0.5) + 1e-6
    # ...and backing off is a scale on the drive, not a different drive: unity outside the
    # bass still holds, or the stage would be reaching past the crossover to buy headroom.
    nfft = 1 << 15
    ff = np.fft.rfftfreq(nfft, 1.0 / FS)
    for fir in strict.firs.values():
        H = 20 * np.log10(np.abs(np.fft.rfft(fir, nfft)) + 1e-12)
        assert np.abs(H[(ff >= 500) & (ff <= 15000)]).max() < 0.5


def test_a_mode_is_nulled_or_shaped_but_not_both():
    """The two low-frequency stages must not both act on the same mode.

    Nulling removes a mode's EXCITATION; decay shaping damps the resonance. They are different
    tools for the same symptom, and until now both received the whole mode list -- so a mode
    could be nulled and shaped, two corrections for one problem, each unaware of the other and
    the level cost of the pair landing on the bass.

    The split follows the feasibility the null already computes: it reports which modes it
    admitted, and everything else belongs to the shaping stage. Below ~50 Hz in a small room the
    null usually declines, because the mode dominates the seat pressure for every source at once
    -- and shaping the decay while leaving the level alone is the right answer there.
    """
    from corrector.modenull import design_mode_null_lf
    pos = _multiseat([(58.0, 1.10, {0: +0.42, 1: -0.24})], sources=(0, 1))
    modes = [M(58.0, 1.10)]
    d = design_mode_null_lf(pos, modes, FS, sources=(0, 1), f_xo=120.0, max_boost_db=6.0)
    assert d is not None

    # What it took on is reported as data, not prose -- the shaping stage has to act on it.
    assert d.report.get("admitted_hz"), "the null must say which modes it handled"
    assert tuple(d.admitted_hz) == tuple(d.report["admitted_hz"])
    assert any(abs(f - 58.0) < 1.0 for f in d.admitted_hz), d.admitted_hz

    # ...and that is exactly what the design excludes from the decay shaping.
    from corrector.modal import Mode, cap_sections
    taken = set(d.admitted_hz)
    all_modes = [Mode(f_hz=58.0, t60_s=1.10, t60_target_s=0.6, q=20.0,
                      consistent=True, channels={0, 1}),
                 Mode(f_hz=112.0, t60_s=0.70, t60_target_s=0.4, q=15.0,
                      consistent=True, channels={0, 1})]
    for_cap = [m for m in all_modes if round(float(m.f_hz), 1) not in taken]
    assert [round(m.f_hz, 1) for m in for_cap] == [112.0], (
        "the nulled mode must not also be shaped")
    assert len(cap_sections(for_cap, 0, FS)) == 1
