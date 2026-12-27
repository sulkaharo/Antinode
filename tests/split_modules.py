"""The source of a split-up module, as one text — for the guards that scan its SHAPE.

Several guards here assert things about the SHAPE of the appliance service: that every playback
path invalidates the cached routing belief, that a surgical splice starts from the running config,
that nothing outside the engine's config builder configures a resampler. They were written when the
service was one file and scanned `inspect.getsource(remote)`.

**After the split, that scan is the dangerous kind of wrong**: it still succeeds, still returns
real source, and now covers a fraction of the service. A guard that quietly stops looking at the
code it was written for is this repository's most expensive failure mode -- 325 of 766 tests were
in that state until 2026-08-29, printing PASS while never running. A scan narrowing from nine
modules to one is the same thing wearing a smaller hat.

So the module lists live here, once, and
`test_config_paths.py::test_every_service_module_is_named_in_the_source_scan_list` fails when a
module appears that they do not name.

**Two of these lists exist because the same trap was walked into twice.** The service guards went
blind when `remote.py` became nine modules; a week's worth of paragraphs later, `test_align.py`'s
display-reference guard went blind the moment the curve code left `gui_imgui.py`. The second was
caught only because the first had already been given a red test.
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src", "corrector")

#: Every module the appliance service was split into, in dependency order (bottom first). A new
#: `remote_*.py` must be added here, or the guards that scan the service stop seeing it.
SERVICE_MODULES = (
    "service_state.py", "service_engine.py",
    "remote_base.py", "remote_volume.py", "remote_profiles.py", "remote_telemetry.py",
    "remote_play.py", "remote_srcfmt.py", "remote_measure.py", "remote_agent.py",
    "remote.py",
)


def service_source() -> str:
    """Every line of the appliance service, concatenated. Read from disk, not `inspect`.

    `inspect.getsource(module)` would need each module imported and would silently return only the
    one asked for; reading the named files makes the coverage explicit and reviewable.
    """
    out = []
    for name in SERVICE_MODULES:
        with open(os.path.join(SRC, name), encoding="utf-8") as fh:
            out.append(f"# ==== {name} ====\n" + fh.read())
    return "\n".join(out)


#: The desktop app's modules, in dependency order (bottom first). `gui_imgui.py` is still the
#: largest and is being split the same way `remote.py` was; `gui_plots.py` is the first piece out,
#: taking the seam `gui_imgui.__getattr__` has named since the feature tabs were extracted.
GUI_MODULES = (
    "gui_theme.py", "gui_util.py", "gui_icons.py", "gui_widgets.py", "gui_core.py",
    "gui_hardware.py", "gui_data.py", "gui_plots.py", "gui_workers.py", "gui_imgui.py",
    "gui_feat_correct.py", "gui_feat_diagnose.py", "gui_feat_measure.py", "gui_feat_playback.py",
    "gui_feat_profiles.py", "gui_feat_remote.py", "gui_feat_routing.py", "gui_feat_suite.py",
)


def gui_source(*names: str) -> str:
    """Every line of the desktop app, or of the modules named. Same reasoning as `service_source`.

    Most callers want the default: a guard that asks "does any curve path level itself by hand?"
    is asking about the whole app, and the answer stopped being in one file on 2026-08-29.
    """
    out = []
    for name in (names or GUI_MODULES):
        with open(os.path.join(SRC, name), encoding="utf-8") as fh:
            out.append(f"# ==== {name} ====\n" + fh.read())
    return "\n".join(out)
