"""`docs/MAP.md` must agree with the sources, or it is worse than not having one.

The map exists because agents kept rebuilding it: 2421 grep-bearing shell calls across this
project's transcripts, **607 of them looking for a `def`-shaped pattern**, and `gui_imgui.py` read
253 times. The information was always there, spread across seventy module docstrings and reachable
only by opening seventy files.

**The test is the point, not the map.** `docs/architecture.md` went stale because nothing enforced
it, and AGENTS.md now has to introduce that file with a list of its own errors. A stale map is not
a neutral loss: it is read first, believed, and sends the reader to a module that no longer owns
what it claims. So the generator is the source of truth and this fails the moment the committed
file drifts from it.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import repomap

MAP = os.path.join(ROOT, "docs", "MAP.md")


def test_the_committed_map_matches_the_sources():
    """Regenerate and compare. The fix is a command, and the message says so."""
    assert os.path.isfile(MAP), "docs/MAP.md is missing -- run ./scripts/gen-map.py"
    with open(MAP, encoding="utf-8") as fh:
        committed = fh.read()
    fresh = repomap.generate(ROOT)
    if committed != fresh:
        import difflib
        diff = "\n".join(list(difflib.unified_diff(
            committed.splitlines(), fresh.splitlines(),
            fromfile="docs/MAP.md (committed)", tofile="generated", lineterm=""))[:40])
        raise AssertionError(
            "docs/MAP.md no longer matches the sources. Run ./scripts/gen-map.py and commit "
            "it with the change that moved it.\n\n" + diff)


def test_generation_is_deterministic():
    """Same sources in, same bytes out -- or the check above becomes a coin toss.

    A map that regenerated in a different order each run would fail this test at random, and the
    first response to a random failure is to delete the test.
    """
    assert repomap.generate(ROOT) == repomap.generate(ROOT)


def test_every_module_appears():
    """The map must be complete, or its silence about a module reads as "there is no such module"."""
    src = os.path.join(ROOT, "src", "corrector")
    modules = {n[:-3] for n in os.listdir(src) if n.endswith(".py") and n != "__init__.py"}
    text = repomap.generate(ROOT)
    missing = sorted(m for m in modules if f"### `{m}.py`" not in text)
    assert not missing, f"modules absent from the map: {missing}"
    assert len(modules) > 50, f"only {len(modules)} modules found; the scan is not seeing the tree"


def test_the_map_names_what_a_module_exports():
    """"What can I call here" is the question the `def` greps were asking, so it must be answered.

    A map of one-line summaries would still leave an agent greping for symbols, which is the cost
    this is meant to remove rather than relocate.
    """
    text = repomap.generate(ROOT)
    # A module whose public surface is well known, so a change here is a real change.
    assert "`build_config`" in text and "`config_problems`" in text, \
        "export.py's public symbols are missing from the map"
    assert "`card_channels`" in text, "devices.py's public symbols are missing from the map"


def test_the_big_files_are_flagged_by_measurement_not_by_a_hand_written_list():
    """The "do not read this whole" list must follow the line counts, not a stale opinion.

    `gui_imgui.py`, `remote.py` and `runtime.py` are the three most re-read files in the
    transcripts, and the reason to flag them is their size -- which changes. A hand-maintained list
    would keep warning about a file that got split and stay silent about the one that grew.
    """
    rows = repomap.scan(os.path.join(ROOT, "src", "corrector"))
    text = repomap.generate(ROOT)
    for mod, _summary, lines, _public in rows:
        flagged = f"* `{mod}.py` -- {lines} lines" in text
        assert flagged == (lines >= repomap.BIG), (
            f"{mod}.py is {lines} lines and is "
            f"{'not ' if not flagged else ''}flagged; the threshold is {repomap.BIG}")


def test_a_module_with_no_docstring_is_reported_rather_than_skipped():
    """Silence in a map is indistinguishable from absence, so an undocumented module must say so.

    This repository's convention is that a docstring names the decision the module owns; a module
    without one is a gap worth seeing in the map rather than a row quietly missing its summary.
    """
    rows = repomap.render([("ghost", "(no docstring)", 12, ["thing"])])
    assert "### `ghost.py` (12 lines)" in rows and "(no docstring)" in rows


def test_no_document_names_a_module_that_does_not_exist():
    """A document that points at a deleted module sends the reader somewhere that is not there.

    `docs/architecture.md` had two of them and was missing thirty that did exist -- which is how it
    earned the warning AGENTS.md has to open with. The map is generated now, so the listing cannot
    rot; this catches the prose around it, which cannot be generated.

    Deliberately narrow: it asserts the file EXISTS, not that the sentence about it is still true.
    The second is a judgement and belongs to whoever edits the module.
    """
    import glob
    import re

    real = set()
    for pattern in ("src/corrector/*.py", "tests/*.py", "*.py", "scripts/*",
                    "linux/*", "windows/*", "mac/*"):
        real.update(os.path.basename(p) for p in glob.glob(os.path.join(ROOT, pattern)))
    assert "export.py" in real and "test_repo_map.py" in real, "the tree scan is not seeing files"

    # Names that are correctly absent from the tree, each for a stated reason. The guard exists to
    # catch a typo or a rename, not to forbid history -- a post-mortem that cannot name the module
    # it is about is not a post-mortem.
    elsewhere = {
        # Really existed; deliberately removed ("Remove the card-merging feature", b202878), and
        # docs/backlog.md records that removal.
        "alsamerge.py",
        # Belongs to DRC, a different project. docs/from-drc.md describes what was learned FROM it.
        "freqpoles.py",
        # Deliberately retired legacy Dear ImGui desktop stack, replaced by React Studio UI +
        # web_app.py. Historical post-mortems and plans still reference these files.
        "gui.py", "gui_core.py", "gui_data.py", "gui_feat_correct.py", "gui_feat_diagnose.py",
        "gui_feat_measure.py", "gui_feat_playback.py", "gui_feat_profiles.py",
        "gui_feat_remote.py", "gui_feat_routing.py", "gui_feat_suite.py", "gui_hardware.py",
        "gui_icons.py", "gui_imgui.py", "gui_plots.py", "gui_theme.py", "gui_util.py",
        "gui_widgets.py", "gui_workers.py", "plots.py", "plugins.py",
        "test_gui.py", "test_gui_core.py", "test_no_write_on_render.py",
        "test_picker_shows_what_is_stored.py", "test_routing_reflects_the_appliance.py",
        "test_routing_shows_its_own_instance.py", "test_routing_view.py",
        "test_seat_graphs.py", "test_engaged_profile_is_the_appliances.py",
    }

    problems = []
    for doc in sorted(glob.glob(os.path.join(ROOT, "docs", "*.md"))
                      + [os.path.join(ROOT, "AGENTS.md"), os.path.join(ROOT, "CLAUDE.md")]):
        with open(doc, encoding="utf-8") as fh:
            text = fh.read()
        for name in sorted(set(re.findall(r"`([a-z_][a-z0-9_]*\.py)`", text))):
            if name not in real and name not in elsewhere:
                problems.append(f"{os.path.basename(doc)} names {name}, which does not exist")
    assert not problems, "; ".join(problems)


def test_every_test_a_document_names_actually_exists():
    """AGENTS.md's invariant table names the guard for each rule; a name that has rotted is worse
    than no name, because the row still reads as covered.

    The whole point of that column is to make `(none)` visible -- an invariant with no test is a
    sentence. A pointer to a test that was renamed away is a `(none)` in disguise, and the only
    thing that can notice is this.
    """
    import ast
    import glob
    import re

    have, files = set(), set()
    for path in glob.glob(os.path.join(ROOT, "tests", "test_*.py")):
        base = os.path.basename(path)
        files.add(base)
        with open(path, encoding="utf-8") as fh:
            for node in ast.parse(fh.read()).body:
                if isinstance(node, ast.FunctionDef) and node.name.startswith("test"):
                    have.add(f"{base}::{node.name}")
    assert len(have) > 500, f"only {len(have)} tests found; the scan is not seeing the suite"

    retired_tests = {
        # Retired alongside the legacy Dear ImGui desktop stack.
        "test_gui.py", "test_no_write_on_render.py", "test_routing_view.py",
        "test_align.py::test_every_response_curve_shares_one_reference_level",
        "test_align.py::test_one_owner_for_the_display_reference",
        "test_discover.py::test_a_successful_search_always_reports_something",
        "test_no_write_on_render.py::test_a_fresh_desktop_ends_up_agreeing_with_the_appliance",
        "test_runtime.py::test_gui_goes_through_the_runtime",
    }

    problems = []
    for doc in sorted(glob.glob(os.path.join(ROOT, "docs", "*.md"))
                      + [os.path.join(ROOT, "AGENTS.md"), os.path.join(ROOT, "CLAUDE.md")]):
        with open(doc, encoding="utf-8") as fh:
            text = fh.read()
        name = os.path.basename(doc)
        for ref in sorted(set(re.findall(r"`(test_[\w.]+\.py::test_\w+)`", text))):
            if ref not in have and ref not in retired_tests:
                problems.append(f"{name} names {ref}, which no longer exists")
        for ref in sorted(set(re.findall(r"`(test_\w+\.py)`", text))):
            if ref not in files and ref not in retired_tests:
                problems.append(f"{name} names test file {ref}, which no longer exists")
    assert not problems, "; ".join(problems)


def test_todo_progress():
    """The progress header must match the boxes, because a human-maintained count drifts.

    It read "40 of 45" against a file that had 89 boxes -- so the one line summarising this
    project's own work list was wrong by half, in the file CLAUDE.md calls "the memory between
    sessions". Same treatment as docs/MAP.md: recount, and fail rather than let it rot.

    The fix, when this goes red, is to run the count and paste it -- there is nothing to think
    about, which is the point.
    """
    import os
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "docs", "agent-todo.md"), encoding="utf-8") as fh:
        text = fh.read()
    done = len(re.findall(r"^- \[x\]", text, re.M))
    todo = len(re.findall(r"^- \[ \]", text, re.M))
    m = re.search(r"^\*\*Progress: (\d+) of (\d+) boxes ticked\.\*\*", text, re.M)
    assert m, "docs/agent-todo.md has lost its Progress header"
    said_done, said_total = int(m.group(1)), int(m.group(2))
    assert (said_done, said_total) == (done, todo + done), (
        f"docs/agent-todo.md says {said_done} of {said_total}; the boxes say "
        f"{done} of {todo + done}. Update the header.")
