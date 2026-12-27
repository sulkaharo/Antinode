"""Helpers for the GUI source/AST tests, now that gui_imgui is split across gui_*.py modules.

A function that used to live in gui_imgui may now be in gui_core, gui_workers, a gui_feat_*
feature module, etc. These helpers look across the whole gui package so a source/AST check
finds the code wherever it moved -- and stays correct through further splitting.
"""
import ast
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def gui_files():
    return sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py")))


def gui_code(strip_comments=True):
    """Concatenated source of every gui module (comment-stripped by default), for `in` checks."""
    out = []
    for f in gui_files():
        for l in open(f, encoding="utf-8").read().splitlines():
            if strip_comments and l.strip().startswith("#"):
                continue
            out.append(l)
    return "\n".join(out)


def find_fn(name):
    """The ast.FunctionDef for `name`, wherever in the gui package it lives (or AssertionError)."""
    for f in gui_files():
        for n in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
            if isinstance(n, ast.FunctionDef) and n.name == name:
                return n
    raise AssertionError(f"{name} not found anywhere in the gui package")


def cross_module_unbound():
    """Every call, in any gui module, to a function defined in ANOTHER gui module that is
    neither imported nor otherwise in scope: a list of (module, caller, name, defining_module).

    This is the failure the split kept producing and the tests kept missing: a worker stayed
    in gui_imgui while a helper it calls by bare name (e.g. `_driver_ceiling`, `_filter_
    signature`) moved to a feature module, so the name is unbound at runtime -- but only on
    the code path that reaches it, which no unit test exercised. A whole design silently
    produced nothing. Import is only checked in the calling module, so a re-export via
    gui_imgui.__getattr__ does NOT hide a bare-name break (that resolves module attributes,
    not a function's own global lookups) -- exactly the gap this closes.
    """
    import builtins
    files = gui_files()
    defined_in = {}
    for f in files:
        for n in ast.parse(open(f, encoding="utf-8").read()).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined_in.setdefault(n.name, os.path.basename(f))
    out = []
    for f in files:
        base = os.path.basename(f)
        tree = ast.parse(open(f, encoding="utf-8").read())
        avail = set(dir(builtins))
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                avail.add(n.name)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    avail.add(a.asname or a.name.split(".")[0])
            elif isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        avail.add(t.id)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                avail.add(n.target.id)
        for fn in tree.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            local = set()
            for n in ast.walk(fn):
                if isinstance(n, ast.arg):
                    local.add(n.arg)
                elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    local.add(n.id)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    for a in n.names:
                        local.add(a.asname or a.name.split(".")[0])
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    local.add(n.name)
            for n in ast.walk(fn):
                if (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                        and n.id not in avail and n.id not in local
                        and n.id in defined_in and defined_in[n.id] != base):
                    out.append((base, fn.name, n.id, defined_in[n.id]))
    return out
