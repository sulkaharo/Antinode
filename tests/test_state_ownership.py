"""Every persisted desktop setting must be classified, and the appliance's facts must not grow.

The bug class this exists for is the one the user has reported most often, in six separate
sessions, always in different clothes:

* 2026-07-29 "I've selected the USB device for output multiple times now for the Pi, but it keeps
  reverting to loopback"
* 2026-08-02 "the remote doesn't list a profile as selected, implying that's not persisted on the
  Pi" -- a "Pi persistence refactor" was implemented that day, and it came back twice more
* 2026-08-15 "I switch to the 5.1 correction, then restart and the profile reverts to the 2.1
  profile"
* 2026-08-22 "the web remote shows the correct 5.1 correction profile as active, the Mac app keeps
  showing the 2.1 bass profile"
* 2026-08-22 "when I open the mac app and go to the playback tab, it applies local settings to the
  PI. I just opened the view and it changed the volume"

One mechanism underneath all of them. `gui_imgui._save_settings` writes the DESKTOP's
`~/.corrector/settings.json`, and eight of its keys are facts about the appliance rather than
preferences of the client: `layout`, `n_channels`, `volume`, `makeup`, `loudness`, `loudness_ref`,
`play_mode`, `active_profile`. They are not namespaced by target host. `_apply_settings` restores
them at launch, and `gui_imgui.py`'s Playback composer builds a fifteen-field `Playback` out of
them and sends the lot to whatever the desktop is connected to. So a desktop that has ever driven a
local engine carries local values, and imposes them on the appliance the next time it starts.

One field has been fixed properly -- the master volume now ADOPTS the engine's level rather than
imposing the desktop's. The rest have not, and that rearguard action is fought once per field,
which is why the report keeps returning.

**What this file is and is not.** It does not fix the class; that is docs/agent-todo.md D3, and it
is a refactor. It stops the class GROWING while D3 is done, which is the cheap half and the half
that matters between sessions: a new persisted key must be classified by the person adding it, and
the debt list of appliance facts still living on the desktop can only shrink.

See AGENTS.md, "Where state lives, and who owns it", for the three-way classification these lists
encode.
"""
from __future__ import annotations

import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#: `_save_settings` moved to `gui_data.py` when `gui_imgui.py` was split. This guard follows the
#: FUNCTION rather than the file, because a guard pinned to a filename goes quietly green when the
#: code it is about moves next door -- which is the failure mode this repository has paid for most
#: (see tests/split_modules.py).
def _gui_settings_source() -> str:
    from tests.split_modules import gui_source
    return gui_source()

#: Genuine desktop preferences: they describe THIS machine or a design not yet applied, they are
#: meaningless on the appliance, and they must never travel to it.
DESKTOP_ONLY = {
    # Where the mic and the local devices are, on this machine.
    "in_name", "out_name", "pcap_name", "pout_name", "cal_path", "mic_on_player",
    "win_loopback",
    # Which appliance this desktop last talked to, and how it behaves while talking to it.
    "remote_host", "auto_rebuild",
    # Design parameters: inputs to the next correction, not properties of the running one.
    "target_sel", "max_boost", "pair_match", "lf_algo", "driver", "realization", "par_phase",
    "probe_max_dbfs",
    # Measurement and display references, used while designing and plotting on this machine.
    "listen_m", "dist_override", "spl_ref",
}

#: Facts about the APPLIANCE that are still persisted on the desktop and restored at launch. This
#: is a debt list, not a design. It may only shrink: when docs/agent-todo.md D3 moves one of these
#: to the appliance, delete it from here and `test_the_debt_list_is_honest` will confirm it is
#: really gone rather than merely renamed.
APPLIANCE_FACTS_STILL_ON_THE_DESKTOP = {
    "layout",           # which speaker layout the appliance is playing
    "n_channels",       # how wide its routing is
    "volume",           # its master fader, which also has a physical knob on it
    "makeup",           # folded into the same gain as the fader
    "loudness",         # an engine filter, on or off
    "loudness_ref",     # that filter's reference level
    "play_mode",        # whether it is playing corrected, passthrough or stopped
    "active_profile",   # WHICH correction it is playing
}


def _persisted_keys() -> set:
    """The keys `_save_settings` writes, read from the source rather than by calling it.

    Statically, because calling it needs a populated `U` and an imgui context, and because the
    question here is what the code COMMITS to persisting -- which is a property of the source.
    """
    tree = ast.parse(_gui_settings_source())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_save_settings":
            for call in ast.walk(node):
                if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "save_settings":
                    assert call.args and isinstance(call.args[0], ast.Dict), \
                        "save_settings is no longer called with a dict literal; this guard reads " \
                        "the source, so it needs updating alongside whatever replaced it"
                    keys = {k.value for k in call.args[0].keys if isinstance(k, ast.Constant)}
                    assert len(keys) == len(call.args[0].keys), \
                        "a non-literal key in the settings dict: it cannot be classified here, " \
                        "which is itself the problem this guard exists to prevent"
                    return keys
    raise AssertionError("_save_settings not found in any gui_* module")


def test_every_persisted_desktop_setting_is_classified():
    """A new key in settings.json must be declared a desktop preference or an appliance fact.

    Not bureaucracy: every instance of this bug class began as a field somebody added to `U` and
    persisted without asking which machine owns it. The question has to be answered when the field
    is added, because by the time the symptom arrives -- a volume that moved when a tab opened -- it
    is fifteen fields away from the code that caused it.
    """
    unclassified = sorted(_persisted_keys() - DESKTOP_ONLY - APPLIANCE_FACTS_STILL_ON_THE_DESKTOP)
    assert not unclassified, (
        "new persisted setting(s) with no stated owner: " + ", ".join(unclassified)
        + ". Decide which machine owns each (AGENTS.md, 'Where state lives'): a desktop preference "
          "goes in DESKTOP_ONLY and must never travel; an appliance fact belongs on the appliance, "
          "and until it lives there it goes in APPLIANCE_FACTS_STILL_ON_THE_DESKTOP with an entry "
          "in docs/agent-todo.md D3.")


def test_the_debt_list_is_honest():
    """Every key claimed as outstanding debt is really still being written by the desktop.

    Without this the list rots in the comfortable direction: a field gets moved to the appliance,
    nobody prunes the entry, and the list overstates the problem until somebody trusts it and
    "fixes" a field that was fixed a year ago. It also forces the pruning to be deliberate -- the
    test goes red the moment a debt key stops being persisted, which is exactly when someone should
    be recording in the todo that D3 advanced.
    """
    keys = _persisted_keys()
    settled = sorted(APPLIANCE_FACTS_STILL_ON_THE_DESKTOP - keys)
    assert not settled, (
        "these appliance facts are no longer persisted by the desktop, so the debt list is stale: "
        + ", ".join(settled)
        + ". Remove them from APPLIANCE_FACTS_STILL_ON_THE_DESKTOP and record the progress under "
          "D3 in docs/agent-todo.md.")


def test_the_desktop_still_owns_something():
    """A sanity check on the parser, so the two lists above cannot both pass by matching nothing.

    `_persisted_keys` reads the source; a refactor that renames `save_settings` or builds its dict
    programmatically would make it return an empty set, and every assertion here would pass
    vacuously. That is the failure mode this whole branch is about.
    """
    keys = _persisted_keys()
    assert len(keys) >= 20, f"only {len(keys)} persisted keys found; the parser has lost the dict"
    assert "remote_host" in keys, "the parser is not reading _save_settings' real dict"


def test_passthrough_does_not_write_down_the_bus_parameters_as_constants():
    """`start("passthrough", 48000, 2, ...)` asserted three facts it should have asked for.

    This is the class of bug D3 fixed for `fs`, left behind in three call sites. Every number is
    something a machine already owns:

      * **fs** -- the bus carries whatever the programme produces. AirPlay is 44.1 kHz and
        shairport cannot be told otherwise. Handing CamillaDSP 48000 for a 44.1 kHz bus makes it
        resample by 8.8%, so everything plays sharp and fast, or fails the open outright.
      * **in_channels** -- left at `Camilla.start`'s default of 2 while this appliance's bus is
        EIGHT channels wide. Asking an 8-channel cable for two is the snd-aloop pin mismatch that
        this project already has a name for.
      * **out_channels** -- a HARDWARE width, not a strip count. A sub on channel 0 of a stereo
        card still needs a 2-channel stream.

    Inert while everything is 48 kHz stereo, and wrong the first time it is not -- which is
    exactly what "a field that is both machines' is the bug" means.
    """
    import ast
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("src/corrector/remote.py", "src/corrector/runtime_local.py"):
        with open(os.path.join(root, rel), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if not (isinstance(f, ast.Attribute) and f.attr == "start"):
                continue
            if not (node.args and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "passthrough"):
                continue
            # AST, not grep: the docstrings around these call sites quote the very literals this
            # is looking for, and this repo has paid four times for a regex that could not tell a
            # call from a sentence about one.
            for i, arg in enumerate(node.args[1:3], start=1):
                assert not isinstance(arg, ast.Constant), (
                    f"{rel}: passthrough start() argument {i + 1} is the literal "
                    f"{arg.value!r}; derive it from the device that owns it")


def test_the_appliances_passthrough_asks_the_bus_and_the_card():
    """...and specifically asks the right owner for each of the three."""
    import inspect
    from corrector import remote_play
    src = inspect.getsource(remote_play.passthrough_params)
    body = src.split('"""')[2]          # past the docstring, which names all of these in prose
    assert "bus_params" in body, "fs and in_channels must come from the tee's bus"
    assert "_card_out_channels" in body, "out_channels is the CARD's width"

    fs, och, ich = remote_play.passthrough_params()
    assert isinstance(fs, int) and fs > 0
    assert isinstance(och, int) and och >= 1
    assert isinstance(ich, int) and ich >= 1


def test_no_service_loop_swallows_an_exception_in_silence():
    """A handler inside a service LOOP must say something, or a permanent fault is invisible.

    This is the mechanism behind the dead watchdog, not a style complaint. That function was a
    closure inside a 160-line `run()` whose `except Exception: pass` ate everything; it shipped
    unable to fire, and for weeks a disabled watchdog and a healthy servo produced identical
    logs -- which is to say, nothing.

    Scoped to handlers inside a `while`/`for` in the service modules, deliberately. A handler on a
    one-shot request path fails that request and the caller sees it. A handler inside a loop
    disables that loop's function for the LIFE OF THE PROCESS.

    **Silence is sometimes right, and the exemption is explicit rather than absent.** The broker
    probe in `homeassistant.py` and the input-node walk in `knob.py` both expect most attempts to
    fail -- "no broker on this host" is the normal answer for every candidate but one -- and
    reporting them would print failures on every SUCCESS. Those carry a comment saying so, and
    this test reads it. A handler that is silent for a reason states the reason; a handler that is
    silent by accident is what this catches.
    """
    import ast
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pkg = os.path.join(root, "src", "corrector")
    MODULES = ["remote.py", "remote_base.py", "remote_play.py", "remote_srcfmt.py",
               "remote_telemetry.py", "remote_volume.py", "remote_profiles.py",
               "remote_measure.py", "remote_agent.py", "arbiter.py", "feeder.py",
               "homeassistant.py", "knob.py", "busmeter.py"]
    offenders = []
    for fn in MODULES:
        path = os.path.join(pkg, fn)
        if not os.path.exists(path):
            continue
        src = open(path, encoding="utf-8").read()
        lines = src.splitlines()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.While, ast.For)):
                continue
            for h in ast.walk(node):
                if not isinstance(h, ast.ExceptHandler):
                    continue
                if not all(isinstance(st, (ast.Pass, ast.Continue, ast.Break))
                           or (isinstance(st, ast.Return) and st.value is None)
                           for st in h.body):
                    continue
                # An explicit exemption: a comment inside the handler saying it is on purpose.
                body = "\n".join(lines[h.lineno - 1:h.body[-1].lineno])
                if "silent" in body.lower() and ("deliberate" in body.lower()
                                                 or "on purpose" in body.lower()):
                    continue
                offenders.append(f"{fn}:{h.lineno}")
    assert not offenders, (
        "these handlers sit inside a service loop and swallow in silence, so a permanent fault "
        "there is indistinguishable from a healthy one: " + ", ".join(offenders)
        + ". Either call swallowed(where, e), or say in a comment that the silence is deliberate "
          "and why.")
