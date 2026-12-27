#!/usr/bin/env python3
"""Run the whole test suite. A thin wrapper over pytest, and it must stay thin.

It was not always thin, and that is the point of this docstring.

Each test file used to be a plain script with its own `if __name__ == "__main__":` block, and
this runner executed the files as scripts. Two things were wrong with that, both silent:

* **A file with no `__main__` block ran nothing and reported success.** A pytest-style file --
  fixtures, `parametrize`, `monkeypatch` -- defines its tests, falls off the end and exits 0.
  Twelve files were in that state, including every file AGENTS.md holds up as the model for
  chain-level testing: test_source_profiles, test_align, test_tee, test_plan, test_arbiter,
  test_tune.
* **A `__main__` block was a hand-maintained call list, and it drifted.** test_routing_view.py
  kept its block at line 952 of 1752, so the tests defined below it did not exist when it ran --
  every guard written for logical-vs-hardware channel assignment, for a wide card not overwriting
  the chosen layout, and for opening the Playback tab not engaging the engine.

Measured 2026-08-29 by tracing the actual calls: **325 of the 766 test functions in tests/ were
never invoked**, and the files holding them printed PASS. None of them were failing; there had
simply been no protection, which is the honest answer to "we have a ton of unit tests and keep
shipping routing bugs". All 799 tests pytest collects pass.

So the call lists are gone and this delegates. What it keeps is the environment setup, which is
not decoration:

* `PYTHONPATH` gets the repo root (cross-test helper imports, `from tests.test_design import
  make_room`) and `src/` (the package, which the src layout puts somewhere else). pyproject's
  `[tool.pytest.ini_options] pythonpath` covers a bare `pytest` too; this covers the subprocesses
  some tests spawn.
* `PYTHONUTF8=1`, because this repository's sources are UTF-8 and dozens of tests read them back
  with `open()`. On Windows the default text encoding is cp1252, and 8 of the 13 first-ever
  Windows CI failures were that one bug.

Arguments are passed straight through to pytest, so `run_tests.py tests/test_camilla.py` and
`run_tests.py -k routing -x` both work.
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))


def _parallel(argv: list[str]) -> list[str]:
    """`argv` with `-n auto --dist worksteal` added, when that is both possible and wanted.

    The suite is ~1460 tests of mostly independent DSP and the wall time is what decides whether it
    is run DURING a change or after one. Measured on a 10-core laptop, 2026-09-26: 30 s on four
    workers, 19.5 s on ten with xdist's default batching, 15.7 s with work stealing, 13.8 s once
    the two slowest tests stopped being serial floors. A single test is never split across
    workers, so the slowest one bounds the wall time however many there are -- which is why a long
    test that is really several independent cases should be parametrised.

    Three things it declines to do, each for a reason:

    * **Not when the caller already said `-n`.** `-n 0` is how you ask for the serial run, which is
      what you want when a failure might be an interaction between tests and you need the output in
      order.
    * **Not when `pytest-xdist` is absent.** It is in the `dev` extra, but an environment synced
      before it was added is a working environment and must not start erroring -- `-n` is a usage
      error to a pytest that has never heard of it, and a spurious failure against an unsynced env
      has cost time on this project before.
    * **Not when `-x` was asked for.** Stopping at the first failure means the caller wants the
      first failure, and with several workers in flight "first" is whichever one lost the race.

    Parallelism is safe here only because the suite is hermetic -- see `tests/conftest.py`. Each
    worker is its own process with its own scratch `CORRECTOR_HOME`, its own `gui_core.U`, and no
    name resolution. It was NOT safe before that, and if a future change puts shared mutable state
    back, this is one of the places that will start failing strangely.
    """
    if any(a == "-n" or a.startswith("-n") or a.startswith("--numprocesses") for a in argv):
        return argv
    if "-x" in argv or "--exitfirst" in argv:
        return argv
    try:
        import xdist                                     # noqa: F401
    except ImportError:
        return argv
    # `--dist worksteal`: an idle worker takes queued tests from a busy one. The default hands out
    # fixed batches, so a run of slow tests landing on one worker set the wall time while the rest
    # sat idle. Measured on a 10-core machine, three interleaved runs each:
    #     load       18.94  19.71  19.81 s
    #     worksteal  15.11  16.13  15.94 s     (the slowest worksteal beats the fastest load)
    return [*argv, "-n", "auto", "--dist", "worksteal"]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [ROOT, os.path.join(ROOT, "src"), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    env["PYTHONUTF8"] = "1"

    argv = _parallel(argv)
    try:
        r = subprocess.run([sys.executable, "-m", "pytest", *argv], cwd=ROOT, env=env)
    except FileNotFoundError:
        print("could not run pytest", file=sys.stderr)
        return 2
    if r.returncode == 4:
        # Usage error, which here almost always means pytest is not installed: the base env
        # does not carry it. Say so, rather than leaving a bare exit code -- diagnosing a
        # spurious failure against an unsynced env has cost time on this project before.
        print("\nif pytest is missing: uv sync --extra hw --extra gui --extra dev",
              file=sys.stderr)
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
