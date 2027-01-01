"""A fingerprint of the code that determines a correction filter.

The problem this solves: a saved profile stores *filters*, not the recipe for making
them. When the design code changes, those filters silently stop matching what the same
measurement would produce today — and nothing says so. Over one working session the boost
limiter gained a soft knee, the excess-phase window gained a second rule, the tap budget
stopped creeping, and the SNR term stopped double-counting the microphone calibration.
Every profile saved before those changes still held the old filters, and the app had no
way to know.

`algorithms.Recipe.fingerprint()` does not cover this. It hashes the *identity* of the
stages that ran, and its contract is that behaviour never changes under an existing id —
you register a new version instead. That contract is the right one and it was broken
repeatedly in practice, because a one-line fix inside `design.py` does not feel like a new
algorithm. So the recipe fingerprint answers "which stages ran", and this answers "was the
code the same", and both are needed.

What is hashed
--------------
The **abstract syntax tree** of each module that can change filter output, with
docstrings stripped. Not the file bytes: reformatting, comments and documentation edits
would otherwise invalidate every saved profile in the repository, and this project edits
docstrings constantly. Not the bytecode either, which varies with the interpreter version
and would make a profile look stale after a Python upgrade.

Modules are listed explicitly rather than discovered. A blanket hash of the package would
tie every profile to the GUI, the exporter and the test helpers, so a button-label change
would trigger a rebuild.

This is deliberately coarse in one direction: a genuine no-op refactor of `design.py` will
invalidate profiles. That is the safe direction to be wrong in — the cost is one
re-design from a measurement that is still on disk, and the alternative is silently
serving filters that no longer match the code.
"""
from __future__ import annotations

import ast
import hashlib
import os

#: Modules whose code determines the delivered filter. Adding a module here invalidates
#: every existing profile once, which is correct if it really does affect the filters.
#:
#: Deliberately EXCLUDED, because they cannot change what the filter is:
#:   gui_imgui, gui, cli, plots, monitor  — presentation
#:   store, export, camilla, remote       — persistence and playback plumbing
#:   metrics, diagnose                    — measurement of results, never inputs
#:   drivers, import_drivers              — a database; the numbers used are in the profile
#:   desktop, plat, plugins, sweep, measure — environment and capture, upstream of design
DESIGN_MODULES = (
    "algorithms.py",     # the pinned recipe and every registered stage
    "analyze.py",        # smoothing, min/excess-phase split, ERB
    "calibration.py",    # microphone compensation
    "design.py",         # the core per-channel design
    "directfield.py",    # the direct-field source domain
    "excursion.py",      # the driver-derived boost ceiling
    "lfalign.py",        # crossover alignment
    "modal.py",          # modal decay control
    "modenull.py",       # multi-source LF control
    "parallel.py",       # the fixed-pole realisation
    "psychoacoustics.py",  # audibility thresholds; sizes the excess-phase window
    "targets.py",        # target curves
)

_PKG = os.path.dirname(os.path.abspath(__file__))
_cache: dict[str, str] = {}


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    """Remove docstring expressions in place, so prose edits are not code changes."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef,
                                 ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            # Never leave a body empty — that is a SyntaxError shape and ast.dump would
            # be misleading about it.
            node.body = body[1:] or [ast.Pass()]
    return tree


def module_hash(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            src = fh.read()
    except OSError:
        return "missing"
    try:
        tree = _strip_docstrings(ast.parse(src))
        blob = ast.dump(tree, annotate_fields=True, include_attributes=False)
    except SyntaxError:
        blob = src.decode("utf-8", "replace")     # unparseable: fall back to the bytes
    return hashlib.blake2s(blob.encode(), digest_size=8).hexdigest()


def design_fingerprint(refresh: bool = False) -> str:
    """Short stable hash of every module that can change a filter.

    Cached, because it is consulted on every profile load and the AST parse of a dozen
    modules is not free. `refresh=True` re-reads from disk, which is what a developer
    editing the design wants mid-session.
    """
    if not refresh and "fp" in _cache:
        return _cache["fp"]
    h = hashlib.blake2s(digest_size=8)
    for name in DESIGN_MODULES:          # DESIGN_MODULES is ordered, so the hash is stable
        h.update(name.encode())
        h.update(module_hash(os.path.join(_PKG, name)).encode())
    _cache["fp"] = h.hexdigest()
    return _cache["fp"]


def per_module() -> dict[str, str]:
    """{module: hash} — for saying *what* changed, not merely that something did."""
    return {n: module_hash(os.path.join(_PKG, n)) for n in DESIGN_MODULES}


def changed_since(stored: dict | None) -> list[str]:
    """Which design modules differ from a stored per-module map. Empty if none, or if
    there is nothing stored to compare against."""
    if not stored:
        return []
    now = per_module()
    return sorted(n for n in DESIGN_MODULES if stored.get(n) != now.get(n))


def code_stamp() -> dict:
    """Fingerprint of the design code, stored with a profile."""
    return {"fingerprint": design_fingerprint(), "modules": per_module()}
