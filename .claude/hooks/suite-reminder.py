#!/usr/bin/env python3
"""Stop: say whether the code that changed has had the suite run over it.

Non-blocking by design. The todo guard already blocks; a second blocking hook would make the
session impossible to end for two independent reasons, and this one has a weaker claim -- it can
see WHAT changed but not whether the change was verified, so it can only remind.

The claim it is guarding against is the one this whole branch is about: "the suite is green" said
about a suite that was never run over the change. Until 2026-08-29 the canonical runner executed
441 of 766 tests while printing PASS, and nobody noticed for weeks because nothing ever compared
what changed against what ran.

Exits 0 on anything unexpected. An instrument must not become the fault, and that goes double on
the stop path.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Directories whose changes the suite has something to say about. `docs/` and `.claude/` are
#: excluded deliberately -- reminding about a test run after a documentation edit is noise, and
#: noise is how a reminder becomes something people stop reading.
CODE = ("src/", "tests/", "linux/", "scripts/", "install.py", "run_tests.py", "pyproject.toml")


def main() -> int:
    try:
        json.load(sys.stdin)
    except Exception:
        pass
    try:
        r = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return 0
    if r.returncode != 0:
        return 0

    changed = []
    for line in r.stdout.splitlines():
        path = line[3:].strip().strip('"')
        if " -> " in path:                       # a rename; the destination is what matters
            path = path.split(" -> ", 1)[1]
        if path.startswith(CODE):
            changed.append(path)
    if not changed:
        return 0

    shown = ", ".join(sorted(changed)[:4]) + (" ..." if len(changed) > 4 else "")
    print(json.dumps({"systemMessage":
                      f"{len(changed)} uncommitted change(s) under code: {shown}. "
                      f"Run `python run_tests.py` before calling anything done -- and a guard you "
                      f"have not watched fail is not a guard."}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
