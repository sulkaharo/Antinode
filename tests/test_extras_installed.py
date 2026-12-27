"""The declared optional extras must actually be importable in a dev checkout.

`install.py` installs `hw,gui,ha` on a desktop and drops `gui` only under ANTINODE_HEADLESS, so on
a machine that can run the desktop app those imports are a promise the environment makes. When
they are missing the suite reports a bare `ModuleNotFoundError` from deep inside an unrelated test
-- `test_gui.py::test_frame_rate_idling_is_off_while_playing`, `test_align.py`, `test_runtime.py`
-- which reads as environment noise and gets skipped over.

It was, four times, on 2026-09-20. The same missing package was also why the desktop app would not
launch at all, reported separately as "the app won't open when I run the startup script". Five red
tests were pointing straight at it and none of them SAID so.

So this test exists to say so. It is not testing our code; it is testing that the failure has a
name and a remedy attached to it.
"""
import importlib
import os
import sys

import pytest

#: extra -> the module it is there to provide, as pyproject.toml declares them.
EXTRAS = {
    "hw": "sounddevice",
    "gui": "imgui_bundle",
    "ha": "paho.mqtt",
}

FIX = 'uv pip install --python .venv/bin/python -e ".[hw,gui,ha]"'


@pytest.mark.parametrize("extra,module", sorted(EXTRAS.items()))
def test_the_declared_extra_is_importable(extra, module):
    if os.environ.get("ANTINODE_HEADLESS") and extra == "gui":
        pytest.skip("ANTINODE_HEADLESS: install.py deliberately omits the gui extra")
    if sys.platform.startswith("linux") and os.path.exists("/proc/device-tree/model"):
        pytest.skip("appliance: extras are installed selectively there")
    try:
        importlib.import_module(module)
    except ModuleNotFoundError:
        pytest.fail(
            f"the '{extra}' extra is declared in pyproject.toml but {module!r} is not installed.\n"
            f"This is why the desktop app will not launch and why several unrelated tests report\n"
            f"ModuleNotFoundError. Fix it with:\n\n    {FIX}\n")
