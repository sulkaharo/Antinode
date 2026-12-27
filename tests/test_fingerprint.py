"""Design-code fingerprinting and the automatic profile rebuild.

Why this exists: a profile stores *filters*, not the recipe for making them. Over one
working session the boost limiter gained a soft knee, the excess-phase window gained a
second rule, the tap budget stopped creeping and the SNR term stopped double-counting the
microphone calibration — and every profile saved before those changes still held the old
filters, with nothing in the app to say so.
"""
from __future__ import annotations

import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_ROOT, os.path.join(_ROOT, "src")]   # src layout

from corrector import fingerprint as F


def _hash_src(body: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "m.py")
        with open(p, "w") as fh:
            fh.write(body)
        return F.module_hash(p)


def test_prose_edits_do_not_invalidate_profiles():
    """Docstrings, comments and blank lines must not count as code changes. This project
    edits docstrings constantly; hashing file bytes would rebuild every profile on every
    commit and the signal would be worthless."""
    a = _hash_src('"""One."""\n\n\ndef f(x):\n    """Doc."""\n    return x + 1\n')
    b = _hash_src('"""Completely different prose, much longer."""\n'
                  'def f(x):\n'
                  '    """Rewritten docstring.\\n\\n    With more paragraphs.\\n    """\n'
                  '    # and a new comment\n'
                  '    return x + 1\n')
    assert a == b, "a docstring/comment edit changed the fingerprint"


def test_behaviour_changes_do_invalidate_profiles():
    """The case that matters: a constant that changes filter output."""
    a = _hash_src("def f(x, knee=3.0):\n    return x - knee\n")
    b = _hash_src("def f(x, knee=4.5):\n    return x - knee\n")
    assert a != b, "a changed default did not register"
    # ...and a renamed local, which changes nothing semantically, still registers. Being
    # wrong in this direction is the safe one: the cost is one rebuild from a measurement
    # that is still on disk.
    c = _hash_src("def f(x, knee=3.0):\n    k = knee\n    return x - k\n")
    assert c != a


def test_an_empty_body_after_stripping_stays_parseable():
    """A function that is nothing but a docstring becomes an empty body when stripped,
    which is not a legal AST. It must be padded, not silently corrupted."""
    h = _hash_src('def f():\n    """Only a docstring."""\n')
    assert h and h != "missing"


def test_missing_file_is_reported_not_crashed():
    assert F.module_hash(os.path.join(tempfile.gettempdir(), "nope-xyz.py")) == "missing"


def test_fingerprint_covers_the_design_modules_and_nothing_else():
    """Presentation, persistence and measurement code must NOT be in the hash. Including
    gui_imgui.py would rebuild every profile when a button label changed."""
    pkg = os.path.join(_ROOT, "src", "corrector")
    for name in F.DESIGN_MODULES:
        assert os.path.isfile(os.path.join(pkg, name)), f"listed but absent: {name}"
    for excluded in ("gui_imgui.py", "gui.py", "cli.py", "store.py", "export.py",
                     "camilla.py", "metrics.py", "diagnose.py", "desktop.py",
                     "plat.py", "plots.py", "sweep.py", "measure.py"):
        assert excluded not in F.DESIGN_MODULES, excluded
    # the design core itself must be covered, or the whole mechanism is decorative
    for essential in ("design.py", "parallel.py", "targets.py", "algorithms.py"):
        assert essential in F.DESIGN_MODULES, essential


def test_fingerprint_is_stable_and_cached():
    a = F.design_fingerprint()
    assert a == F.design_fingerprint()
    assert a == F.design_fingerprint(refresh=True), "re-reading from disk changed it"
    assert len(a) == 16 and all(c in "0123456789abcdef" for c in a)


def test_changed_since_names_the_module():
    now = F.per_module()
    assert F.changed_since(None) == []          # nothing stored -> nothing to claim
    assert F.changed_since(now) == []
    stale = {**now, "design.py": "0" * 16}
    assert F.changed_since(stale) == ["design.py"]
    two = {**now, "design.py": "0" * 16, "parallel.py": "0" * 16}
    assert F.changed_since(two) == ["design.py", "parallel.py"]


# ---- the GUI side: staleness and the settings round-trip --------------------


def test_stale_detection_handles_old_profiles_and_current_ones():
    import corrector.gui_imgui as G
    assert G._profile_stale({}) == ["unknown"], "a profile with no stamp is not 'fine'"
    assert G._profile_stale({"code": {"fingerprint": "x"}}) == ["unknown"]
    good = {"code": {"fingerprint": F.design_fingerprint(), "modules": F.per_module()}}
    assert G._profile_stale(good) == []
    moved = {"code": {"fingerprint": "stale",
                      "modules": {**F.per_module(), "design.py": "0" * 16}}}
    assert G._profile_stale(moved) == ["design.py"]


def test_design_settings_round_trip_and_store_the_target_by_name():
    """A rebuild must reproduce the profile's own settings; using whatever the UI happens
    to show would quietly produce a DIFFERENT correction under the profile's name. The
    target is stored by name because an index shifts if the target list is reordered."""
    import corrector.gui_imgui as G
    from corrector import targets

    G.U.max_boost, G.U.strength, G.U.realization = 9.0, 0.5, "parallel"
    G.U.excess_fdw, G.U.target_sel = "erb", 0
    G.U.algo_sel = {"source_domain": "direct-field"}
    saved = G._design_settings()
    assert saved["target"] in targets.names()
    assert saved["target"] == targets.names()[0]

    G.U.max_boost, G.U.strength, G.U.realization = 3.0, 1.0, "fir"
    G.U.excess_fdw, G.U.algo_sel = "cycles", {}
    G.U.target_sel = len(targets.names()) - 1

    assert G._restore_design_settings({"design": saved}) is True
    assert (G.U.max_boost, G.U.strength, G.U.realization) == (9.0, 0.5, "parallel")
    assert G.U.excess_fdw == "erb"
    assert G.U.algo_sel == {"source_domain": "direct-field"}
    assert G.U.target_sel == 0
    # nothing stored -> say so, so the caller can decline to rebuild rather than guess
    assert G._restore_design_settings({}) is False


def test_design_signature_is_derived_from_the_settings():
    """The two used to be one hand-written tuple each, so a new control had to be added
    twice and silently degraded staleness detection if you forgot."""
    import corrector.gui_imgui as G
    before = G._design_signature()
    G.U.max_boost = float(G.U.max_boost) + 1.0
    assert G._design_signature() != before, "a design setting did not reach the signature"
    for key in G.DESIGN_SETTING_KEYS:
        assert hasattr(G.U, key), key
