"""The agent commands must name things that exist.

`.claude/commands/*.md` are the instruments an agent reaches for first, and their failure mode is
quiet: a command that curls a renamed endpoint prints an error the agent then has to diagnose, at
the exact moment it was trying to diagnose something else. Worse, a command that references a
deleted script looks like the tool is broken rather than the reference.

Same idea as `test_pi_scripts.py`, which asserts the installers install what the repo carries: a
pointer is only useful while what it points at is still there, and nothing else in this repository
would notice.

Deliberately narrow. This checks that the references RESOLVE -- not that the prose is right, which
is a judgement, and not that the commands produce good output, which needs an appliance.
"""
from __future__ import annotations

import ast
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CMDS = os.path.join(ROOT, ".claude", "commands")
HOOKS = os.path.join(ROOT, ".claude", "hooks")
SETTINGS = os.path.join(ROOT, ".claude", "settings.json")

sys.path.insert(0, os.path.join(ROOT, "src"))


def _command_files() -> list:
    if not os.path.isdir(CMDS):
        return []
    return [os.path.join(CMDS, n) for n in sorted(os.listdir(CMDS)) if n.endswith(".md")]


def _text() -> str:
    return "\n".join(open(p, encoding="utf-8").read() for p in _command_files())


def _prose() -> str:
    """The command text with markdown emphasis and line wrapping normalised away.

    A phrase check that depends on where a paragraph happens to wrap, or on whether a word carries
    `**` for emphasis, is brittle about formatting and says nothing about meaning -- it fails when
    someone reflows a paragraph and passes when someone deletes the sentence and writes it in one
    line elsewhere. Normalise, then assert on the words.
    """
    return re.sub(r"\s+", " ", _text().replace("*", "").replace("`", ""))


def test_there_are_agent_commands_at_all():
    """The guard must not pass by having nothing to check -- the failure this branch keeps finding."""
    files = _command_files()
    assert files, "no .claude/commands/*.md found, so every assertion below is vacuous"
    for path in files:
        head = open(path, encoding="utf-8").read().lstrip()
        assert head.startswith("---"), f"{os.path.basename(path)} has no frontmatter"
        assert "description:" in head.split("---")[1], \
            f"{os.path.basename(path)} has no description, so it is unlabelled in the picker"


def test_every_script_a_command_invokes_exists_and_is_executable():
    """A command that points at a deleted script reads as a broken tool, not a stale reference."""
    missing = []
    for rel in sorted(set(re.findall(r"\./(scripts/[\w.-]+)", _text()))):
        path = os.path.join(ROOT, rel)
        if not os.path.isfile(path):
            missing.append(f"{rel} does not exist")
        elif not os.access(path, os.X_OK):
            missing.append(f"{rel} is not executable, but the command runs it as ./{rel}")
    assert not missing, "; ".join(missing)


def test_every_agent_endpoint_a_command_calls_is_actually_served():
    """The subtler half: an endpoint that was renamed leaves the command syntactically fine.

    `remote.py` dispatches on literal paths, so the set it serves can be read straight out of the
    source -- which is the same trick `/agent/snapshot` itself uses to stay honest.
    """
    src = open(os.path.join(ROOT, "src", "corrector", "remote.py"), encoding="utf-8").read()
    served = set(re.findall(r'path == "(/agent/[\w/]+)"', src))
    assert served, "no /agent endpoints found in remote.py; the parser has lost them"

    # `-` is in the class deliberately: without it a renamed `/agent/snapshot-v2` matches as
    # `/agent/snapshot`, which IS served, and the check passes on a call that would 404. Found by
    # the break not going red -- when a deliberate break does not fail, suspect the test.
    called = set(re.findall(r"(/agent/[\w/-]+)", _text()))
    unknown = sorted(called - served)
    assert not unknown, (
        f"agent command(s) call endpoint(s) the appliance does not serve: {unknown}. "
        f"Served: {sorted(served)}")


def test_the_commands_state_the_traps_that_the_numbers_do_not_carry():
    """The reading rules ARE the command; without them it is just a curl.

    Each of these has cost a session in this project: a quiet meter read as a fault, `avail_max`
    read as a level, a `----` verdict read as either a pass or a failure. They are asserted rather
    than trusted because prose is exactly what gets trimmed when a file is tidied.
    """
    text = _prose()
    for phrase, why in (
            ("avail_max", "the high-water-mark trap"),
            ("conv_channels", "the field that says a speaker is playing uncorrected"),
            ("plan.problems", "the line that catches a component-wise success with a broken chain"),
            ("live", "the volatile block a structural diff must exclude"),
    ):
        assert phrase in text, f"the commands no longer mention {phrase} -- {why}"
    assert "not a failure" in text, \
        "the commands must say that an undecided verdict is not a failure, or it reads as one"


def test_no_command_writes_to_the_appliance():
    """These are diagnostics. A diagnostic that restarts the service is a gap in the user's music.

    Checked by pattern rather than by running them, because running them needs a Pi and because the
    dangerous ones are exactly the commands nobody wants to execute to find out.
    """
    text = _text()
    for danger in ("pi-deploy", "systemctl restart", "systemctl stop", "-X POST", "--data",
                   "/api/start", "/api/stop", "rm -rf"):
        assert danger not in text, (
            f"an agent command contains {danger!r}; these are read-only diagnostics and are "
            f"documented as safe to run while the user is listening")


def _settings() -> dict:
    import json
    with open(SETTINGS, encoding="utf-8") as fh:
        return json.load(fh)


def test_every_wired_hook_script_exists_and_runs():
    """A hook naming a missing script fails silently at an event nobody is watching.

    Worse than a broken command: a command fails in front of you, a hook fails on the stop path
    where its absence is indistinguishable from it having nothing to say.
    """
    import subprocess

    settings = _settings()
    wired = [h["command"] for group in settings.get("hooks", {}).values()
             for entry in group for h in entry.get("hooks", []) if h.get("type") == "command"]
    assert wired, "no command hooks are wired, so this guard is asserting nothing"

    for command in wired:
        m = re.search(r"\.claude/hooks/([\w.-]+)", command)
        assert m, f"a wired hook does not name a script under .claude/hooks: {command}"
        path = os.path.join(HOOKS, m.group(1))
        assert os.path.isfile(path), f"{m.group(1)} is wired but does not exist"
        # It must survive being handed nonsense on stdin: an instrument must not become the fault,
        # and that goes double for one on the stop path.
        r = subprocess.run([sys.executable, path], input="not json at all",
                           capture_output=True, text=True, timeout=30, cwd=ROOT)
        assert r.returncode == 0, (
            f"{m.group(1)} exits {r.returncode} on malformed input; a hook that raises on the "
            f"stop path breaks the session rather than the thing it was guarding")


def test_every_blocking_hook_carries_its_three_valves():
    """A hook may block only on a condition the agent can always discharge, and only with valves.

    **This test used to assert `blocking == ["todo-guard.py"]`, and the intended behaviour changed
    on 2026-09-07** (docs/agent-workflow-plan.md P2). The old reasoning was that a second blocking
    hook would make a session unendable for an independent reason -- sound, but it protected the
    wrong thing: the one hook allowed to block was blocking on "every box in a 3001-line list is
    ticked", which an agent frequently cannot discharge, so it was held open by
    `.claude/todo-hold` from 2026-09-05 and protected nothing at all.

    Blocking moved to the two conditions that ARE dischargeable in one command -- the change
    contract before the edit, and the owed chain proof before the turn ends -- and `todo-guard`
    became advisory. So the invariant worth guarding was never "only this file may block". It is:

    1. an escape hatch, so a gate is never worked around silently;
    2. a cap or a once-per-condition rule, so a shell script cannot pin a model in a loop;
    3. a fail-open on every unexpected condition -- an instrument must not become the fault.

    `test_agent_hooks.py` exercises the behaviour; this reads the source, because a valve that
    exists only in the happy path is not a valve.
    """
    #: name -> (hold-file stem the hook must BRANCH on, name it must cap on). `None` means the
    #: valve is a once-per-condition rule rather than a hold file.
    EXPECTED = {
        "change-contract.py": ("contract-hold", "blocked"),
        "deploy-gate.py": ("deploy-hold", "after-owed"),
        "claim-check.py": (None, "MAX_CLAIM_BLOCKS"),
    }

    def parsed(src):
        """What the code DOES, not what its docstring mentions.

        The first version of this test asserted `"deploy-hold" in src`, and deleting the hook's
        entire hold branch did not turn it red: the string still appeared in the docstring and in
        the denial message. That is the trap CLAUDE.md names -- *"greping SOURCE for an identifier
        that also appears in PROSE"* -- walked into while writing the guard against it. So parse:
        collect module-level string constants and the names actually passed to os.path.exists.
        """
        tree = ast.parse(src)
        consts, existence_checks, compared = set(), set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) \
                    and isinstance(node.value.value, str):
                consts.add(node.value.value)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "exists":
                for arg in node.args:
                    if isinstance(arg, ast.Name):
                        existence_checks.add(arg.id)
            # Strings used as STRUCTURAL operands -- a path segment, a dict key -- and never a
            # docstring or a message body. `"blocked"` in `state.setdefault("blocked", {})` is
            # code; the same word inside a denial message is prose.
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("join", "get", "setdefault", "pop"):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        consts.add(arg.value)
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) \
                    and isinstance(node.slice.value, str):
                consts.add(node.slice.value)
            if isinstance(node, ast.Compare):
                for side in [node.left] + list(node.comparators):
                    if isinstance(side, ast.Name):
                        compared.add(side.id)
        return consts, existence_checks, compared

    blocking = []
    for name in sorted(os.listdir(HOOKS)):
        if not name.endswith(".py"):
            continue
        src = open(os.path.join(HOOKS, name), encoding="utf-8").read()
        tree = ast.parse(src)
        emits_block = any(
            isinstance(n, ast.Constant) and n.value in ("deny", "block")
            for n in ast.walk(tree))
        if not emits_block:
            continue
        blocking.append(name)
        if name == "todo-guard.py":
            assert any(isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "BLOCKING"
                       and n.value.value is False for n in ast.walk(tree)), (
                "todo-guard was retired to advisory; if it blocks again it needs a dischargeable "
                "condition, not a 3001-line list")
            continue
        assert name in EXPECTED, (
            f"{name} can block a turn or an edit and is not on the reviewed list. A new blocking "
            f"gate needs all three valves and a line in this test saying what discharges it.")
        hold, cap = EXPECTED[name]
        consts, existence_checks, compared = parsed(src)
        if hold is not None:
            assert hold in consts, f"{name} blocks with no escape-hatch path built from {hold!r}"
            assert "HOLD" in existence_checks, \
                f"{name} names a hold file but never branches on whether it exists"
        assert cap in consts or cap in compared, \
            f"{name} blocks with no cap or once-per-condition rule ({cap!r})"
        assert any(isinstance(n, ast.ExceptHandler) for n in ast.walk(tree)), \
            f"{name} must fail open on an unexpected condition"

    assert set(blocking) >= set(EXPECTED), (
        f"expected the reviewed gates to be present; found {blocking}")


def test_the_install_path_reminder_fires_only_for_the_install_path():
    """It must speak for linux/ and stay silent everywhere else, or it becomes noise to ignore."""
    import json
    import subprocess

    path = os.path.join(HOOKS, "install-path-reminder.py")

    def run(file_path):
        payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": file_path}})
        r = subprocess.run([sys.executable, path], input=payload, capture_output=True,
                           text=True, timeout=30, cwd=ROOT)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    said = run("linux/antinode-tee.service")
    assert said and "reboot" in said, said
    assert "drop-in" in said, "a unit edit must warn against cp-ing a template over a live unit"
    assert run("src/corrector/export.py") == "", "it spoke about a file that is not installed"
    assert run("") == ""


def test_the_phone_remotes_page_is_a_file_and_is_packaged():
    """13 kB of HTML in the middle of the service was 13 kB nobody could edit as HTML.

    Two things have to hold together or the page is worse off than embedded. It must be a real
    file, so an editor treats it as markup and a diff to the page is not a diff to `remote.py`.
    And it must be PACKAGED -- `pyproject.toml`'s `package-data` decides what lands in an install,
    and a data file that is not listed there is present in the checkout and missing on the
    appliance, which is the "a fix that does not survive the install path is not a fix" rule
    wearing different clothes.
    """
    page = os.path.join(ROOT, "src", "corrector", "assets", "remote.html")
    assert os.path.isfile(page), "assets/remote.html is missing"
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    assert text.startswith("<!doctype html>"), "the asset is not the page"
    assert len(text) > 5000, f"the page is suspiciously short: {len(text)} bytes"

    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as fh:
        proj = fh.read()
    assert "assets/**/*" in proj, \
        "package-data no longer ships assets/, so the appliance would install without its page"

    # And the module serves exactly what the file holds -- no copy, no stale literal left behind.
    from corrector import remote
    assert remote.PAGE == text, "remote.PAGE and the asset have diverged"
    with open(os.path.join(ROOT, "src", "corrector", "remote.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "<!doctype html>" not in src, "the page literal is back in remote.py"
