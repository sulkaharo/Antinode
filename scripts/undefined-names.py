#!/usr/bin/env python3
"""Report names a module uses but never binds -- the `NameError` that only fires on one branch.

    python3 scripts/undefined-names.py [path ...]        # default: the whole package

**Why this exists.** `_follow_programme_format` ended with `sorted(active)` from the day the
feature shipped, and `active` was not a name in that function. It raised on every successful
programme-format change; the caller wraps the call in `except Exception: pass`, so the re-route
happened and the appliance simply never said what it had switched to. Nothing in 1100 tests
exercised that branch, and reading the function does not show it -- `active` looks exactly like a
local you have already seen assigned, three lines up, under a different name.

It was found while splitting `remote.py`, by this scan, and then reproduced in one call.

**How, and why not a regex or a linter.** `symtable` is the compiler's own scope analysis: it
already knows which names a function binds (arguments, assignments, comprehension targets, `for`
and `with` and `except` targets, nested imports) and which it expects to find in the module or the
builtins. So this asks the same question the interpreter will ask at runtime, only without waiting
for the branch to be taken. A regex would have to reimplement scoping and would find the word
`active` in prose besides -- the mistake this repository has now paid for six times.

**What it cannot see**: a name bound only at runtime (`globals()[...]`), and a module that fails to
parse. Both are reported rather than skipped silently.
"""
from __future__ import annotations

import builtins
import glob
import os
import sys
import symtable

#: Names the interpreter injects that `symtable` reports as free. `__conditional_annotations__` is
#: emitted by 3.14 for `from __future__ import annotations`, and is not something a module binds.
INJECTED = {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
            "__builtins__", "__debug__", "__conditional_annotations__", "__annotate__"}


def undefined(path: str) -> list[str]:
    """Module-scope names this file uses and never binds, sorted. Empty is the healthy answer."""
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    top = symtable.symtable(src, path, "exec")
    known = ({s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported()}
             | set(dir(builtins)) | INJECTED)
    missing: set[str] = set()

    def walk(tbl):
        for s in tbl.get_symbols():
            # `is_global` here means "not local to this scope and not a closure cell" -- i.e. the
            # interpreter will look it up in the module, then in builtins, then raise.
            if s.is_global() and not s.is_assigned() and s.get_name() not in known:
                missing.add(s.get_name())
        for child in tbl.get_children():
            walk(child)

    walk(top)
    return sorted(missing)


def main(argv: list[str]) -> int:
    paths = argv[1:]
    if not paths:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = sorted(glob.glob(os.path.join(here, "src", "corrector", "*.py")))
    bad = 0
    for p in paths:
        try:
            names = undefined(p)
        except SyntaxError as e:
            print(f"{p}: does not parse: {e}")
            bad += 1
            continue
        if names:
            print(f"{os.path.relpath(p)}: {', '.join(names)}")
            bad += 1
    if not bad:
        print(f"{len(paths)} file(s): every name used is bound somewhere")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
