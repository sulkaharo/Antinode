"""GUI tests: the imgui front-end (no extra deps) plus a legacy web-GUI smoke test.

Only the web-GUI smoke test needs the optional `web` extra (matplotlib, pywebview); it
imports `gui` lazily and skips itself when the extra is absent. The imgui tests -- the bulk
of this file, and the ones that guard the gui_imgui split -- must NOT be gated on that, or a
standard hw,gui install runs none of them. That gate is exactly why the split's unbound-name
breaks shipped: the tests that would catch them were being skipped wholesale.
"""

import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

FS = 48_000
PORT = 8799


def _seed_state():
    from corrector import gui
    from tests.test_design import make_room
    gui.S.fs = FS
    gui.S.n_channels = 2
    gui.S.groups = [[0], [1], [0, 1]]
    gui.S.positions = []
    gui.S.corrections = {}
    for pos in range(2):
        irs = {0: make_room(59 + pos, 8, 120),
               1: make_room(61 + pos, 9, 120),
               2: make_room(60 + pos, 8, 120)}
        gui.S.positions.append(irs)


def _get(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=10) as r:
        return r.status, r.headers.get("Content-Type"), r.read()


def test_gui_endpoints():
    try:
        from corrector import gui
    except ModuleNotFoundError as exc:
        print(f"skip test_gui_endpoints: web extra not installed (no module {exc.name})")
        return
    _seed_state()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), gui.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        code, ctype, body = _get("/")
        assert code == 200 and "text/html" in ctype and b"corrector" in body

        code, ctype, body = _get("/api/status")
        assert code == 200 and b"positions" in body

        # response plot from the seeded measurements
        code, ctype, body = _get("/api/plot/response.png")
        assert code == 200 and ctype == "image/png" and len(body) > 1000

        # design, then correction + impulse plots
        info = gui.do_design()
        assert "L" in info and "R" in info
        for path in ("/api/plot/correction.png?ch=0", "/api/plot/impulse.png?ch=0"):
            code, ctype, body = _get(path)
            assert code == 200 and ctype == "image/png" and len(body) > 1000
    finally:
        srv.shutdown()
    print("GUI endpoints OK")


def test_profile_picker_never_shows_a_blank_selection():
    """imgui.combo renders BLANK at index -1, and the Playback picker was left there by
    every state that is loadable but absent from the saved list -- so it went blank
    precisely when something WAS active. Reported after saving a new profile.
    """
    from corrector.gui_imgui import _profile_picker
    AS = "~session"

    # a saved profile is selected normally
    items, cur, adopt = _profile_picker(["A", "B"], "B", False, True, AS)
    assert (items, cur, adopt) == (["A", "B"], 1, None)

    # the on-the-fly autosave profile is filtered out of the saved list, so it needs its
    # own entry rather than index -1
    items, cur, adopt = _profile_picker(["A"], AS, True, True, AS)
    assert cur == 0 and "on-the-fly" in items[0] and adopt is None
    assert items[1:] == ["A"]

    # an unsaved fresh design likewise, and it must NOT be replaced by an autoload
    items, cur, adopt = _profile_picker(["A"], "", True, False, AS)
    assert cur == 0 and "current design" in items[0]
    assert adopt is None, "an unsaved design must never be silently swapped out"

    # a profile that was deleted while active still says what it was
    items, cur, adopt = _profile_picker(["A"], "gone", False, True, AS)
    assert cur == 0 and items[0] == "gone (missing)"

    # nothing loaded, nothing designed: adopt the first so the control shows what
    # playback would actually use
    items, cur, adopt = _profile_picker(["A", "B"], "", False, False, AS)
    assert adopt == "A", adopt
    # ...and only once, so a failed load cannot loop
    items, cur, adopt = _profile_picker(["A", "B"], "", False, True, AS)
    assert adopt is None

    # no profiles at all: nothing to adopt, nothing to show
    items, cur, adopt = _profile_picker([], "", False, False, AS)
    assert items == [] and cur == -1 and adopt is None


def test_profile_picker_index_maps_back_past_the_pseudo_entry():
    """The pseudo-entry shifts every real name by one; getting the offset wrong loads the
    neighbouring profile."""
    from corrector.gui_imgui import _profile_picker
    names = ["A", "B", "C"]
    items, cur, _ = _profile_picker(names, "~session", False, True, "~session")
    off = len(items) - len(names)
    assert off == 1
    for sel, want in ((1, "A"), (2, "B"), (3, "C")):
        assert names[sel - off] == want


def test_correct_tab_puts_the_action_after_its_inputs_and_save_beside_it():
    """Reported: "the button to create a correction is at the top and saving is at the
    bottom, which feels counterintuitive". It was -- Design correction rendered at position
    3 of 18 groups, above Strength, Max Boost, Filter type and everything else that feeds
    it, with Save ~190 lines below. Pin the order so appending a control cannot undo this.
    """
    import inspect
    from corrector import gui_imgui as G

    src = inspect.getsource(G._tab_correct)
    left = src[src.index('begin_child("c_left"'):src.index('begin_child("c_right"')]

    def at(needle):
        assert needle in left, f"missing from the Correct tab: {needle}"
        return left.index(needle)

    target = at("_correct_source_and_target")
    maxboost = at('"##maxboost"')
    design = at('"Design correction"')
    save = at("_correct_save")
    folds = at('_fold(imgui, C, "Filter type & latency"')

    assert target < maxboost < design, "the action must come after the inputs it uses"
    assert design < save, "Save must follow Design, not precede it"
    assert save - design < 400, "Design and Save must stay adjacent in the source"
    assert folds > save, "optional settings belong below the primary action"

    # every fold must be closed by default -- that is the point of folding them
    assert "set_next_item_open" not in left, "a fold is being forced open"
    for label in ("Filter type & latency", "Correction strength", "Room decay & bass",
                  "Speaker limits", "Algorithms (advanced)"):
        assert f'"{label}"' in left, label


def test_channel_selector_lives_with_the_graphs_it_controls():
    """It picks which channel's GRAPHS you see. Among the design controls it read as
    something that changed the correction. The graph column is now a shared function
    (Profiles renders it too), so the selector travels with it."""
    import inspect
    from corrector import gui_imgui as G
    graphs = inspect.getsource(G._correction_graphs)
    tab = inspect.getsource(G._tab_correct)
    left = tab[tab.index('begin_child("c_left"'):tab.index('begin_child("c_right"')]
    assert '"CHANNEL"' in graphs
    assert '"CHANNEL"' not in left


def test_profiles_shows_the_same_graphs_as_correct_for_a_loaded_profile():
    """Reported: "the profiles view should also show all the correction graphs shown in
    the Correct view". Both views render the same function, so they cannot diverge."""
    import inspect
    from corrector import gui_imgui as G
    assert "_correction_graphs" in inspect.getsource(G._tab_correct)
    assert "_correction_graphs" in inspect.getsource(G._tab_profiles)
    # and the reconstruction that makes it possible runs on profile load
    assert "_populate_graphs" in inspect.getsource(G._load_profile_worker)
    src = inspect.getsource(G._populate_graphs)
    for what in ("excess_phase_report", "group_delay_ms", "csd", "_etc"):
        assert what in src, what


def test_profile_metadata_records_what_the_view_displays():
    """Two reported bugs, same shape: the Profiles view read meta keys that no save site
    ever wrote, so every profile showed "(pre-registry profile)" and "(not recorded)"."""
    import inspect
    from corrector import gui_imgui as G
    view = inspect.getsource(G._tab_profiles)
    # every meta key the detail table reads must be written somewhere
    written = "".join(inspect.getsource(f) for f in
                      (G._save_profile_worker, G._save_autosave_profile,
                       G._lab_save_worker, G._recipe_summary, G._source_ref))
    for key in ("recipe", "source", "target", "loudness"):
        assert f'"{key}"' in view, f"view does not read {key}"
        assert f'"{key}"' in written, f'nothing writes meta["{key}"]'
    # a live capture must still record a usable source, and a verifiable one
    ref = inspect.getsource(G._source_ref)
    assert "_AUTOSAVE" in ref, "a live capture needs a recorded source"
    assert "source_fingerprint" in ref, "the session slot is overwritten; verify it"
    assert "source_fingerprint" in inspect.getsource(G._rebuild_worker), \
        "the rebuild must refuse when the measurement has changed"


def test_lab_build_button_is_outside_the_scrolling_panel():
    """Reported: the generate button should not be part of the scrolling panel. It sat at
    the bottom of a long list of axes, so the primary action scrolled out of view."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._tab_suite)
    build = src.index("buildall")
    child = src.index('begin_child("s_left"')
    assert build < child, "the Build button must render before the scrolling child"


def test_lab_axes_say_that_they_multiply():
    """Reported: the picker grouping made it unclear what is grouped and how permutations
    arise. Each axis is now its own bordered box, and the multiplication is stated."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._tab_suite)
    assert "MULTIPLY" in src, "the view must say the axes multiply"
    assert 'begin_table(f"##ax{key}"' in src, "each axis needs its own visible group"


def test_max_boost_is_not_duplicated_across_panels():
    """It moved next to the Design button; leaving the original in the strength fold would
    render two sliders with the same imgui id, which collide."""
    import inspect
    from corrector import gui_imgui as G
    whole = "".join(inspect.getsource(f) for f in
                    (G._tab_correct, G._correct_strength, G._correct_filter_type,
                     G._correct_source_and_target, G._correct_room_and_bass,
                     G._correct_advanced, G._correct_save))
    assert whole.count('"##maxboost"') == 1, whole.count('"##maxboost"')


def test_lab_builds_on_demand_and_persists_only_on_request():
    """The Lab replaced a run-everything suite that wrote a "suite: ..." profile to disk
    for every combination whether you wanted it or not. Building must be per-row, cached,
    and must not touch the store until Save is pressed."""
    import inspect
    from corrector import gui_imgui as G

    for fn in ("_lab_key", "_lab_build", "_lab_build_worker", "_lab_play_worker",
               "_lab_save_worker", "_lab_table"):
        assert hasattr(G, fn), fn
    # the old all-at-once worker and its text table are gone, not merely bypassed
    for gone in ("_suite_worker", "_suite_results_table"):
        assert not hasattr(G, gone), f"{gone} is superseded and should be removed"
    for gone in ("suite_save", "suite_results", "suite_sort"):
        assert not hasattr(G.U, gone), f"U.{gone} is dead state"

    # only the save worker may write a profile
    assert "save_profile" in inspect.getsource(G._lab_save_worker)
    for fn in (G._lab_build, G._lab_build_worker, G._lab_play_worker):
        assert "save_profile" not in inspect.getsource(fn), \
            f"{fn.__name__} must not persist anything"

    # building is keyed by combination and skips what is cached
    src = inspect.getsource(G._lab_build_worker)
    assert "_lab_key(p) not in U.lab" in src, "build must skip cached candidates"


def test_lab_play_engages_without_saving_and_restores_the_settings():
    """Auditioning a candidate has to use that candidate's own design settings, or the UI
    would describe a different correction than the one you are hearing."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._lab_play_worker)
    assert "_restore_design_settings" in src
    assert '_camilla_worker("corrected")' in src
    assert 'U.active_profile = ""' in src, "a candidate is not a saved profile"


def test_folds_that_shape_the_filter_open_by_default():
    """Filter type and correction strength are the second and third things anyone changes
    after the target; the rest stay closed so the panel opens short."""
    import inspect
    from corrector import gui_imgui as G
    left = inspect.getsource(G._tab_correct)
    left = left[left.index('begin_child("c_left"'):left.index('begin_child("c_right"')]
    for label in ("Filter type & latency", "Correction strength"):
        i = left.index(f'"{label}"')
        seg = left[i:i + 260]
        assert "default_open=True" in seg, f"{label} should open by default"
    for label in ("Room decay & bass", "Speaker limits", "Algorithms (advanced)"):
        i = left.index(f'"{label}"')
        assert "default_open" not in left[i:i + 200], f"{label} should stay closed"


def test_columns_reserve_their_scrollbar():
    """A fixed-width child loses width to a scrollbar the moment its content overflows, so
    every control reflowed when a fold was opened. Ask for the scrollbar up front."""
    import inspect
    from corrector import gui_imgui as G
    for fn in (G._tab_correct, G._tab_suite):
        src = inspect.getsource(fn)
        if "begin_child" not in src:
            continue
        assert "always_vertical_scrollbar" in src, fn.__name__


def test_tab_bar_fits_the_default_window():
    """Six tabs at 176 px came to 1056 plus padding against a 1120-wide default window, so
    the whole app scrolled sideways before anything was opened."""
    import inspect
    import re
    from corrector import gui_imgui as G
    tw = float(re.search(r"tw, th = ([\d.]+)", inspect.getsource(G._tabs)).group(1))
    # The tab table moved from _tabs to _tab_defs in the split; each entry names one _icon_.
    n_tabs = inspect.getsource(G._tab_defs).count("_icon_")
    assert n_tabs >= 5, n_tabs
    run = inspect.getsource(G.run)
    w = float(re.search(r"window_size=\((\d+),", run).group(1))
    assert n_tabs * tw + (n_tabs - 1) * 8 + 32 < w, (n_tabs, tw, w)


def test_lab_can_compare_target_curves():
    """Reported: why can't I pick target curves as a parameter. No reason - the axis was
    simply missing, so every candidate used whatever the Correct tab happened to be set
    to, and the choice with the largest audible consequence was the one thing the Lab
    could not compare."""
    from corrector import gui_imgui as G, targets
    axes = {k: vals for k, _l, vals in G.suite_axes()}
    assert "target" in axes, sorted(axes)
    assert [v for v, _s, _h in axes["target"]] == targets.names()

    # the default pins the current target, so adding the axis did not multiply the default
    d = G._suite_default_axes()
    assert d["target"] == {G.targets_name()}

    G.U.suite_axes = {"realization": {"fir"}, "target": {"Harman", "Flat"}}
    perms = G._suite_permutations()
    assert {p["target"] for p in perms} == {"Harman", "Flat"}
    G.U.suite_axes = {}


def test_lab_cache_key_is_the_combination_not_the_label():
    """The label names only the axes that VARY, so "FIR" means different things in
    different comparisons. A cache keyed on the label would serve a design built for one
    target under a row asking for another."""
    from corrector import gui_imgui as G
    a = {"realization": "fir", "target": "Harman"}
    b = {"realization": "fir", "target": "Flat"}
    assert G._lab_key(a) != G._lab_key(b)
    assert G._lab_key(a) == G._lab_key({"target": "Harman", "realization": "fir"}), \
        "the key must not depend on dict ordering"
    G.U.suite_axes = {"realization": {"fir"}, "target": {"Harman"}}
    assert "target" not in G._suite_name(a), "a single-valued axis should not be labelled"
    G.U.suite_axes = {"realization": {"fir"}, "target": {"Harman", "Flat"}}
    assert "target:Harman" in G._suite_name(a), "a varying axis must be labelled"
    G.U.suite_axes = {}


def test_render_functions_keep_imgui_stacks_balanced_on_every_return_path():
    """An unbalanced imgui push/pop asserts in the NATIVE layer and kills the process
    instantly — no Python traceback, so nothing else here can catch it.

    That is exactly what "pressing Load in Profiles crashes the app" was: an early return
    added when Profiles gained the full graph set popped `text_wrap_pos` a third time when
    both pushes had already been balanced, underflowing the stack.

    Walks the AST per execution path, because a linear scan of the source cannot tell a pop
    in a sibling `if` branch from one that actually precedes a return — the first version of
    this test reported `_verify_panel`, which is correct, and would have been ignored.
    """
    import ast
    import inspect
    from corrector import gui_imgui as G

    def _delta(node, push: str, pop: str) -> int:
        """Net stack change of one statement's OWN expressions (not its sub-blocks)."""
        d = 0
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call) or not isinstance(sub.func, ast.Attribute):
                continue
            name = sub.func.attr
            if name == push[:-1]:
                d += 1
            elif name == pop[:-1]:
                # pop_style_color takes a COUNT; a bare tally would misread it
                n = 1
                if sub.args and isinstance(sub.args[0], ast.Constant) \
                        and isinstance(sub.args[0].value, int):
                    n = sub.args[0].value
                d -= n
        return d

    def walk(body, depth, push, pop, bad, fname):
        """(fall-through depth, did every path here terminate?).

        Termination matters: when an `if` body returns, the path that continues is the one
        that SKIPPED it, so the fall-through depth is the one before the branch — folding in
        the branch's end depth instead is what made the first version of this walker report
        `_verify_panel`, which is correct code.
        """
        for st in body:
            if isinstance(st, (ast.If, ast.For, ast.While, ast.With, ast.Try)):
                if isinstance(st, ast.If):
                    depth += _delta(st.test, push, pop)
                    d_body, t_body = walk(st.body, depth, push, pop, bad, fname)
                    if st.orelse:
                        d_else, t_else = walk(st.orelse, depth, push, pop, bad, fname)
                    else:
                        d_else, t_else = depth, False       # the skip path
                    live = [d for d, t in ((d_body, t_body), (d_else, t_else)) if not t]
                    if len(set(live)) > 1:
                        bad.append(f"{fname}: branches at line {st.lineno} continue at "
                                   f"differing {push[:-1]} depths {sorted(set(live))}")
                    if not live:
                        return depth, True                  # every branch returned
                    depth = live[0]
                    continue
                # loops and with/try: body runs 0+ times, so it must be self-balancing
                d_in, _t = walk(st.body, depth, push, pop, bad, fname)
                if d_in != depth:
                    bad.append(f"{fname}: block at line {st.lineno} is not self-balancing "
                               f"for {push[:-1]} ({depth} -> {d_in})")
                for extra in (getattr(st, "orelse", []), getattr(st, "finalbody", [])):
                    if extra:
                        walk(extra, depth, push, pop, bad, fname)
                for h in getattr(st, "handlers", []):
                    walk(h.body, depth, push, pop, bad, fname)
                continue
            depth += _delta(st, push, pop)
            if depth < 0:
                bad.append(f"{fname}: {pop[:-1]} underflows at line {st.lineno}")
                return depth, True
            if isinstance(st, ast.Return):
                if depth != 0:
                    bad.append(f"{fname}: returns at line {st.lineno} with "
                               f"{push[:-1]} depth {depth}")
                return depth, True
        return depth, False

    PAIRS = [("push_text_wrap_pos(", "pop_text_wrap_pos("),
             ("begin_group(", "end_group(")]
    # Across the whole gui package: the render functions moved out of gui_imgui into feature
    # modules in the split, so a `vars(gui_imgui)` filter now finds almost none of them --
    # which silently gutted this check. getattr(G, name) still resolves each through
    # gui_imgui's re-export, so only the DISCOVERY has to look wider.
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _gui_ast import gui_files

    def _is_render(nm):
        return (nm.startswith("_tab_") or nm.startswith("_correct")
                or nm in ("_correction_graphs", "_lab_table", "_result_hero",
                          "_verify_panel", "_algorithm_picker")) and nm != "_tab_defs"
    names = sorted({n.name for f in gui_files()
                    for n in ast.parse(open(f, encoding="utf-8").read()).body
                    if isinstance(n, ast.FunctionDef) and _is_render(n.name)})
    assert len(names) >= 8, f"expected the render functions, found {len(names)}: {names}"
    bad = []
    for name in sorted(names):
        # textwrap.dedent, not a hand-rolled strip: these are module-level functions so
        # there is nothing to dedent, but a nested one would break a naive slice
        import textwrap
        tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(G, name))))
        fn = tree.body[0]
        for push, pop in PAIRS:
            end, _term = walk(fn.body, 0, push, pop, bad, name)
            if end != 0:
                bad.append(f"{name}: leaves {push[:-1]} depth {end}")
    assert not bad, "imgui stack imbalance (crashes natively):\n  " + "\n  ".join(bad)


def test_rebuild_worker_is_callable_in_all_three_modes():
    """The gap that let a signature/body mismatch ship twice: nothing CALLED this.

    `_rebuild_worker` gained `force` and then `source` in its body while its signature kept
    neither, so it raised NameError on every invocation -- including the automatic rebuild
    that had been described as working. Exactly the shape of the earlier "pressing Play
    raises NameError" bug, and for exactly the same reason. The fix is not more care; it is
    a test that invokes it.

    Runs against a temporary home so nothing touches the user's profiles.
    """
    import inspect
    import json
    import os
    import tempfile

    import numpy as np
    from corrector import gui_imgui as G

    sig = inspect.signature(G._rebuild_worker)
    assert set(sig.parameters) == {"name", "force", "source"}, list(sig.parameters)
    assert sig.parameters["force"].default is False
    assert sig.parameters["source"].default is None

    # every name the body loads must be bound by a parameter, an assignment, an import or
    # an except clause -- a body referring to a parameter the signature lacks is the bug
    import ast
    import builtins
    import textwrap
    fn = ast.parse(textwrap.dedent(inspect.getsource(G._rebuild_worker))).body[0]
    bound = {a.arg for a in fn.args.args}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            bound |= {n.id for t in node.targets for n in ast.walk(t)
                      if isinstance(n, ast.Name)}
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound |= {(al.asname or al.name).split(".")[0] for al in node.names}
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.For):
            bound |= {n.id for n in ast.walk(node.target) if isinstance(n, ast.Name)}
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                              ast.GeneratorExp)):
            # comprehensions have their own scope; their targets are bindings, and missing
            # that reported `t` in `', '.join(repr(t) for t in twins)` as unbound
            for gen in node.generators:
                bound |= {n.id for n in ast.walk(gen.target) if isinstance(n, ast.Name)}
        elif isinstance(node, ast.Lambda):
            bound |= {a.arg for a in node.args.args}
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            bound |= {n.id for n in ast.walk(node.optional_vars)
                      if isinstance(n, ast.Name)}
    used = {n.id for n in ast.walk(fn)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    unbound = used - bound - set(dir(builtins)) - set(vars(G))
    assert not unbound, f"_rebuild_worker uses unbound names: {sorted(unbound)}"

    # and actually invoke it, in all three modes, on a profile that does not exist: it must
    # report a reason rather than raise
    home = tempfile.mkdtemp(prefix="rbw-")
    os.environ["CORRECTOR_HOME"] = home
    try:
        for args in ((("nope",), {}), (("nope",), {"force": True}),
                     (("nope",), {"source": "whatever"})):
            G.U.status = ""
            G._rebuild_worker(*args[0], **args[1])
            assert G.U.status, f"no reason reported for {args}"
            assert "could not rebuild" in G.U.status or "gone" in G.U.status \
                or "no longer" in G.U.status, G.U.status
    finally:
        os.environ.pop("CORRECTOR_HOME", None)


def test_no_gui_function_calls_a_moved_helper_by_unbound_name():
    """The split's recurring, test-invisible failure: a worker stays in gui_imgui while a
    helper it calls by bare name moves to a feature module, so the name is unbound at runtime
    -- but only on the code path that reaches it, which no unit test walked. `_driver_ceiling`
    moving to gui_feat_correct made EVERY design whose settings reach the driver-ceiling path
    raise "name '_driver_ceiling' is not defined" and silently produce nothing; regenerate
    then "halted early". `_filter_signature` and `_profile_twins` were the same.

    The older per-function check missed it because it subtracted `vars(gui_imgui)`, and
    gui_imgui.__getattr__ CACHES a resolved name into the module dict on first access -- so
    once any test touched it, it looked bound. This checks source-level import scope per
    module instead, where a lazy re-export cannot paper over a function's own global lookup.
    """
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _gui_ast import cross_module_unbound
    bad = cross_module_unbound()
    assert not bad, "gui functions call helpers defined in another module without importing "\
        "them (unbound at runtime):\n" + "\n".join(
            f"  {mod}: {caller}() -> '{name}' (defined in {home})"
            for mod, caller, name, home in bad)


@pytest.mark.slow
def test_regenerating_a_profile_actually_produces_corrections():
    """End-to-end, not a source check: the regenerate that 'halted early' must now design and
    return filters. Exercises the driver-ceiling path that the bare-name break killed. Needs
    the measurement corpus; skips cleanly where it is absent (CI without captures)."""
    import os, shutil, tempfile
    from corrector import gui_imgui as G, store
    src = os.path.expanduser("~/.corrector/measurements/Femma.npz")
    prof = os.path.expanduser("~/.corrector/profiles/Clarity FIR")
    if not (os.path.exists(src) and os.path.isdir(prof)):
        return                                   # no corpus on this machine
    home = tempfile.mkdtemp(prefix="regen-")
    os.makedirs(os.path.join(home, "measurements"), exist_ok=True)
    shutil.copy(src, os.path.join(home, "measurements", "Femma.npz"))
    shutil.copytree(prof, os.path.join(home, "profiles", "Clarity FIR"))
    os.environ["CORRECTOR_HOME"] = home
    try:
        G.U.headless = True
        G.U.fs = 48000
        G.U.status = ""
        G._rebuild_worker("Clarity FIR", True, "Femma")
        assert "regenerated" in G.U.status, f"regenerate did not complete: {G.U.status!r}"
        assert getattr(G._design_worker, "corrections", {}), "no corrections were produced"
    finally:
        os.environ.pop("CORRECTOR_HOME", None)


def test_loading_a_config_reconciles_the_layout_picker_to_it():
    """The reported bug: after loading a 4-channel config, Routing warned '2.0 needs 4 output
    channels' -- because U.layout (the speaker-setup picker) was a stale persisted '2.0' while
    the loaded config had 4 outputs, and the two were never reconciled. _cards_worker must
    derive U.layout from the config it just loaded, via layouts.infer, so they cannot disagree
    (an unrecognised shape -> custom, where the device owns the count)."""
    import inspect
    from corrector import gui_imgui as G, layouts
    src = inspect.getsource(G._cards_worker)
    assert "layouts.infer" in src, "the loaded config's layout is not reconciled"
    assert "U.layout =" in src and "U.hw.outputs" in src
    # the inference itself: a 4-channel config with a sub is NOT a named 2.0/2.1/4.0
    assert layouts.infer(4, True, 2) == layouts.CUSTOM
    assert layouts.infer(2, False, 2) == "2.0"
    assert layouts.infer(3, True, 2) == "2.1"


def test_a_profile_with_no_recorded_source_can_still_be_regenerated():
    """Profiles saved before profiles recorded their measurement have no source at all, and
    the app cannot guess which of several captures made them. Offering nothing was a dead
    end: the measurement IS on disk, so the user picks it and `source=` carries it through.
    """
    import inspect
    from corrector import gui_imgui as G
    view = inspect.getsource(G._tab_profiles)
    assert "##rbsrc" in view, "no capture picker beside the rebuild button"
    assert "_bg(_rebuild_worker, nm, not faithful, chosen)" in view
    # the picker and the button must be unconditional: the profiles that most need
    # rebuilding are the ones with no recorded source, and offering them nothing was the bug
    assert "measurements_newest_first" in view, "the default must be the newest capture"
    # a chosen source must imply force: the user has accepted that it may differ
    body = inspect.getsource(G._rebuild_worker)
    assert "if source:" in body and "force = True" in body


def test_newest_first_ordering_is_by_capture_time_not_alphabet():
    """The default capture for a rebuild should be the latest one, and list_measurements()
    sorts alphabetically -- right for browsing, wrong as a default."""
    import os
    import tempfile
    import time
    import numpy as np
    from corrector import store
    home = tempfile.mkdtemp(prefix="mnf-")
    os.environ["CORRECTOR_HOME"] = home
    try:
        for name in ("zzz_old", "aaa_new"):
            store.save_measurement(name, [{0: np.zeros(64)}], [[0]], {}, 48000)
            time.sleep(0.02)
        assert store.list_measurements()[0] == "aaa_new"          # alphabetical
        assert store.measurements_newest_first()[0] == "aaa_new"  # also newest here
        # now touch the alphabetically-first one so the two orders disagree
        time.sleep(0.02)
        store.save_measurement("zzz_old", [{0: np.zeros(64)}], [[0]], {}, 48000)
        assert store.list_measurements()[0] == "aaa_new"
        assert store.measurements_newest_first()[0] == "zzz_old", \
            store.measurements_newest_first()
    finally:
        os.environ.pop("CORRECTOR_HOME", None)


@pytest.mark.slow
def test_waterfall_history_is_bounded():
    """One row per rendered frame, bounded so a long session cannot grow without limit. (This
    once asserted clock-throttled sampling; rows are frame-locked now, because a clock rate and a
    frame rate cannot both be honoured in whole pixels -- see
    test_history_is_frame_locked_one_row_per_call.)"""
    import numpy as np
    from corrector import gui_imgui as G

    G.U.wf.clear()
    G.U.wf_t.clear()
    G.U.wf_next = None
    f = np.geomspace(20.0, 20000.0, 400)
    db = -20.0 + 10.0 * np.sin(np.log2(f))
    # Clock-driven, so a call only appends when rows fall due: drive it with a fake clock.
    class _C:
        t = 0.0

    class _T:
        @staticmethod
        def monotonic():
            return _C.t

    import sys as _sys
    _wf = _sys.modules[G._waterfall_push.__module__]   # it moved to gui_feat_playback
    real, _wf.time = _wf.time, _T
    try:
        # Past the cap by 64, which is what proves it is a cap. It was `_WF_FRAMES * 3` -- 7680
        # pushes for 5120 rows beyond what the assertion can see, and 6.4 s: the slowest test in
        # the suite, spent on nothing the assertion below checks.
        for _ in range(G._WF_FRAMES + 64):
            _C.t += G._ROW_DT
            G._waterfall_push(f, db)
    finally:
        _wf.time = real
    assert len(G.U.wf) == G._WF_FRAMES == len(G.U.wf_t)
    assert all(len(fr) == len(G._WF_GRID) for fr in G.U.wf)
    assert all(fr.dtype == np.float32 for fr in G.U.wf)
    G.U.wf.clear()
    G.U.wf_t.clear()
    G.U.wf_next = None


def test_waterfall_perspective_recedes_toward_the_centre():
    """The compression toward the centre of the LOG axis is what makes the stack read as
    going away from you rather than sliding sideways. Without it the frames form a
    parallelogram and the effect is lost."""
    import numpy as np
    from corrector import gui_imgui as G

    lg = np.log10(G._WF_GRID)
    centre = 0.5 * (lg[0] + lg[-1])

    def span(age):
        xs = 10.0 ** (centre + (lg - centre) * (1.0 - 0.26 * age))
        return float(xs[0]), float(xs[-1])

    lo0, hi0 = span(0.0)
    lo1, hi1 = span(1.0)
    assert abs(lo0 - G._WF_GRID[0]) < 1e-6 and abs(hi0 - G._WF_GRID[-1]) < 1e-3
    assert lo1 > lo0 and hi1 < hi0, "older frames must narrow, not shift"
    # symmetric about the centre in log space, or the stack leans
    assert abs(np.log10(lo1 / lo0) + np.log10(hi1 / hi0)) < 1e-9


def test_playback_shows_both_live_graphs_without_a_selector():
    """Asked for: a Play layout where the live graphs are all visible. They answer different
    questions while music plays, and a selector meant never seeing the pair."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._tab_playback)
    assert '"##live"' in src and "_waterfall(" in src, "both plots must render"
    assert "_waterfall_push(" in src
    # neither may be behind a mode toggle in this view
    assert "corr_view" not in src, "the live graphs must not be behind a selector"
    # a 2x2 grid: both halves measured, nothing predicted
    assert "colw" in src and "rowh" in src and "get_content_region_avail" in src
    # the correction result is a property of the DESIGN, not of what is playing, and is shown
    # in Correct and Profiles -- its space went to two more live instruments
    assert "_result_hero" not in src, "the Play view should carry live panels only"
    i_vu = src.index("_vu_analog")
    for panel in ('"Live spectrum"', "_waterfall(", "_spectrogram(", "_goniometer("):
        assert src.index(panel) > i_vu, f"{panel} must come after the meters"


@pytest.mark.slow
def test_saving_refuses_a_stale_design_and_names_identical_twins():
    """Four profiles on the author's machine held BYTE-IDENTICAL filters -- saved one after
    another from a single design with only the name changed, two of them named for a
    realization their own metadata says they do not use. Switching between them audibly did
    nothing, which is exactly what was reported, and nothing in the app said so: the
    stale-design warning only fires when a design SETTING changes, and renaming is not one.

    Two guards, because the failure had two halves.
    """
    import os
    import shutil
    import tempfile

    import numpy as np
    from corrector import gui_imgui as G, store

    real = os.path.expanduser("~/.corrector/measurements/Femma.npz")
    home = tempfile.mkdtemp(prefix="dupt-")
    os.environ["CORRECTOR_HOME"] = home
    try:
        if os.path.exists(real):
            os.makedirs(os.path.join(home, "measurements"), exist_ok=True)
            shutil.copy(real, os.path.join(home, "measurements", "Femma.npz"))
            G.U.headless = True
            G._load_measurement("Femma")
            G.U.n_channels = 2
        else:
            return                       # no corpus on this machine; the unit checks below
        G._design_worker()
        G.U.profile_name = "First"
        G._save_profile_worker()
        assert "saved profile 'First'" in G.U.status, G.U.status

        # half one: the same design under a second name must SAY it is a duplicate
        G.U.profile_name = "Second"
        G._save_profile_worker()
        assert "identical" in G.U.status and "First" in G.U.status, G.U.status

        # half two: a changed setting with no re-design must be REFUSED, not warned about
        G.U.realization = "parallel"
        assert G._design_is_stale()
        G.U.profile_name = "Third"
        G._save_profile_worker()
        assert "NOT saved" in G.U.status, G.U.status
        assert "Third" not in store.list_profiles(), store.list_profiles()
    finally:
        os.environ.pop("CORRECTOR_HOME", None)


def test_filter_signature_distinguishes_and_matches_correctly():
    import numpy as np
    from corrector.design import Correction
    from corrector import gui_imgui as G

    def mk(scale):
        out = {}
        for ch in (0, 1):
            fir = np.zeros(64)
            fir[0] = scale
            out[ch] = Correction(fir=fir, fs=48000, taps=64, latency_samples=0)
        return out

    a, b, a2 = mk(1.0), mk(0.5), mk(1.0)
    assert G._filter_signature(a) == G._filter_signature(a2)
    assert G._filter_signature(a) != G._filter_signature(b)
    # channel order must not matter, but channel ASSIGNMENT must
    swapped = {1: a[0], 0: a[1]}
    assert G._filter_signature(swapped) == G._filter_signature(a)   # same per-channel data
    diff = {0: a[0], 1: b[1]}
    assert G._filter_signature(diff) != G._filter_signature(a)


def test_save_button_is_gone_while_the_design_is_stale():
    """Advisory text was not enough -- the button stayed live and got pressed."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._correct_save)
    assert "elif _primary(imgui, C, \"Save profile\"" in src, \
        "Save must be unreachable while stale, not merely restyled"
    assert "Save is disabled until you re-design" in src


def test_monitor_reports_no_data_for_silence_and_a_noise_floor():
    """`np.any(x)` only rejects a ring of exact zeros. A converter's own noise floor, a DC
    trickle or a paused player is nonzero, so a spectrum of nothing was returned and drawn --
    and because it is normalised to its own midrange, a noise floor becomes a full-scale
    garbage curve that ratchets the caller's expand-only y-range down to -100 dB, where it
    stayed for the rest of the session. Both reported symptoms, one cause.
    """
    import threading

    import numpy as np
    from corrector.monitor import SpectrumMonitor

    m = SpectrumMonitor.__new__(SpectrumMonitor)
    m.lock = threading.Lock()
    m.fs = 48000
    rng = np.random.default_rng(7)

    def at(dbfs):
        n = 16384
        if dbfs is None:
            return np.zeros(n, np.float32)
        return ((10.0 ** (dbfs / 20.0)) * rng.standard_normal(n)).astype(np.float32)

    # `mix`, not `ring`: the spectrum reads the mix of EVERY channel now (ring keeps only L/R for the
    # goniometer), so this is the buffer the gate is applied to. The programme here is mono already.
    for dbfs in (None, -120.0, -90.0, -75.0):
        m.mix = at(dbfs)
        assert m.bands() is None, f"{dbfs} dBFS should read as no data"
    for dbfs in (-50.0, -20.0, -6.0):
        m.mix = at(dbfs)
        got = m.bands()
        assert got is not None and len(got) == 2, f"{dbfs} dBFS should give a spectrum"
    assert SpectrumMonitor.SILENCE_DBFS < -40.0, "the gate must not reject quiet music"


def test_live_range_is_floored_and_reset_between_programmes():
    """Expand-only is right -- peaks must not be clipped -- but unbounded is not: one quiet
    passage pinned the axis at -100 dB, so the useful part occupied the top third of the plot
    and the waterfall's stack was squeezed into it."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._tab_playback)
    # The numbers moved to display_constants when the panel renderer arrived, because a C
    # renderer of the SAME audio cannot import them and a copy would be a second owner. So
    # assert the property in two halves: the value is still what the bug demanded, AND the
    # source reads it from the owner rather than re-inlining a different one.
    from corrector import display_constants as _dc
    assert _dc.LIVE_YLIM_FLOOR_DB == -66.0, "the floor is what stops one quiet passage pinning it"
    assert "max(_dc.LIVE_YLIM_FLOOR_DB, min(U.live_ylim[0]" in src, "the lower limit must be floored"
    assert tuple(_dc.LIVE_YLIM_INIT) == (-30.0, 6.0)
    assert "U.live_ylim = list(_dc.LIVE_YLIM_INIT)" in src, "the range must reset when nothing plays"
    # and no-signal must say so rather than drawing an empty pair
    assert "no signal" in src
    # Exactly ONE clear, in the playback-stopped branch. This once asserted two -- dropping the
    # history on a momentary no-signal frame as well -- which is the bug behind the
    # slow-then-fast-then-slow scroll cycle: see test_a_dropout_does_not_erase_the_history.
    assert src.count("U.wf.clear()") == 1, "only stopping playback may drop the history"


def test_play_panels_are_sized_from_measurements_not_arithmetic():
    """Three layout regressions in a row came from predicting a height instead of measuring
    one -- a hardcoded chrome allowance, then a style-derived estimate, both off by a few
    pixels, each producing a scrollbar that moved the content almost not at all.

    Both grid dimensions must come from get_content_region_avail, and the result plot must
    still flex, since a fixed plot inside a flexible cell re-creates the bug one level down.
    """
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._tab_playback)
    for name in ("colw", "rowh"):
        i = src.index(f"{name} = ")
        assert "get_content_region_avail" in src[i:i + 220], f"{name} must be measured"
    hero = inspect.getsource(G._result_hero)
    assert "get_content_region_avail().y" in hero, "the result plot must flex where it is used"


def test_goniometer_needs_nothing_configured_and_reads_polarity():
    """The excursion meter it replaces only worked for the few people who had entered Sd and
    Xmax. A goniometer needs nothing configured and says something about every stereo
    recording."""
    import inspect
    from corrector import gui_imgui as G
    assert not hasattr(G, "_excursion_panel")
    g = inspect.getsource(G._goniometer)
    # mid/side rotation is what makes it readable: mono vertical, inverted channel horizontal
    assert "np.sqrt(2.0)" in g and "l + r" in g and "l - r" in g
    # the polarity finding lives in the panel TITLE now -- the line under the plot did not fit
    # the panel width -- but it must still exist somewhere
    tab = inspect.getsource(G._tab_playback)
    assert "CHECK POLARITY" in tab, "an inverted channel is the finding this panel is for"
    assert "correlation" in tab
    assert "text_colored" not in g, "no text under the plot; it did not fit"
    assert "U.gon_corr" in g, "the correlation must reach the title"
    # and it must say so when the device only gave one channel
    assert 'getattr(U.spectrum, "ch", 2) < 2' in g
    assert "capture is mono" in tab


def test_live_tap_translates_alsa_strings_to_a_portaudio_index():
    """The remote live graphs stayed dark because the tap ran through sounddevice, which
    cannot resolve a CamillaDSP ALSA string ('plughw:Loopback,1,0') -- it matches its own
    enumerated names ('Loopback: PCM (hw:2,1)') and raised 'No input device matching'. The
    loopback IS readable (PortAudio index 1, concurrently with the engine). _portaudio_input
    maps the ALSA form to that index; a plain name and an int pass through untouched."""
    import sys
    from corrector import monitor

    class _FakeSD:
        @staticmethod
        def query_devices():
            return [{"name": "Loopback: PCM (hw:2,0)", "max_input_channels": 32},
                    {"name": "Loopback: PCM (hw:2,1)", "max_input_channels": 32},
                    {"name": "USB HIFI Audio: Audio (hw:3,0)", "max_input_channels": 2}]
    saved = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = _FakeSD
    try:
        assert monitor._portaudio_input("plughw:Loopback,1,0") == 1, "capture half not found"
        assert monitor._portaudio_input("hw:2,1") == 1, "index form not resolved"
        assert monitor._portaudio_input("hw:9,5") == "hw:9,5", \
            "no matching device -> original string is kept so the real error still surfaces"
        assert monitor._portaudio_input("BlackHole 2ch") == "BlackHole 2ch", "name passthrough"
        assert monitor._portaudio_input(3) == 3, "an int index passes through"
    finally:
        if saved is None:
            sys.modules.pop("sounddevice", None)
        else:
            sys.modules["sounddevice"] = saved


def test_monitor_captures_stereo_with_a_mono_fallback():
    """A goniometer needs L and R separately, and the device cannot be reopened while
    CamillaDSP is reading the same endpoint -- so the tap keeps both channels."""
    import numpy as np
    from corrector.monitor import SpectrumMonitor
    m = SpectrumMonitor("dev", 48000)
    assert m.ring.ndim == 2 and m.ring.shape[1] == 2
    rng = np.random.default_rng(3)
    left = 0.2 * rng.standard_normal(m.n)
    # Through `_push`, the one place the fold is decided -- it fills the L/R ring AND the mix the
    # spectrum reads. Writing `ring` directly only ever worked while the two were the same buffer.
    m._push(np.stack([left, left * 0.8], axis=1).astype(np.float32))
    st = m.stereo()
    assert st is not None and len(st) == 2 and len(st[0]) <= 2048
    assert m.bands() is not None, "the spectrum must still work from a stereo programme"
    m._push(np.zeros((m.n, 2), np.float32))
    assert m.bands() is None and m.stereo() is None


def test_live_panels_do_not_autoscale_per_frame():
    """Reported: "goniometer axes keep switching scale", "spectrometer still clearly glitches,
    looks like noise most of the time".

    Two mechanisms, neither of them the partial-frame render that was suspected -- the ring is
    lock-protected and the waterfall history is clock-throttled, so no reader ever sees a torn
    buffer. What was actually happening: every panel derived its scale from the CURRENT frame,
    so the mapping moved constantly, and the spectrogram drew 200 columns of a 1/6-octave music
    spectrum, which is genuinely spiky enough that the speckle is all you see.
    """
    import inspect
    from corrector import gui_imgui as G

    gon = inspect.getsource(G._goniometer)
    # Expand-only and quantised, not "recomputed less often". A decaying peak hold was tried
    # and still tracked the music -- peaks arrive every few frames, so anything that follows
    # them at all keeps breathing.
    assert "U.gon_lim" in gon and "*= 2.0" in gon, "the axis must snap and never shrink"
    assert "0.96" not in gon, "a decay factor tracks the music; that was the failed attempt"
    from corrector import display_constants as _dc
    assert _dc.GON_FRAMES == 512, "about 11 ms at 48 k; longer fills the figure in solid"
    assert "stereo(_dc.GON_FRAMES)" in gon, "a vectorscope needs a short window, not the whole ring"

    # the spectrogram this once also covered has been replaced by _band_energy; the surviving
    # invariant is that no live panel derives its scale from the current frame alone
    spg = inspect.getsource(G._spectrogram)
    assert "np.percentile(" not in spg, "no per-frame percentile scaling"
    assert (_dc.SPECTROGRAM_LO_DB, _dc.SPECTROGRAM_HI_DB) == (-33.0, 15.0)
    assert "lo, hi = _dc.SPECTROGRAM_LO_DB, _dc.SPECTROGRAM_HI_DB" in spg, "and no adaptive scale either"


def test_goniometer_window_is_consecutive_samples():
    """Successive points in a Lissajous figure must be successive in TIME, or the trace stops
    being a trajectory. (Measured: with broadband material striding only worsened the step
    length by ~1.1x, so this was NOT the cause of the reported noise -- but it is still the
    right window for tonal material, where it matters.)"""
    import numpy as np
    from corrector.monitor import SpectrumMonitor
    m = SpectrumMonitor("d", 48000)
    t = np.arange(m.n) / 48000.0
    L = 0.5 * np.sin(2 * np.pi * 200 * t)
    m.ring = np.stack([L, 0.4 * L], axis=1).astype(np.float32)
    l, r = m.stereo(512)
    assert len(l) == 512 and len(r) == 512
    # consecutive: a 200 Hz tone sampled at 48 k must step smoothly, well under a full cycle
    assert np.abs(np.diff(l)).max() < 0.5 * np.abs(l).max(), "samples are not consecutive"


def test_goniometer_axis_settles_and_then_stops_moving():
    """Reported twice: "the axes keep switching scale". Expand-only quantised steps must change
    a handful of times at the start of a programme and then never again."""
    import numpy as np
    rng = np.random.default_rng(5)
    lim, changes, after = 0.03, 0, 0
    for frame in range(1200):                    # 20 s at 60 fps
        peak = abs(0.35 * rng.standard_normal())
        while peak > lim:
            lim *= 2.0
            changes += 1
            if frame > 300:
                after += 1
    # It must settle, not freeze: a genuinely louder passage has to be able to expand the
    # axis, or peaks would be clipped. What matters is that it changes a handful of times and
    # only ever upward -- my first version of this assertion demanded exactly zero changes
    # after five seconds, which a Gaussian tail correctly violates.
    assert changes <= 8, changes
    assert after <= 2, f"axis still moving freely: {after} changes after the first 5 s"
    assert lim >= 0.03, "the axis must never shrink below its starting range"
    from corrector import gui_imgui as G2
    assert G2.UI().gon_lim == 0.03, "the base must be small enough to fill the panel"


def test_spectrogram_colour_scale_matches_the_data_not_the_plot_range():
    """Four wrong fixes preceded this, so the finding is worth recording precisely.

    It was NOT the coordinates: a probe asking implot where the heatmap's bounds land reported
    the image covering 297x240 px of a 297x240 px plot with the axis range exactly 0..1, in the
    same build that looked collapsed.

    It was the colour scale. `live_ylim` is the y-range of a spectrum PLOT -- floored at -66 dB,
    expanded to fit peaks -- and using it as a colour range put a real programme spectrum at
    t = 0.50 min, 0.91 median, 1.10 max: squeezed into the top of the colormap and clipping, so
    most of the picture was one flat colour. A display range and a colour range are different
    quantities.
    """
    import inspect

    import numpy as np
    from corrector import gui_imgui as G

    src = inspect.getsource(G._spectrogram)
    # A FIXED window: any adaptive scale recolours the whole history the moment it moves,
    # which reads as the past changing. Possible because bands() normalises to the
    # 200 Hz-2 kHz median, so 0 dB is the midrange by construction rather than by luck.
    from corrector import display_constants as _dc
    assert (_dc.SPECTROGRAM_LO_DB, _dc.SPECTROGRAM_HI_DB) == (-33.0, 15.0), \
        "the window that made a real programme span the colormap rather than clip at its top"
    assert "lo, hi = _dc.SPECTROGRAM_LO_DB, _dc.SPECTROGRAM_HI_DB" in src, \
        "the colour window must be fixed"
    # "U.live_ylim", not "live_ylim": the docstring names it while explaining the bug, and
    # grepping source text for an identifier that also appears in prose has now produced four
    # false failures in this file. Check the USE, not the mention.
    assert "U.live_ylim" not in src, "a plot's y-range is not a colour range"
    assert "spg_peak" not in src, "a tracked peak recolours the history when it steps"
    # Bounds are explicit again, and anchored: while the buffer is filling the rows occupy their
    # true height at the top rather than stretching to fill, which keeps one row per pixel at
    # every stage. Not the fill-tracking bounds of an earlier attempt -- those disagreed with the
    # axis limits; these agree, and the limits are still pinned every frame.
    assert 'plot_heatmap("##h", img, lo, hi, "",' in src, "bounds are passed explicitly"
    assert "1.0 - used" in src, "bounds must anchor a partial history to the top"
    # rows are matched to the plot's pixel height instead of the bounds being slid: a texture
    # is nearest-neighbour sampled and cannot render a subpixel offset at all
    assert "implot.get_plot_size().y" in src, "one row per pixel, measured from the plot"
    assert src.count("Cond_.always") == 2, "both axes pinned every frame"

    # the property: a realistic spread must use the colormap without clipping at the top
    rng = np.random.default_rng(9)
    v = np.concatenate([rng.normal(6.0, 4.0, 40),        # bass, loud
                        rng.normal(-4.0, 5.0, 120),      # mids
                        rng.normal(-18.0, 6.0, 40)])     # treble, quiet
    peak = -24.0
    while float(v.max()) > peak:
        peak += 6.0
    hi = peak + 3.0
    lo = hi - 45.0
    t = (v - lo) / (hi - lo)
    assert (t > 1.0).mean() < 0.02, f"{(t > 1.0).mean():.0%} clipped at the top"
    spread = float(np.percentile(t, 95) - np.percentile(t, 5))
    assert spread > 0.35, f"data uses only {spread:.2f} of the colormap"
    assert 0.25 < float(np.median(t)) < 0.8, float(np.median(t))


def test_heatmap_data_is_c_contiguous():
    """The bug that outlasted five other theories.

    np.flipud returns a VIEW with a negative row stride. plot_heatmap takes the buffer and reads
    it row-major as rows x cols, so a reversed view is read starting from what is really the last
    row and running forward off the end of the allocation -- one plausible row followed by
    whatever memory comes next. That is "full plot garbage for a few seconds, then just the top
    row".

    It also explains why my probes cleared the geometry: they passed np.tile output, which is
    contiguous, so they rendered correctly while the app did not. A probe must use the same data
    the caller uses.
    """
    import inspect

    import numpy as np
    from corrector import gui_imgui as G

    src = inspect.getsource(G._spectrogram)
    assert "np.ascontiguousarray" in src, "the heatmap buffer must be contiguous"
    # the reversal itself is fine; taking a view of it and handing that over is not
    for line in src.split("\n"):
        if "img =" in line and not line.strip().startswith("#"):
            assert "ascontiguousarray" in line, line.strip()

    # the property, and that reversal still puts newest first
    base = np.arange(64 * 64, dtype=np.float32).reshape(64, 64)
    view = base[::-1]
    assert not view.flags["C_CONTIGUOUS"], "a reversed view is the hazard being guarded"
    img = np.ascontiguousarray(view, dtype=np.float32)
    assert img.flags["C_CONTIGUOUS"]
    assert np.array_equal(img[0], base[-1]), "row 0 must be the newest frame"
    assert img.dtype == np.float32


def test_goniometer_axis_is_capped():
    """Two possible ranges read as none at all: the axis is capped so it is effectively static,
    and only the loudest peaks clip outside the view rather than moving the scale. The cap must
    sit near unity, though: the tap carries full-scale samples ([-1, 1]) and the rotated mid/side
    axes reach ~sqrt(2) for full-scale mono, so an old 0.05 (an attenuated-desktop value) drew
    every normal-loudness programme entirely outside the box."""
    from corrector import gui_imgui as G
    assert 0.7 <= G._GON_MAX <= 2.0, "cap must fit normal-loudness, full-scale audio"
    assert G.UI().gon_lim <= G._GON_MAX
    lim = G.UI().gon_lim
    for _ in range(20):
        lim *= 2.0
    assert min(lim, G._GON_MAX) == G._GON_MAX, "the cap must bound however loud it gets"


def test_neither_history_panel_interpolates_now():
    """Both fractional-phase slides are gone, for the same reason: the history advances one row
    per FRAME, so there is no sub-frame remainder to interpolate. The spectrogram could never
    interpolate anyway -- it is a nearest-neighbour texture -- and the waterfall no longer needs to.
    """
    import inspect
    import re
    from corrector import gui_imgui as G
    for fn in (G._spectrogram, G._waterfall):
        code = "\n".join(l for l in inspect.getsource(fn).split("\n")
                         if not l.strip().startswith("#"))
        assert not re.search(r"\bmonotonic\b", code), \
            f"{fn.__name__} should not consult the clock to position content"


def test_waterfall_decimates_so_its_cost_does_not_scale_with_the_history():
    """A row per pixel is for the spectrogram. The trace stack does not need 192 -- 64 is already
    more than can be told apart -- and drawing them all would triple this panel's line count for
    nothing, on the panel that was already most of the draw cost."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._waterfall)
    assert "_OVERSAMPLE * 3" in src, "the stack must decimate the oversampled history"
    drawn = len(range(0, G._OVERSAMPLE * 192, G._OVERSAMPLE * 3))
    assert drawn * G._WF_BANDS <= 800, f"{drawn * G._WF_BANDS} line calls per frame"


def test_scroll_is_time_based_with_a_subpixel_quantum():
    """The design the two requirements force.

    Smooth motion needs a CONSTANT advance per frame; a meaningful time axis needs the advance
    proportional to ELAPSED TIME. Frames are not isochronous, so with a one-pixel quantum you can
    have one or the other -- which is why frame-locking was smooth but gave a span that varied with
    the frame rate, and clock-locking gave a fixed span but beat against the frame cadence.

    Holding four source rows per displayed PIXEL makes the quantum a quarter of a pixel, which a
    nearest-neighbour sampler can express by shifting whole source rows. The rate then comes from
    the clock and the residual is 0.25 px instead of 1.0. A slow frame repeats the current spectrum
    across the rows it owes -- duplicating data to keep the motion even, which is the right way
    round for a display meant to be watched.
    """
    import numpy as np
    from corrector import gui_imgui as G

    assert G._OVERSAMPLE >= 4, "the quantum must be a fraction of a pixel"
    assert abs(G._ROWS_PER_S - G._PX_PER_S * G._OVERSAMPLE) < 1e-9

    class _C:
        t = 0.0

    class _T:
        @staticmethod
        def monotonic():
            return _C.t

    f = np.geomspace(20.0, 20000.0, 400)
    db = np.zeros(400)
    rng = np.random.default_rng(2)
    # Patch the clock on the module that DEFINES _waterfall_push -- it moved to
    # gui_feat_playback in the split and has its own `time`, so patching gui_imgui.time (as
    # this once did) no longer reaches it, and the fake clock was silently ignored.
    import sys as _sys
    _wf = _sys.modules[G._waterfall_push.__module__]
    real, _wf.time = _wf.time, _T
    try:
        for frames in ([1 / 120] * 600, [1 / 60] * 300,
                       list(rng.uniform(1 / 140, 1 / 40, 600)),
                       [1 / 120] * 200 + [0.12] + [1 / 120] * 200):
            G.U.wf.clear()
            G.U.wf_t.clear()
            G.U.wf_next = None
            _C.t = 0.0
            adv = []
            for dt in frames:
                _C.t += dt
                before = len(G.U.wf)
                G._waterfall_push(f, db)
                adv.append(len(G.U.wf) - before)
            rate = sum(adv) / sum(frames) / G._OVERSAMPLE
            assert abs(rate - G._PX_PER_S) < 2.0, f"{rate:.1f} px/s"
            # every advance is a whole number of source rows, i.e. a multiple of 1/4 px
            assert all(a == int(a) and a >= 0 for a in adv)
    finally:
        _wf.time = real
        G.U.wf.clear()
        G.U.wf_t.clear()
        G.U.wf_next = None


def test_a_dropout_does_not_erase_the_history():
    """Reported cycle: "scroll starts fine, then plots a single pixel line at a time very slowly,
    then flips to the expected speed with taller lines, then back".

    "Taller lines" is the tell -- that is a STRETCHED image, which happens when the buffer holds
    fewer rows than the panel has pixels. The only thing that shortens the buffer is clearing it,
    and it was cleared on every frame where bands() returned None. A gap between tracks, a quiet
    passage or a capture underrun therefore erased several seconds of history, the panel refilled
    from empty (stretched, fast, tall lines), reached full (one-pixel lines), and repeated.

    The history is now dropped only when playback actually stops.
    """
    import inspect
    from corrector import gui_imgui as G

    src = inspect.getsource(G._tab_playback)
    # the no-signal branch must not clear; only the stopped-playback branch may
    # The panels now render at all times, so the branches are: data / a tap that hears silence
    # / no tap at all. Only the LAST may drop the history -- checked structurally, since the
    # earlier version of this test sliced on prose that has since moved.
    import ast
    fn = ast.parse(src.strip()) if src.strip().startswith("def") else None
    tree = fn or ast.parse(textwrap.dedent(src))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef))
    silent = data = stopped = None
    for n in ast.walk(node):
        if isinstance(n, ast.If) and "U.spectrum is not None" in ast.unparse(n.test):
            silent = ast.unparse(n.body)
            stopped = ast.unparse(n.orelse)
    assert silent is not None, "the silent-tap branch is gone"
    assert "U.wf.clear()" not in silent, "a momentary dropout must not erase the history"
    assert src.count("U.wf.clear()") == 1, "exactly one place should drop the history"
    assert "U.wf.clear()" in (stopped or ""), "stopping playback should drop the history"
    # And a dropout must still PUSH. Skipping it keeps the history intact but breaks the
    # invariant that makes the scroll smooth -- one row per frame -- so the picture freezes for
    # the length of the dropout. That was the short stutter left after the erasing was fixed.
    assert "_waterfall_push(_WF_GRID" in silent, "a dropout must push a silence row"


def test_partial_history_keeps_one_row_per_pixel():
    """While genuinely filling, the rows must show at their true height rather than stretch to
    fill -- stretching is what makes a part-full buffer scroll fast with tall lines."""
    import inspect
    from corrector import gui_imgui as G
    src = inspect.getsource(G._spectrogram)
    assert "used = min(" in src and "1.0 - used" in src, "bounds must anchor, not stretch"
    for held, rows in ((50, 190), (189, 190), (190, 190), (400, 190)):
        used = min(min(held, rows) / float(rows), 1.0)
        px_per_row = (used * rows) / min(held, rows)
        assert abs(px_per_row - 1.0) < 1e-9, (held, rows, px_per_row)


def test_frame_rate_idling_is_off_while_playing():
    """Observed: "the graph is smoother if I move the pointer on top of it".

    hello_imgui idles at 9 fps after a few seconds without input -- right for a static settings
    window, wrong for a live scrolling display. The scroll is time-based, so at 9 fps it advances
    60/9 = 6.7 px in a single step instead of 0.5 px per frame at 120. Moving the mouse counts as
    input and wakes the app, which is why hovering fixed it.

    Idling is off while playback runs and on when it stops -- this is meant to run on a Pi, and
    9 fps versus 120 is most of the idle power draw.
    """
    import inspect

    from imgui_bundle import hello_imgui
    from corrector import gui_imgui as G

    # the default is what bit us, so assert the premise rather than trusting the memory of it
    assert hello_imgui.RunnerParams().fps_idling.enable_idling is True
    assert hello_imgui.RunnerParams().fps_idling.fps_idle < 30.0

    src = inspect.getsource(G.gui)
    # Idle only when nothing is playing AND no live tap is on screen. Tying it to _running()
    # alone let a remote Pi's flapping poll drop the app to 9 fps mid-graph -- the live
    # spectrum/waterfall then updated ~2x/s and stalled until the mouse moved. A live tap
    # (U.spectrum) keeps it at full rate.
    assert '_set_idling(U.spectrum is None and _running() == "")' in src, \
        "idling must be off whenever a live tap is open, not only while _running()"
    setter = inspect.getsource(G._set_idling)
    assert "enable_idling" in setter
    # and it must be harmless outside a run loop, or every headless test explodes
    G._set_idling(True)
    G._set_idling(False)

    # the arithmetic that makes this matter
    for fps, limit in ((9.0, 4.0), (60.0, 1.1), (120.0, 0.6)):
        assert G._PX_PER_S / fps < limit or fps < 30.0, (fps, G._PX_PER_S / fps)


def test_patchbay_picker_lists_every_hardware_channel_individually():
    """Each logical channel picks from a FLAT list of every card's individual channels -- which is
    what a 2.1 split over two stereo DACs needs, and what an 8-channel HAT (four L/R pairs) wants.
    Custom device names are used throughout, so identical USB DACs stay distinguishable."""
    from corrector import gui_imgui as G
    from corrector.hardware import HardwareConfig, Strip, Send
    saved_hw, saved_cards = G.U.hw, G.U.cards
    try:
        cfg = HardwareConfig(
            inputs=2, outputs=3, enabled=True,
            device_names={"Audio": "Mains DAC", "Audio_1": "Sub amp"},
            strips=[Strip(out=0, name="FL", sends=[Send(input=0)],
                          device="hw:Audio", device_channel=0),
                    Strip(out=2, name="Sub", role="sub", sends=[Send(input=0), Send(input=1)],
                          device="hw:Audio_1", device_channel=0)])
        G.U.hw = cfg
        G.U.cards = {"supported": True, "cards": [
            {"id": "Audio", "name": "Feixiang", "out": 2, "in": 2},
            {"id": "Audio_1", "name": "C-Media", "out": 2, "in": 2}]}
        labels = [e["label"] for e in G.hw_channels(cfg)]
        assert labels == ["Mains DAC - L", "Mains DAC - R", "Sub amp - L", "Sub amp - R"]
        assert G._channel_device(cfg, 0) == "Mains DAC - L"
        assert G._channel_device(cfg, 2) == "Sub amp - L"
        # An 8-channel card reads as four L/R pairs, the way such interfaces are marked.
        G.U.cards = {"supported": True,
                     "cards": [{"id": "HAT", "name": "8ch HAT", "out": 8, "in": 0}]}
        eight = [e["label"] for e in G.hw_channels(cfg)]
        assert eight[0].endswith("- 1L") and eight[7].endswith("- 4R"), eight
        assert len(eight) == 8, "every hardware channel is individually selectable"
    finally:
        G.U.hw, G.U.cards = saved_hw, saved_cards


def test_patchbay_works_off_portaudio_devices_on_mac_and_windows():
    """macOS/Windows have no ALSA card list, so the patchbay enumerates PortAudio devices instead
    and stores their NAMES -- the string those engines open. Merged devices are an ALSA-only
    feature and are simply absent there, which costs nothing: the per-channel assignment is what
    makes multi-device output work, and it is now platform-independent."""
    from corrector import gui_imgui as G
    from corrector.hardware import HardwareConfig, Strip, Send
    saved_hw, saved_cards, saved_devs = G.U.hw, G.U.cards, G.U.hw_devices
    try:
        cfg = HardwareConfig(inputs=2, outputs=3, enabled=True,
                             device_names={"External DAC": "Mains"})
        # A Mac ANSWERS the cards question -- runtime.cards() returns {"supported": False, ...} on
        # every path, local and remote. `None` is a different state entirely (nobody has asked yet),
        # and conflating the two is what let a Pi whose scan had not arrived fall through to this
        # PortAudio branch, where the same DAC carries a different id.
        G.U.hw = cfg
        G.U.cards = {"supported": False, "cards": [], "merged": {}}
        G.U.hw_devices = [
            {"name": "BlackHole 2ch", "in": 2, "out": 2},     # the program source, not an output
            {"name": "External DAC", "in": 0, "out": 2},
            {"name": "MacBook Pro Speakers", "in": 0, "out": 2},
            {"name": "Studio Interface", "in": 8, "out": 8},
        ]
        cards = G.output_cards(cfg)
        assert [c["id"] for c in cards] == ["BlackHole 2ch", "External DAC",
                                            "MacBook Pro Speakers", "Studio Interface"]
        labels = [e["label"] for e in G.hw_channels(cfg)]
        # BlackHole is a virtual cable -> excluded by default, so no feedback loop is on offer.
        assert not any("BlackHole" in x for x in labels), labels
        assert labels[:2] == ["Mains - L", "Mains - R"], "custom name is used"
        # Names are shortened to fit the narrow strip, so match the channel suffix.
        assert [x for x in labels if x.endswith("- 4R")], "an 8-channel interface is four L/R pairs"
        assert sum(1 for x in labels if x.startswith("Studio")) == 8
        # Assignment stores the PortAudio NAME verbatim -- what CoreAudio/WASAPI will open.
        st = Strip(out=0, name="FL", sends=[Send(input=0)],
                   device="External DAC", device_channel=1)
        cfg.strips = [st]
        assert cfg.resolved_output(st) == ("External DAC", 1)
        assert cfg.output_devices() == ["External DAC"]
        assert G._channel_device(cfg, 0) == "Mains - R"
    finally:
        G.U.hw, G.U.cards, G.U.hw_devices = saved_hw, saved_cards, saved_devs


def test_alignment_record_is_persisted_with_its_age():
    """Delays live on the strips, but WHEN an alignment was taken is what says whether to trust it:
    separate sound cards drift, so an alignment has an age. The in-memory-only wizard result was
    lost on restart, leaving no way to know."""
    import os
    import tempfile
    from corrector import gui_imgui as G
    with tempfile.TemporaryDirectory() as td:
        old = os.environ.get("CORRECTOR_HOME")
        os.environ["CORRECTOR_HOME"] = td
        try:
            assert G._load_alignment() is None, "nothing recorded yet"
            G._save_alignment({
                "ok": True, "attempts": 2, "labels": {0: "FL", 2: "Sub"},
                "delays_ms": {0: 9.86, 2: 0.0},
                "levels": {"delta_db": 4.0},
                "solve": {"spread_ms": 9.86, "residual_ms": 0.02, "reference": 2, "pairs": {}},
                "verify": {"spread_ms": 0.08}})
            rec = G._load_alignment()
            assert rec is not None
            assert rec["delays_ms"] == {"0": 9.86, "2": 0.0}
            assert rec["spread_ms"] == 9.86 and rec["verify_ms"] == 0.08
            assert rec["reference"] == 2 and rec["attempts"] == 2
            assert rec["taken_at"], "a record without a time cannot be judged stale"
            assert G.alignment_age(rec) in ("just now", "1 min ago"), G.alignment_age(rec)
            assert G.alignment_age(None) == ""
        finally:
            if old is None:
                os.environ.pop("CORRECTOR_HOME", None)
            else:
                os.environ["CORRECTOR_HOME"] = old


def test_alignment_wizard_lets_you_pick_the_microphone():
    """The wizard records on THIS computer, so the mic is its most important input -- and it was
    only displayed, not selectable, which meant discovering the wrong one sent you to another tab
    and back. It must also refuse to start with no input device rather than fail minutes later."""
    import inspect
    from corrector import gui_feat_remote as R
    src = inspect.getsource(R._sync_intro)
    assert "_labeled_combo" in src and "U.in_sel" in src, "the mic must be selectable here"
    assert "Refresh##syncmic" in src, (
        "a measurement mic is usually plugged in just before measuring, so a rescan must be here")
    assert "No input device is available" in src, "no mic must be explained, not discovered late"
    # The guard returns BEFORE offering Start.
    i_guard = src.index("No input device is available")
    i_start = src.index('"Start"')
    assert i_guard < i_start and "return" in src[i_guard:i_start], \
        "Start must not be reachable without an input device"
    # And no engine-level meter masquerading as a microphone level: U.level is the HOST's capture.
    assert "_vu(" not in src, "U.level is the engine's capture, not this laptop's microphone"


#: Modules whose strings NEVER reach an imgui draw call, with the reason. Everything else in the
#: package must stay inside the built-in font's range, because a string can travel a long way from
#: where it is written to where it is drawn -- the frequency ranges in the alignment wizard come from
#: passbands.py, which is why checking only gui*.py missed them and the user saw "20?113 Hz".
_NON_IMGUI_SURFACES = {
    "cli.py": "terminal output; a terminal speaks UTF-8",
    "desktop.py": "writes .desktop launcher files",
    "import_drivers.py": "terminal output of a one-off import tool",
    "gui.py": "the web surface: HTML declaring utf-8, plus a terminal banner",
    "remote.py": "same -- the appliance's HTML page and its startup banner",
}


def test_no_rendered_string_leaves_the_built_in_fonts_range():
    """Dear ImGui's built-in font stops at Latin-1 and draws everything beyond it as its fallback
    glyph -- a literal "?". An en dash in a frequency range is invisible in the source and shows up in
    the UI as "20?113 Hz", which is how this was reported twice: first as a question mark on the end of
    every device name, then as "some non-reproducable character" in the alignment wizard.

    Checked over the WHOLE package, not just the gui modules. The second report came from passbands.py
    -- a string is drawn where it is drawn, not where it is written -- so the exemptions are named
    surfaces that provably never reach imgui, and everything else has to be safe.

    Docstrings and comments are not drawn, so only string literals that can reach a draw call count.
    """
    import ast
    import glob
    import os

    import corrector
    pkg = os.path.dirname(os.path.abspath(corrector.__file__))
    offenders = []
    for path in sorted(glob.glob(os.path.join(pkg, "*.py"))):
        name = os.path.basename(path)
        if name in _NON_IMGUI_SURFACES:
            continue
        tree = ast.parse(open(path, encoding="utf-8").read())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and ast.get_docstring(n) is not None}
        for n in ast.walk(tree):
            if (isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
                    and any(ord(c) > 0xFF for c in n.value)):
                bad = "".join(sorted({c for c in n.value if ord(c) > 0xFF}))
                offenders.append(f"{name}:{n.lineno} {bad!r} in {n.value[:40]!r}")
    assert not offenders, "these draw as '?': " + "; ".join(offenders)


def test_the_wizards_frequency_ranges_are_drawable():
    """The reported case, end to end: the wizard lists each output's passband, and the range separator
    has to be one the font has."""
    from corrector import passbands
    from corrector.hardware import Crossover, Send, Strip
    rows = passbands.describe(
        [Strip(out=0, name="FL", sends=[Send(input=0)]),
         Strip(out=2, name="SUB", sends=[Send(input=0)],
               lowpass=Crossover(freq=80.0, order=4))], 48000)
    assert rows and all(all(ord(c) <= 0xFF for c in r) for r in rows), rows
    assert any("-" in r and "Hz" in r for r in rows), rows


def test_a_cards_prefilled_name_is_not_truncated():
    """The name field is prefilled from the hardware and then SAVED as typed, so a prefill trimmed
    to the width of a channel strip does not shorten the display -- it shortens the name."""
    from corrector.gui_imgui import _card_full, _card_short
    raw = "Feixiang USB HIFI Audio at usb-xhci-hcd.1-2, high speed"
    assert _card_full(raw) == "Feixiang USB HIFI Audio", "the bus suffix is not part of the name"
    assert _card_short(raw) == "Feixiang USB...", "the strip caption is the trimmed one"


def test_a_target_whose_cards_have_not_been_read_shows_nothing_rather_than_other_names():
    """The fault, as reported: "The Pi Routing randomly fails to show some devices. Now the Mains
    DAC is not listed".

    The card scan shares one background slot with every other refresh and is dropped -- silently,
    returning None either way -- whenever that slot is busy. `output_cards` then fell through to the
    PortAudio list, which identifies the SAME physical card differently: "USB HIFI Audio: Audio
    (hw:3,0)" where the card path says "hw:Audio". So the DAC the routing was already using stopped
    appearing as itself, which reads as a device that has gone missing, and "randomly" because it
    depended on who won the slot.

    Not-yet-scanned and has-no-cards are different states and must not be conflated: only the second
    one licenses the PortAudio list.
    """
    from corrector import gui_imgui as G
    from corrector.hardware import HardwareConfig
    saved = G.U.hw, G.U.cards, G.U.hw_devices
    try:
        cfg = HardwareConfig(inputs=2, outputs=3, enabled=True)
        G.U.hw, G.U.cards = cfg, None            # the scan was dropped; nobody has answered
        G.U.hw_devices = [{"name": "USB HIFI Audio: Audio (hw:3,0)", "in": 0, "out": 2}]
        assert G.output_cards(cfg) == [], (
            "an unanswered card scan must not be filled in from a list that names the same "
            "hardware differently")
        # Once the scan lands, the card keeps the id the routing stores.
        G.U.cards = {"supported": True, "cards": [{"id": "Audio", "name": "USB HIFI Audio",
                                                   "out": 2, "in": 0}]}
        assert [c["id"] for c in G.output_cards(cfg)] == ["hw:Audio"]
    finally:
        G.U.hw, G.U.cards, G.U.hw_devices = saved


def test_a_measurement_is_labelled_by_the_layout_it_was_TAKEN_with(tmp_path, monkeypatch):
    """The fault, as reported: "Measured frequency response graph again labels the SUB channel with
    '2'. I think the label was correct in the session where the measurement was made but switched to
    2 when I restarted Antinode."

    A measurement records which channel INDICES were captured, which is not the same as knowing what
    those channels are. Labels were resolved at draw time from whatever layout the UI happened to be
    showing, so a restart that left the layout at stereo turned the 2.1 subwoofer into `Layout.label`
    's out-of-range fallback -- the bare index, "2". The data has not changed; only the question
    being asked of it has, which is what makes it look like corruption.
    """
    import numpy as np
    from corrector import store, gui_imgui as G
    monkeypatch.setattr(store, "_dir", lambda kind: str(tmp_path))
    irs = [{0: np.zeros(64, np.float32), 1: np.zeros(64, np.float32),
            2: np.zeros(64, np.float32)}]
    store.save_measurement("m", irs, [[0], [1], [2]], {}, 48000, layout="2.1")
    assert store.measurement_layout("m") == "2.1"

    saved = G.U.layout
    try:
        G.U.layout = "2.0"                        # a fresh session, as after a restart
        from corrector.gui_util import _group_label
        assert _group_label([2]) == "2", "precondition: 2.0 cannot name a third channel"
        monkeypatch.setattr(G, "_compute_fr", lambda: None)
        monkeypatch.setattr(G, "_autosave_positions", lambda: None)
        G._load_measurement("m")
        assert G.U.layout == "2.1", "loading a measurement must adopt the layout it was taken with"
        assert _group_label([2]) == "SUB", _group_label([2])
    finally:
        G.U.layout = saved


def test_a_measurement_saved_before_layouts_were_kept_still_loads(tmp_path, monkeypatch):
    """Older files have no layout, and must not be broken by the field that fixes newer ones."""
    import numpy as np
    from corrector import store
    monkeypatch.setattr(store, "_dir", lambda kind: str(tmp_path))
    store.save_measurement("old", [{0: np.zeros(8, np.float32)}], [[0]], {}, 48000)
    assert store.measurement_layout("old") == ""
    assert store.load_measurement("old")[3] == 48000
