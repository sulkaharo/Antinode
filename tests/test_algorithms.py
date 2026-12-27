"""Registry + metric-suite scaffolding: the guardrails that let new algorithms be
tried without endangering the shipping correction."""

import numpy as np

from corrector import algorithms as A
from corrector import metrics as M
from corrector import targets
from corrector.design import design_channel
from tests.test_design import make_room

FS = 48_000


def test_stable_recipe_is_pinned():
    """The shipping recipe is an explicit pin. If this fails, someone changed what
    users get by default — that must be a deliberate, reviewed edit, not a side
    effect of registering a new variant."""
    assert A.RECIPE_STABLE.ids == [
        "inversion/kirkeby-unity@1",
        "pair_match/erb-symmetric@1",
        "refine/erb-bounded@1",
    ]
    assert not A.RECIPE_STABLE.experimental()
    assert A.for_device(A.RECIPE_STABLE) is A.RECIPE_STABLE
    # fingerprint is stable and short (stored alongside profiles)
    fp = A.RECIPE_STABLE.fingerprint()
    assert fp == A.RECIPE_STABLE.fingerprint() and len(fp) == 12


def test_registry_ids_are_immutable_and_discoverable():
    ids = [v.id for v in A.variants("inversion")]
    assert "inversion/kirkeby-unity@1" in ids and "inversion/kirkeby-zero@1" in ids
    # re-registering an existing id must fail: behaviour never changes under an id
    try:
        A.register("inversion", "kirkeby-unity", "1")(lambda *a: None)
        raise AssertionError("re-registering an existing id should raise")
    except ValueError:
        pass
    # unknown kinds and unknown ids fail loudly
    try:
        A.register("not_a_stage", "x", "1")(lambda *a: None)
        raise AssertionError("unknown kind should raise")
    except ValueError:
        pass
    try:
        A.get("inversion", "nope", "1")
        raise AssertionError("unknown variant should raise")
    except KeyError:
        pass


def test_experimental_recipe_refused_as_device_default():
    A.register("inversion", "_test_experimental", "1", experimental=True,
               doc="test-only")(lambda T, M, beta: (T * M + beta) / (M ** 2 + beta))
    r = A.Recipe(name="risky", stages=(A.StageSpec("inversion", "_test_experimental", "1"),))
    assert r.experimental()
    try:
        A.for_device(r)
        raise AssertionError("experimental recipe must be refused as a device default")
    except ValueError:
        pass


def test_inversion_variants_actually_differ_and_are_selectable():
    """The two registered inversions must be A/B-able through design_channel, and
    must differ where we know they differ: sub-bass below the speaker's rolloff."""
    # a speaker with a genuine LF rolloff (as an open baffle has) — that is the
    # region where regularising toward zero vs toward unity actually differ
    from scipy.signal import butter, sosfilt
    sos = butter(4, 55.0 / (FS / 2), btype="high", output="sos")
    lo_ir = np.r_[np.zeros(400), sosfilt(sos, make_room(60, 8, 95))]
    common = dict(taps=8192, max_boost_db=6.0, target_fn=targets.target_fn("Harman"))
    unity = design_channel([lo_ir], FS, inversion=("kirkeby-unity", "1"), **common)
    zero = design_channel([lo_ir], FS, inversion=("kirkeby-zero", "1"), **common)
    f = unity.freqs
    sub = (f >= 20) & (f <= 32)
    # toward-zero regularisation cuts the sub-bass; unity-biased leaves it alone
    du = float(np.mean((np.asarray(unity.predicted_db) - np.asarray(unity.measured_db))[sub]))
    dz = float(np.mean((np.asarray(zero.predicted_db) - np.asarray(zero.measured_db))[sub]))
    assert du > dz + 1.0, f"variants should differ in the sub-bass (unity {du:.1f}, zero {dz:.1f})"
    # default (no variant given) must match the pinned stable variant
    default = design_channel([lo_ir], FS, **common)
    assert np.allclose(default.fir, unity.fir, atol=1e-9)


def test_metric_suite_is_complete_and_commensurable():
    """Every variant is scored on the same full vector — no metric may be silently
    absent, because that is how a regression hides."""
    tfn = targets.target_fn("Harman")
    irs = [make_room(52 + 6 * k, 8, 92) for k in range(3)]
    corrs = {ch: design_channel(irs, FS, taps=8192, target_fn=tfn) for ch in (0, 1)}
    m = M.evaluate(corrs, tfn)
    for key in ("suite_version", "dev_target_db", "interaural_db", "interaural_worst_db",
                "peak_boost_db", "pre_ring_db", "excursion_effort",
                "seat_spread_db", "model_error_db"):
        assert key in m, f"metric suite missing {key}"
    assert m["dev_target_db"] > 0 and m["peak_boost_db"] == m["peak_boost_db"]
    # single-position honesty: seat spread is unknown, and must be None not 0
    assert m["seat_spread_db"] is None
    assert M.seat_spread_db([(corrs[0].freqs, corrs[0].predicted_db)]) != \
        M.seat_spread_db([(corrs[0].freqs, corrs[0].predicted_db)]), "1 position -> NaN"
    # with an 'achieved' measurement the non-self-referential metric appears
    achieved = {ch: (c.freqs, np.asarray(c.predicted_db, float) + 1.5)
                for ch, c in corrs.items()}
    m2 = M.evaluate(corrs, tfn, achieved=achieved)
    assert m2["model_error_db"] is not None and m2["model_error_db"] >= 0.0


def test_compare_flags_regressions_beyond_noise():
    base = {"dev_target_db": 3.0, "interaural_db": 0.5, "peak_boost_db": 5.0,
            "pre_ring_db": -40.0, "excursion_effort": 1.0, "interaural_worst_db": 1.0,
            "seat_spread_db": 2.0, "model_error_db": 1.0}
    # better flatness but much more boost: must be reported as a regression
    cand = dict(base, dev_target_db=2.0, peak_boost_db=9.0)
    r = M.compare(base, cand)
    assert "peak_boost_db" in r["regressions"]
    assert r["metrics"]["dev_target_db"]["delta"] == -1.0
    # within the noise band -> not a regression
    r2 = M.compare(base, dict(base, peak_boost_db=5.05))
    assert r2["regressions"] == []


def test_modal_stopping_criterion():
    """Modal damping needs a calibrated stopping point, not 'as much as possible'."""
    class Mode:
        def __init__(self, f, t):
            self.f_hz, self.t60_s = f, t
    rep = M.modal_decay_report([Mode(63, 0.80), Mode(125, 0.20), Mode(250, 0.10)])
    flags = {r["f_hz"]: r["audible"] for r in rep["modes"]}
    assert flags[63.0] is True, "0.80 s at 63 Hz is above the 0.51 s threshold"
    assert flags[125.0] is False and flags[250.0] is False
    assert rep["n_over_threshold"] == 1


def test_every_multi_variant_kind_is_actually_dispatched():
    """A registered stage that nothing dispatches is a feature the user cannot select.

    This is the check that was missing. `source_domain` was registered, documented and
    measured, and never referenced from the app at all; `refine` was offered by the
    algorithm picker while the worker called refine_from_measured directly, so choosing
    "off" still refined. Both looked complete from the registry's side.

    A kind counts as dispatched if some module outside algorithms.py resolves it by name.
    Kinds driven by a plain flag rather than the registry are listed explicitly, so the
    exemption is a decision on the record instead of a silent pass.
    """
    import os
    import re
    from corrector import algorithms as A

    # Driven by a dedicated control rather than get(); the variants exist so the recipe
    # can name what ran, not to be resolved at runtime.
    FLAG_DRIVEN = {
        "realization": "U.realization selects the design function",
        "pair_match": "U.pair_match toggles it; algo_sel picks the variant",
        "excess_phase": "design_channel takes excess_fdw_rule directly",
        "modal": "U.modal_enabled toggles corrector.modal; no variants registered",
    }
    # Look for the kind NAME as a quoted string anywhere in the package except the
    # registry itself. Deliberately broad: dispatch happens through get(), through an
    # aliased import (_get_algo), and through algo_sel lookups, and a regex tight enough
    # to enumerate those spellings is a regex that misses the next one -- which is exactly
    # how lf_multisource first read as unreachable when it is not.
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pkg = os.path.join(root, "src", "corrector")
    src_parts = []
    for name in sorted(os.listdir(pkg)):
        if not name.endswith(".py") or name == "algorithms.py":
            continue
        with open(os.path.join(pkg, name), encoding="utf-8") as fh:
            src_parts.append(fh.read())
    src = "\n".join(src_parts)

    missing = []
    for kind in sorted(A.KINDS):
        if kind in FLAG_DRIVEN:
            continue
        if len(A.variants(kind)) < 2:
            continue
        if not re.search(rf'"{kind}"', src):
            missing.append(kind)
    assert not missing, (f"registered but never dispatched: {missing} — either wire them "
                         f"up or add them to FLAG_DRIVEN with a reason")


def test_source_domain_and_refine_are_selectable_in_the_suite():
    """Both are now suite axes, so they can be A/B'd rather than merely existing. And
    source_domain must be dropped for the parallel realisations, which reach it by a
    different route, or the suite would report a false tie."""
    import corrector.gui_imgui as G
    axes = {k for k, _l, _v in G.suite_axes()}
    assert {"source_domain", "refine"} <= axes, sorted(axes)

    # defaults pinned to the shipping value, so the default run does not multiply
    d = G._suite_default_axes()
    assert d["source_domain"] == {"steady-state"}
    assert d["refine"] == {"erb-bounded"}

    G.U.suite_axes = {"realization": {"fir", "parallel"},
                      "source_domain": {"steady-state", "direct-field"}}
    perms = G._suite_permutations()
    par = [p for p in perms if p.get("realization") != "fir"]
    assert par and all("source_domain" not in p for p in par), par
    fir = [p for p in perms if p.get("realization") == "fir"]
    assert {p.get("source_domain") for p in fir} == {"steady-state", "direct-field"}
    G.U.suite_axes = {}
