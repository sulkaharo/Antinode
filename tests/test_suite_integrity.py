"""The suite must actually run the tests it contains.

This file exists because for three weeks it did not, and nothing said so.

`run_tests.py` used to execute each test file as a script, and each file carried its own
`if __name__ == "__main__":` block naming the tests to call. Measured 2026-08-29 by running every
file that way under `sys.settrace` and recording which functions were entered: **441 of 766 test
functions ran. The other 325 did not, and their files printed PASS.**

Two mechanisms, and both are the same shape -- a runner whose coverage is a side effect of how a
file happens to be written:

* A pytest-style file (fixtures, `parametrize`, `monkeypatch`) has no `__main__` block at all, so
  running it as a script defines its tests, reaches the end, and exits 0. Twelve files were in that
  state, including every file AGENTS.md holds up as the model for chain-level testing.
* A `__main__` block that does exist only sees what is defined ABOVE it. `test_routing_view.py`
  kept its at line 952 of 1752, so the 28 guards below did not exist when it ran -- among them
  every guard written for logical-vs-hardware channel assignment, for a wide card not overwriting
  the chosen speaker layout, and for opening the Playback tab not engaging the engine.

None of the 325 were failing. There was simply no protection, which is why routing and correction
bugs kept reaching the user's living room through a green suite.

What makes that class so expensive is that it is invisible from the outside: the runner reports
success, so nobody looks. A test cannot catch its own absence, so these two are deliberately about
the SHAPE of the suite rather than about any behaviour in it.
"""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys

TESTS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS)


def _defined_tests() -> set:
    """(file, name) for every test function in tests/, whatever the file is called.

    Every .py, not just `test_*.py`: a file named `routing_matrix_tests.py` would be imported by
    nothing, collected by nothing, and would look exactly like a passing suite.
    """
    found = set()
    for name in sorted(os.listdir(TESTS)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(TESTS, name), encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=name)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name.startswith("test_"):
                found.add((name, node.name))
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                            and sub.name.startswith("test_"):
                        found.add((name, sub.name))
    return found


def _collected_tests() -> set:
    """(file, name) for everything pytest actually collects, parametrised ids folded together."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([ROOT, os.path.join(ROOT, "src"),
                                         env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    env["PYTHONUTF8"] = "1"
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q",
                        "-p", "no:cacheprovider", "tests"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, f"collection failed:\n{r.stdout[-4000:]}\n{r.stderr[-2000:]}"
    out = set()
    for line in r.stdout.splitlines():
        m = re.match(r"^tests[/\\]([\w.]+\.py)::(?:(\w+)::)?(\w+)", line.strip())
        if m:
            out.add((m.group(1), m.group(3)))
    assert out, f"parsed no node ids from pytest's output:\n{r.stdout[:2000]}"
    return out


def test_every_test_function_in_tests_is_collected():
    """Nothing in tests/ may be defined and then never run.

    The failure this catches is silent by construction, so it is asserted on the whole set rather
    than sampled: a file pytest cannot import, a file whose name does not match `test_*.py`, a
    class that is not `Test*`, a helper that quietly grew assertions nobody executes.
    """
    missing = sorted(_defined_tests() - _collected_tests())
    assert not missing, (
        f"{len(missing)} test function(s) are defined but never collected, which means they "
        "report neither pass nor fail: "
        + ", ".join(f"{f}::{n}" for f, n in missing[:20]))


def test_no_test_file_carries_its_own_dispatch_list():
    """A `__main__` block in a test file is how the 325 went missing. It must not come back.

    Not style: a block placed above later definitions cannot see them, and one that names its tests
    by hand drifts the moment somebody adds a test without adding a line. Either way the file keeps
    reporting success. pytest finds the tests; nothing in tests/ needs to name them.
    """
    guilty = []
    for name in sorted(os.listdir(TESTS)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(TESTS, name), encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=name)
        for node in tree.body:
            if isinstance(node, ast.If) and \
                    ast.unparse(node.test).replace(" ", "") == "__name__=='__main__'":
                guilty.append(f"{name}:{node.lineno}")
    assert not guilty, (
        "test files carry their own __main__ dispatch, which is how 325 tests stopped running "
        "while reporting PASS: " + ", ".join(guilty))


def test_the_runner_delegates_rather_than_executing_files_itself():
    """`run_tests.py` is what CI runs and what AGENTS.md points at; it must stay a pytest wrapper.

    Asserted on the source rather than on behaviour because the behaviour of the broken version was
    indistinguishable from the working one -- exit 0, one PASS line per file. That is precisely what
    made it survive three weeks.
    """
    with open(os.path.join(ROOT, "run_tests.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert '"-m", "pytest"' in src or "'-m', 'pytest'" in src, \
        "run_tests.py no longer invokes pytest; see this module's docstring for what that cost"


def test_ci_syncs_an_environment_that_can_actually_run_the_suite():
    """Every `uv sync` in CI must take the extra that carries pytest.

    Written from a live failure, 2026-08-29. Merging this work to main gave the Windows job its
    first ever run of several test files, and 15 of 51 failed: `ModuleNotFoundError: No module
    named 'pytest'`. Only four of the fifteen mention pytest at all -- the other eleven import a
    helper from `tests/test_design.py`, which does, so one absent module took down a third of the
    suite through a transitive import.

    The environment was reproduced locally (`uv sync --extra hw --extra gui --extra build` into a
    scratch venv, then main's runner) and reproduced the same fifteen files in the same order, so
    this is the mechanism and not a Windows accident.

    What makes it worth a guard rather than a fix: the suite runs green on a developer machine,
    whose venv has pytest, and fails only in CI. That is the same shape as the bug this whole file
    exists for -- a runner whose coverage depends on something other than the tests.
    """
    import glob
    wf = glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml"))
    assert wf, "no workflows found; this guard is asserting nothing"
    for path in wf:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        for line in text.splitlines():
            if "uv sync" in line:
                assert "--extra dev" in line, (
                    f"{os.path.basename(path)} syncs an environment without pytest, so "
                    f"run_tests.py cannot run there: {line.strip()!r}")

    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as fh:
        proj = fh.read()
    assert re.search(r"^dev = \[[^\]]*pytest", proj, re.M), \
        "the dev extra no longer carries pytest, so --extra dev buys CI nothing"


def test_the_render_tests_isolation_helper_actually_isolates():
    """`_isolated_home()` must really redirect CORRECTOR_HOME, not merely promise to.

    It promised to for weeks and did not: the body made a `TemporaryDirectory` and never set the
    variable, so ~40 render tests read the developer's own ~/.corrector and `store._dir()` could
    create directories inside it. Two harms. Those tests were machine-dependent -- they exercised
    whichever profiles happened to be on one laptop, so a green run said nothing about any other
    machine. And a helper written to protect the real config could write to it.

    Guarded here rather than in the render file because it is a property of the SUITE, like the
    rest of this module: nothing inside a render test can notice that its isolation is fake.
    """
    from corrector import store
    from tests.test_routing_view import _isolated_home

    ambient = store.home()
    with _isolated_home(["Seeded"]) as tmp:
        assert store.home() == tmp, "CORRECTOR_HOME was not redirected"
        assert store.home() != ambient, "the helper handed back the developer's real home"
        assert store.list_profiles() == ["Seeded"], \
            "seeding is part of the contract: several render paths gate whole blocks on the " \
            "profile list, and an empty home makes them draw nothing and pass for the wrong reason"
    assert store.home() == ambient, "the helper did not put CORRECTOR_HOME back"
