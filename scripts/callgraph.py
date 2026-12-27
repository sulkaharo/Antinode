#!/usr/bin/env python3
"""The top-level call graph of a module, and its mutual recursion -- scope-aware.

    python3 scripts/callgraph.py src/corrector/gui_imgui.py

Written to decide where `remote.py` and `gui_imgui.py` could be cut, and kept because the naive
version of the same question gave the wrong answer twice, in writing:

* `docs/agent-todo.md` D6 recorded that `gui_imgui`'s graph-computation cluster is "mutually
  recursive with the workers", and ruled the split out on that basis. It is not: scope-aware, all
  four of those functions are leaves or call only each other.
* Re-deriving it the naive way reported a six-function cycle including `gui` and `run`. The edge
  into `run` was `run = t.running` -- a LOCAL variable in `_camilla_worker` shadowing the
  module-level function of that name.

The real cycle is three functions and 268 lines. **A split refused on a measurement that was never
scoped is a split refused for no reason**, which is a more expensive mistake than doing it badly.

`symtable` again, for the same reason as `undefined-names.py`: it is the compiler's own scope
analysis, so it already knows every name a function binds -- parameters, assignments,
comprehension targets, `for`/`with`/`except` targets, nested imports, and anything bound in a
nested def. A name in that set is not a call out of the function however much it looks like one.
"""
import ast, symtable, sys, collections

def graph(path):
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    tops = {n.name: n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    top_tbl = symtable.symtable(src, path, "exec")
    tbl_of = {}
    def index(tbl, prefix=""):
        for ch in tbl.get_children():
            tbl_of.setdefault(ch.get_name(), []).append(ch)
            index(ch)
    index(top_tbl)

    def bound_in(name):
        """Every name bound anywhere inside this top-level def (including nested scopes)."""
        out = set()
        def walk(t):
            for s in t.get_symbols():
                if s.is_assigned() or s.is_parameter() or s.is_imported():
                    out.add(s.get_name())
            for ch in t.get_children():
                walk(ch)
        for t in tbl_of.get(name, []):
            walk(t)
        return out

    edges = {}
    for name, node in tops.items():
        shadowed = bound_in(name)
        used = {x.id for x in ast.walk(node) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)}
        edges[name] = sorted((used & set(tops)) - {name} - shadowed)
    return tops, edges, src

def sccs(edges):
    sys.setrecursionlimit(20000)
    idx={};low={};st=[];on=set();out=[];c=[0]
    def sc(v):
        idx[v]=low[v]=c[0]; c[0]+=1; st.append(v); on.add(v)
        for w in edges[v]:
            if w not in idx: sc(w); low[v]=min(low[v],low[w])
            elif w in on: low[v]=min(low[v],idx[w])
        if low[v]==idx[v]:
            comp=[]
            while True:
                w=st.pop(); on.discard(w); comp.append(w)
                if w==v: break
            out.append(comp)
    for v in edges:
        if v not in idx: sc(v)
    return [c for c in out if len(c) > 1]

if __name__ == "__main__":
    path = sys.argv[1]
    tops, edges, src = graph(path)
    L = {k: v.end_lineno - v.lineno + 1 for k, v in tops.items()}
    print(f"{path}: {len(tops)} top-level defs, {len(src.splitlines())} lines")
    cyc = sccs(edges)
    if not cyc:
        print("no mutual recursion between top-level definitions")
    for comp in cyc:
        print(f"\ncluster of {len(comp)} ({sum(L[x] for x in comp)} lines):")
        for x in sorted(comp, key=lambda n: -L[n]):
            outs = [y for y in edges[x] if y in comp]
            print(f"   {L[x]:5d}L  {x:28s} -> {outs}")
