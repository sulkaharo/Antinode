"""How many ways a config may reach an engine, and which of them may rebuild.

`export.config_problems`'s docstring says "FIVE independent paths build a CamillaDSP config", and
docs/agent-todo.md's D2 took that literally and asked for them to be collapsed into one compiler.
**Following that instruction would have reintroduced the worst of the three bugs it was meant to
prevent**, so this file is the guard that records what is actually true.

There is ONE builder. `_assemble_config` assembles a config and `build_config` wraps it so
`enforce_rate_adjust` is applied exactly once -- its own docstring explains that `_assemble_config`
returns from four places and the flag came to be set independently in four, correct in each and
wrong as a whole. `build_device_config`, `camilla._config`, `cli` and `gui` all go through
`build_config`. That consolidation already happened.

The other three paths are not builders and must never become them:

* `_hotswap_pipeline` carries the RUNNING devices section over untouched, because CamillaDSP only
  hot-swaps seamlessly when devices are unchanged -- and an unchanged devices section is also what
  guarantees no cable is reopened;
* `_reroute_mixer_only` replaces the route mixer and nothing else, because a routing change is a
  change to which input feeds which output and has nothing to do with the correction, crossovers,
  trims or delays;
* `_retrim_levels` splices one number per channel.

The last two exist BECAUSE rebuilding was tried: `_hotswap_pipeline` asks `PLAY.corrections()` for
the FIRs and silently returns a config with none when it cannot answer, so following the programme
once stripped the room correction and left bare crossovers -- *"the front speakers are weirdly
muffled and the subwoofer is too strong"*, with the running chain showing `['hp_0', 'volume',
'limiter']` where it had been `['corr_0', 'hp_0', 'dly_0', 'volume', 'limiter']`.

Each path already has its own behavioural test. What was missing, and is here, is the STRUCTURAL
guard: that no sixth path appears, and that the surgical three stay surgical.
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "corrector")
sys.path.insert(0, os.path.join(ROOT, "src"))


def _source(name: str) -> str:
    with open(os.path.join(SRC, name), encoding="utf-8") as fh:
        return fh.read()


def _code_only(text: str) -> str:
    """Source with comments AND string literals removed.

    Docstrings matter here: this repository's are long and quote the very identifiers being
    scanned for, so a scan that reads them finds "callers" that are prose. The first version
    of the `replaces_processing` check below counted a backticked mention inside a camilla.py
    docstring as a third caller, and failed on a correct codebase.

    Done with `ast` rather than a regex: a regex for triple-quoted strings is itself awkward
    to write inside one, and the parser already knows exactly where every literal begins and
    ends.
    """
    import ast

    lines = text.splitlines()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for i in range(node.lineno - 1, min(node.end_lineno, len(lines))):
                lines[i] = ""
    return re.sub(r"#[^\n]*", "", "\n".join(lines))


def test_there_is_exactly_one_assembler_and_one_wrapper_around_it():
    """`_assemble_config` may be called from one place only: `build_config`.

    The wrapper exists so `enforce_rate_adjust` runs exactly once on every return path. A second
    caller would be a config that skipped it -- and `enable_rate_adjust` set where no resampler
    exists does not discipline a clock, it shifts the CAPTURE DEVICE's rate, with several engines
    on subdevices of one snd-aloop card all reaching for the same timer.
    """
    callers = []
    for name in sorted(os.listdir(SRC)):
        if not name.endswith(".py"):
            continue
        for m in re.finditer(r"^(?!\s*(?:#|def )).*\b_assemble_config\(", _code_only(_source(name)),
                             re.M):
            callers.append(f"{name}: {m.group(0).strip()[:70]}")
    assert len(callers) == 1 and callers[0].startswith("export.py"), (
        f"_assemble_config must be called only by build_config; callers: {callers}")


def test_the_surgical_paths_start_from_the_running_config():
    """A splice must RETURN the live config with one thing changed, not a fresh build.

    The first version of this asserted that these functions do not call the builder at all.
    That was wrong and the code was right: `_reroute_mixer_only` builds a throwaway config
    purely to extract a correctly-compiled route mixer, then splices that single key into a
    deep copy of `live`. Calling the builder is fine; RETURNING its output is not. The
    invariant is about what comes OUT, not about what is called -- and the behavioural half
    is the test below.
    """
    from tests.split_modules import service_source

    text = _code_only(service_source())
    for fn in ("_reroute_mixer_only", "_retrim_levels"):
        m = re.search(rf"^def {fn}\(.*?(?=^def )", text, re.M | re.S)
        assert m, f"{fn} has gone; it existed to stop a routing change stripping the correction"
        assert "copy.deepcopy(live)" in m.group(0), (
            f"{fn} no longer starts from the running config; a splice that returns a fresh "
            f"build is how following the programme once left bare crossovers")


def test_a_splice_preserves_every_correction_it_found():
    """Behaviourally, not structurally: whatever they do, no Conv may go missing.

    `config_problems`' non-regression check is the safety net at the choke point; this asserts the
    splices never need it. A channel that WAS being corrected and now is not is not a modification
    anyone asked for.
    """
    from corrector import remote
    from corrector.export import _conv_channels, config_problems
    from corrector.hardware import HardwareConfig

    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 6
    for st in cfg.strips:
        st.device, st.device_channel = "hw:x", int(st.out)

    live = {"devices": {"capture": {"device": "hw:Loopback,1,1", "format": "S32_LE",
                                    "channels": 6},
                        "playback": {"device": "hw:x", "format": "S32_LE", "channels": 3},
                        "samplerate": 48000},
            "filters": {"corr_0": {"type": "Conv"}, "corr_1": {"type": "Conv"},
                        "corr_2": {"type": "Conv"}, "hp_0": {"type": "BiquadCombo"},
                        "lvl_1": {"type": "Gain", "parameters": {"gain": -1.0}},
                        "volume": {"type": "Gain", "parameters": {"gain": -10.0}}},
            "mixers": {"route": {"channels": {"in": 6, "out": 3}, "mapping": []}},
            "pipeline": [{"type": "Mixer", "name": "route"}] + [
                {"type": "Filter", "channels": [c], "names": [f"corr_{c}", "volume"]}
                for c in (0, 1, 2)]}
    before = _conv_channels(live)
    assert before == {0, 1, 2}, before

    for label, out in (
            ("reroute", remote._reroute_mixer_only(live, cfg.for_active_inputs({0, 1}), "hw:x")),
            ("retrim", remote._retrim_levels(live, cfg, "hw:x", {1: +2.0})),
    ):
        assert _conv_channels(out) == before, f"{label} lost a correction"
        assert config_problems(out, previous=live) == [], \
            f"{label} produced a config the choke point would refuse"


def test_a_hot_swap_keeps_the_running_devices_section():
    """Measurement rebuilds the processing on purpose, and the devices section on no account.

    CamillaDSP only hot-swaps seamlessly when devices are unchanged, and unchanged devices is also
    what guarantees no cable is reopened -- restarting the tee closes the fan-outs and every
    engine's capture dies with them, which is why "switch the tee for a measurement" was tried
    three times and silenced every output each time.
    """
    # Raw source, NOT _code_only: the thing being looked for IS a string literal, and stripping
    # literals to avoid reading docstrings would strip the evidence too. Different question,
    # different instrument -- the same mistake in miniature as reading a source to answer a
    # runtime question.
    from tests.split_modules import service_source

    text = service_source()
    m = re.search(r"^def _hotswap_pipeline\(.*?(?=^def )", text, re.M | re.S)
    assert m, "_hotswap_pipeline has gone"
    body = m.group(0)
    assert 'live["devices"]' in body or "live.get(\"devices\"" in body, \
        "the hot-swap no longer carries the running devices section over"


def test_measurement_is_the_only_caller_allowed_to_replace_the_processing():
    """`replaces_processing=True` is a statement of intent, not an exemption to be inherited.

    It switches off the non-regression check at the choke point, so a new caller passing it would
    silently buy a licence to strip every Conv. Measurement legitimately rebuilds; nothing else
    does, and a new one should have to justify itself in review rather than in production.
    """
    callers = []
    for name in sorted(os.listdir(SRC)):
        if not name.endswith(".py"):
            continue
        for m in re.finditer(r"^(?!\s*(?:#|def )).*replaces_processing\s*=\s*True",
                             _code_only(_source(name)), re.M):
            callers.append(f"{name}:{m.group(0).strip()[:60]}")
    assert len(callers) <= 2, (
        "replaces_processing=True has spread beyond the measurement paths; each one is a caller "
        f"that may strip every correction without the choke point objecting: {callers}")


# ---- the runtime split ------------------------------------------------------------------------

def test_the_runtime_facade_still_exports_everything_callers_use():
    """`runtime.py` was split into types / local / remote, and must stay a complete facade.

    Every caller in the repository says `from .runtime import X`. The split kept it that way on
    purpose -- a refactor that made seventy call sites move would be a rename dressed up as one --
    so the facade going incomplete is the failure mode, and it is silent until the one import
    nobody exercises.

    Checked against what the sources ACTUALLY import, not against a hand-written list, so a new
    call site is covered the day it is written.
    """
    import importlib

    runtime = importlib.import_module("corrector.runtime")
    # Parsed, not matched. A regex for "from .runtime import ..." also matches the sentence in
    # runtime.py's own comment that quotes it, and reported `and` as a missing export. Third time
    # on this branch that scanning source with a regex has found prose; the parser knows the
    # difference between an import and a mention of one.
    import ast

    wanted = set()
    for name in sorted(os.listdir(SRC)):
        if not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse(_source(name))):
            if isinstance(node, ast.ImportFrom) and node.module == "runtime" and node.level == 1:
                wanted.update(a.name for a in node.names)
    assert wanted, "nothing imports from .runtime; the scan has lost them"
    missing = sorted(n for n in wanted if not hasattr(runtime, n))
    assert not missing, f"the runtime facade no longer exports: {missing}"


def test_the_runtime_split_shares_no_rebindable_state():
    """None of the split modules may rebind a module-level global.

    This is what stopped `remote.py` being split (see docs/agent-todo.md D4): `from .other import
    _X` binds a COPY, so a `global _X` rebinding in one module leaves the others holding the old
    value with nothing raising. `runtime.py` had zero such globals, which is exactly why the split
    was safe -- and that property has to stay true or the split quietly becomes the bug.
    """
    import ast

    offenders = {}
    for name in ("runtime.py", "runtime_types.py", "runtime_local.py", "runtime_remote.py",
                 "remote_volume.py", "remote_profiles.py", "remote_telemetry.py",
                 "service_engine.py", "service_state.py"):
        tree = ast.parse(_source(name))
        found = {n for node in ast.walk(tree) if isinstance(node, ast.Global) for n in node.names}
        if found:
            offenders[name] = sorted(found)
    assert not offenders, (
        "a runtime module now rebinds module-level state; importing it elsewhere binds a copy and "
        f"the two diverge silently: {offenders}")


def test_the_service_holds_its_mutable_state_in_one_shared_object():
    """`remote.py` may not rebind a module-level global. Fifteen of them used to be the blocker.

    This is the same claim as the runtime guard above, made about the module that could not pass it
    until `service_state.py` existed: `_VOLUME_DB`, `_WANT_PLAYBACK`, `_TAP_CLIENTS`, `_FORMAT_*`
    and eleven others were each rebound from inside a function via `global`, which is fine in one
    file and silently wrong across two. `from .other import _VOLUME_DB` binds a COPY, so the
    appliance would go on playing at a master level one module had updated and the rest could not
    see -- the "two owners that diverge" failure this project keeps paying for, manufactured
    fifteen times over in the service that runs the user's stereo.

    An object is shared by REFERENCE, so `STATE.volume_db` is one slot from everywhere. That is the
    property being guarded, and it has to hold BEFORE the split, not be established by it.
    """
    import ast

    tree = ast.parse(_source("remote.py"))
    found = sorted({n for node in ast.walk(tree) if isinstance(node, ast.Global) for n in node.names})
    assert not found, (
        f"remote.py rebinds module-level state again: {found}. Put it on `STATE` in "
        f"service_state.py, or splitting this module reintroduces fifteen diverging copies.")


def test_a_typo_on_the_shared_state_raises_rather_than_inventing_a_field():
    """`ServiceState` is slotted, and that is load-bearing rather than tidy.

    Without slots, `STATE.volume_bd = -20` succeeds, creates a sixteenth piece of state that one
    writer updates and no reader ever sees, and the appliance plays at the old level. That is the
    very bug the object was introduced to prevent, reintroduced by a typo -- so the object refuses
    it at the line that writes it.
    """
    import pytest

    from corrector.service_state import STATE

    with pytest.raises(AttributeError):
        STATE.volume_bd = -20.0        # a plausible transposition of `volume_db`
    assert not hasattr(STATE, "volume_bd")


def test_the_service_state_module_stays_importable_from_anywhere():
    """It must import nothing from the package, or a split module importing it drags in a cycle.

    The point of `service_state.py` is that every module of a split `remote.py` can see the same
    object. A dependency on `plat`, `store` or `camilla` would make that import order-sensitive,
    and the one platform-dependent default (`capture`) is therefore filled in by `remote.py` at
    import rather than computed here.
    """
    import ast

    tree = ast.parse(_source("service_state.py"))
    relative = [n for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.level and n.module != "__future__"]
    assert not relative, (
        f"service_state.py now imports from the package: "
        f"{[n.module for n in relative]}. It is imported by everything; it may import nothing.")


def test_the_remote_facade_still_exports_everything_its_callers_import():
    """`remote.py` gave three clusters away; every name a caller says `remote.X` for must remain.

    The split is only allowed to be invisible if it IS invisible. Callers and tests say
    `remote.live_frames`, `remote._load_volume`, `remote.PLAY`; a move that made seventy call sites
    change would be a rename dressed up as a refactor, and one that silently dropped a name would
    be an `AttributeError` at whatever hour the endpoint using it is next called.

    Read with `ast`, not a regex: this repository's docstrings quote the very import lines being
    scanned for, and a regex has already reported the word `and` as a missing export by matching
    `runtime.py`'s own comment about `from .runtime import X`.
    """
    import ast
    import glob
    import os

    from corrector import remote

    def shadows_remote(fn):
        """True if `remote` names something else inside this function.

        `tests/test_runtime.py` binds `remote` to a `RemoteRuntime`, so `remote.profiles()` there
        is a method call on a runtime and not a reference to this module. Counting it reported
        three exports missing from a correct facade -- the same false positive this repository has
        paid for four times, wearing a new hat: a scan that matches on the NAME rather than on what
        the name is bound to.
        """
        args = fn.args
        for a in (args.posonlyargs + args.args + args.kwonlyargs
                  + ([args.vararg] if args.vararg else []) + ([args.kwarg] if args.kwarg else [])):
            if a.arg == "remote":
                return True
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == "remote":
                return True
            if isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
                if node.optional_vars.id == "remote":
                    return True
        return False

    wanted = set()
    for path in glob.glob(os.path.join(SRC, "*.py")) + glob.glob(os.path.join(ROOT, "tests", "test_*.py")):
        if os.path.basename(path) == "remote.py":
            continue
        try:
            tree = ast.parse(open(path, encoding="utf-8").read())
        except SyntaxError:                      # not ours to police
            continue
        skip = set()
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and shadows_remote(fn):
                skip.update(id(n) for n in ast.walk(fn))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "remote" and node.level == 1:
                wanted.update(a.name for a in node.names)
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id == "remote" and id(node) not in skip):
                wanted.add(node.attr)
    assert wanted, "nothing references remote's names; the scan has lost them"
    missing = sorted(n for n in wanted if not hasattr(remote, n))
    assert not missing, (
        f"the remote facade no longer exports: {missing}. Re-export it in remote.py, or the "
        f"split stopped being invisible to its callers.")


def test_there_is_exactly_one_playback_service_in_the_package():
    """A second `PlaybackService` is a second opinion about what the appliance is playing.

    The split gives several modules a reason to want the engine, and the cheap way to get one is to
    build it. Two of them means one module stops a stream the other still believes is running, and
    nothing raises -- the same divergence `service_state.py` exists to prevent, in the object that
    actually holds the audio.
    """
    import ast
    import glob
    import os

    builders = []
    for path in sorted(glob.glob(os.path.join(SRC, "*.py"))):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "PlaybackService"):
                builders.append(f"{os.path.basename(path)}:{node.lineno}")
    assert builders == ["service_engine.py:19"] or len(builders) == 1, (
        f"the package builds more than one PlaybackService: {builders}. Import `PLAY` from "
        f"service_engine instead -- an object is shared by reference, a constructor is not.")


def test_every_service_module_is_named_in_the_source_scan_list():
    """A new `remote_*.py` or `gui_*.py` must be listed, or the guards stop seeing its code.

    Four guards assert things about the SHAPE of the appliance service -- that every playback path
    invalidates the cached routing belief, that a splice starts from the running config, that only
    the engine's config builder configures a resampler. They scan `service_source()`. A module that
    is not in that list is not scanned, and the guards go on passing, which is the failure mode this
    repository has paid the most for: something that looks like protection and is not.
    """
    import glob
    import os

    from tests.split_modules import GUI_MODULES, SERVICE_MODULES

    for label, listed, patterns in (
            ("SERVICE_MODULES", SERVICE_MODULES, ("remote*.py", "service_*.py")),
            ("GUI_MODULES", GUI_MODULES, ("gui_*.py",))):
        on_disk = set()
        for pat in patterns:
            on_disk |= {os.path.basename(p) for p in glob.glob(os.path.join(SRC, pat))}
        missing = sorted(on_disk - set(listed))
        assert not missing, (
            f"these modules are not scanned by any shape guard: {missing}. Add them to "
            f"{label} in tests/split_modules.py.")
        gone = sorted(set(listed) - on_disk)
        assert not gone, f"{label} names files that do not exist: {gone}"


def test_no_test_patches_a_name_a_facade_only_re_exports():
    """Patching `remote.X` or `gui_imgui.X` for an `X` that lives elsewhere patches nothing.

    `remote.py` re-exports about seventy names so its callers did not have to move. That makes the
    facade a trap for tests: `monkeypatch.setattr(remote, "_resume_playback", stub)` rebinds the
    facade's copy, while `rebind_engines` -- which lives in `remote_play` and calls its own
    module-level name -- never sees it. The test then exercises the REAL function with a stub
    sitting unused beside it, and passes for the wrong reason.

    Seven such sites existed the day of the split. They failed loudly, which was luck: a stub that
    merely records calls would have passed silently. The rule is to patch the module that CALLS the
    function, which is usually the one that defines it -- and for `snapshot`, which imports its
    helpers into `remote_agent`, it is `remote_agent`.
    """
    import ast
    import glob
    import os

    from tests.split_modules import GUI_MODULES, SERVICE_MODULES

    # Both facades, because both were split and both trap the same way. `gui_imgui` caught one the
    # day `gui_hardware` came out: a tune test patched `gui_imgui.engine_routing` while
    # `_lf_source_channels`, newly next door, went on reading its own.
    elsewhere, owned, called_at_home = {}, {}, {}
    for facade, modules in (("remote", SERVICE_MODULES), ("gui_imgui", GUI_MODULES)):
      for name in modules:
        if name == facade + ".py":
            continue
        for node in ast.parse(_source(name)).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                owned.setdefault(name, set()).add(node.name)
                elsewhere[(facade, node.name)] = name
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(
                    node.targets[0], ast.Name):
                owned.setdefault(name, set()).add(node.targets[0].id)
                elsewhere[(facade, node.targets[0].id)] = name

    # A facade patch only misfires when the OWNING module calls the name itself: then the stub
    # changes some callers and not others, which is worse than changing none. `gui_core` re-exports
    # `RT` into `gui_imgui` and never calls it, so patching the facade reaches every caller there
    # is -- that re-export is deliberate and predates this split, and flagging it would be noise.
    for name in set(elsewhere.values()):
        tree = ast.parse(_source(name))
        uses = {x.id for x in ast.walk(tree) if isinstance(x, ast.Name)
                and isinstance(x.ctx, ast.Load)}
        called_at_home[name] = uses & owned.get(name, set())
    elsewhere = {k: v for k, v in elsewhere.items() if k[1] in called_at_home.get(v, ())}

    FACADES = ("remote", "gui_imgui")

    def patched(call, alias):
        """(facade, attribute) a call rebinds, or None. Covers both idioms used here."""
        f = call.func
        fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if fname == "setattr" and len(call.args) >= 2:
            tgt, attr = call.args[0], call.args[1]
            tname = tgt.attr if isinstance(tgt, ast.Attribute) else getattr(tgt, "id", "")
            if tname in alias and isinstance(attr, ast.Constant):
                return (alias[tname], attr.value)
        return None

    def also_patches_the_owner(scope, attr, owner_module):
        """True if this test patches the OWNING module too -- the careful form, not the trap.

        `tests/test_align.py` writes `gui_core.RT = gui_imgui.RT = lambda: FakeRT()`, which reaches
        every caller in both modules. Flagging that would be noise, and noisy guards get deleted.
        """
        stem = owner_module[:-3]
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                            and t.value.id == stem and t.attr == attr):
                        return True
            if (isinstance(n, ast.Call) and len(n.args) >= 2
                    and getattr(n.func, "attr", getattr(n.func, "id", "")) == "setattr"):
                tgt, a = n.args[0], n.args[1]
                tname = tgt.attr if isinstance(tgt, ast.Attribute) else getattr(tgt, "id", "")
                if tname == stem and isinstance(a, ast.Constant) and a.value == attr:
                    return True
        return False

    def aliases_of(tree):
        """Every local name bound to a facade module in this file, facade's own name included.

        `tests/test_no_write_on_render.py` says `from corrector import gui_imgui as g` and then
        `monkeypatch.setattr(g, "_apply_profile", ...)`. The first version of this guard matched on
        the literal module name and walked straight past it -- and that test then patched a stub
        onto the facade while the real `_apply_profile` ran in `gui_workers`. **A guard that can be
        evaded by `as` is a guard about spelling.**
        """
        out = {f: f for f in FACADES}
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    if a.name in FACADES and a.asname:
                        out[a.asname] = a.name
            elif isinstance(n, ast.Import):
                for a in n.names:
                    tail = a.name.rsplit(".", 1)[-1]
                    if tail in FACADES and a.asname:
                        out[a.asname] = tail
        return out

    offenders = []
    for path in sorted(glob.glob(os.path.join(ROOT, "tests", "test_*.py"))):
        tree = ast.parse(open(path, encoding="utf-8").read())
        alias = aliases_of(tree)
        scope_of = {}
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for n in ast.walk(fn):
                    scope_of.setdefault(id(n), fn)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                key = patched(node, alias)
                if key in elsewhere and not also_patches_the_owner(
                        scope_of.get(id(node), tree), key[1], elsewhere[key]):
                    offenders.append(f"{os.path.basename(path)}:{node.lineno} {key[0]}.{key[1]} "
                                     f"(lives in {elsewhere[key]})")
            # `remote.X = stub`, the save-and-restore idiom, is the same trap.
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                            and t.value.id in alias):
                        key = (alias[t.value.id], t.attr)
                        if key in elsewhere and not also_patches_the_owner(
                                scope_of.get(id(node), tree), key[1], elsewhere[key]):
                            offenders.append(
                                f"{os.path.basename(path)}:{node.lineno} {key[0]}.{key[1]} "
                                f"(lives in {elsewhere[key]})")
    assert not offenders, (
        "these tests patch a name that remote.py only re-exports, so the module that actually "
        "calls it never sees the patch:\n  " + "\n  ".join(offenders))


def test_no_module_uses_a_name_it_never_binds():
    """The `NameError` that only fires on one branch, caught before that branch is taken.

    Three of these were live in the package on 2026-08-29, each on a path the suite never drove:

    * `_follow_programme_format` ended with `sorted(active)` and `active` was not a name in it, so
      every successful programme-format change raised into `run`'s bare `except` -- the re-route
      happened and the appliance never said what it had switched to;
    * `_save_autosave_profile` used `sig` without computing it, so the whole body raised into its
      own bare `except` and the autosave that exists so an on-the-fly correction survives a quit
      **never ran**;
    * `runtime_remote.py` lost `import base64` in the D5 split on this branch, so **measuring the
      room from the desktop against the appliance returned no impulse responses at all** -- the
      caught NameError became the message "could not decode impulse responses: name 'base64' is not
      defined", which is honest and completely opaque about the cause. Reproduced in one call
      against the live appliance before and after the fix.

    None of the three is visible in a diff or a code read: each name looks exactly like a local
    assigned a few lines up under a different spelling. `symtable` is the compiler's own scope
    analysis, so this asks the question the interpreter will ask at runtime without waiting for the
    branch. `scripts/undefined-names.py` is the same check as a command.

    A bare `except` is what turns each of these from a crash into silence, which is why they lived
    so long -- but the fix is the name, not the `except`: swallowing is deliberate in all three.
    """
    import glob
    import os
    import subprocess
    import sys

    files = sorted(glob.glob(os.path.join(SRC, "*.py")))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "undefined-names.py")] + files,
                       capture_output=True, text=True)
    assert r.returncode == 0, (
        "a module uses a name it never binds -- it will raise NameError the first time that branch "
        f"runs:\n{r.stdout}{r.stderr}")


def test_a_refused_config_is_never_spawned_instead():
    """The choke point INVERTED on the one path where it mattered most.

    `set_config_json` refuses a config that would strip a correction, and it raised a plain
    `RuntimeError`. `Camilla.start` caught it with `except Exception: pass  # fall through to a
    full restart` -- so the engine was stopped and the refused config was spawned. The guard whose
    entire purpose is "playing on uncorrected is worse than not swapping" was, on that path, the
    thing that caused it.

    A transport failure genuinely should fall through: the engine may be dead and a respawn is the
    recovery. A refusal must not, because the config is the problem and restarting cannot fix it.
    `ConfigRefused` is what tells those apart.
    """
    import ast

    from corrector.camilla import ConfigRefused

    assert issubclass(ConfigRefused, RuntimeError), (
        "it must stay a RuntimeError so existing callers that catch one still do")

    tree = ast.parse(_source("camilla.py"))
    caught = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            names = [getattr(h.type, "id", getattr(getattr(h.type, "attr", None), "id", None))
                     for h in node.handlers]
            if any(n == "ConfigRefused" for n in names):
                caught.append(node.lineno)
    assert len(caught) >= 2, (
        f"only {len(caught)} site(s) distinguish a refusal from a transport failure; both "
        f"`start` and `start_config` fall through to a respawn and both need it")

    src = _source("camilla.py")
    assert "raise ConfigRefused(" in src, "the choke point no longer raises the distinct type"
    assert "raise RuntimeError(\"refusing to apply" not in src, (
        "a refusal raised as a plain RuntimeError is caught by the fall-through again")


def test_the_choke_point_also_runs_before_a_fresh_spawn():
    """It guarded hot-swaps only, and a fresh spawn is the path that plays after a reboot.

    `config_problems` had exactly one production caller -- inside `set_config_json` -- and
    `Camilla.start` only attempts the websocket when NOTHING but the master gain changed. Every
    real content change went to `stop()` + `_spawn`, which wrote YAML and checked nothing. So the
    boot resume, every profile change and every secondary-engine build bypassed the guard whose
    bug ("a channel that WAS corrected and now is not") has shipped three times.
    """
    import ast

    tree = ast.parse(_source("camilla.py"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_spawn")
    body = ast.unparse(fn)
    assert "config_problems(" in body, (
        "_spawn does not consult the choke point, so a fresh start is unguarded")
    i, j = body.index("config_problems("), body.index("write_config(")
    assert i < j, "the config is written to disk before it is checked"
