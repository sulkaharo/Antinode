"""The Routing tab describes the instance it is CONFIGURING, not the one that is playing.

Reported: "when Mac is selected, the new 7.1 settings have spilled to the Mac side even though
these should be entirely separate settings domains".

`U.layout` follows the ENGINE by design -- `_adopt_engine_layout` keeps it on the machine that
drives the speakers, because Measure and Playback both want that. Routing configures a different
instance, so reading the engine's layout there put two machines behind one variable: with the Pi
as the engine and the Mac being configured, the setup combo read 7.1 from the Pi and the routing
autoshaper grew the Mac's config to match.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector import layouts  # noqa: E402
from corrector.gui_feat_routing import shown_layout  # noqa: E402


def test_the_layout_shown_is_the_one_the_config_actually_has():
    for key in layouts.keys():
        cfg = layouts.to_hardware(key)
        assert shown_layout(cfg) == key, (
            f"a {key} routing was described as {shown_layout(cfg)!r}")


def test_the_engines_layout_does_not_describe_another_instances_routing():
    """The fault: the Pi is 7.1, the Mac being configured is 2.0."""
    from corrector.gui_core import U
    before = U.layout
    try:
        U.layout = "7.1"                       # the engine, adopted by the background loop
        mac = layouts.to_hardware("2.0")       # the instance on screen
        assert shown_layout(mac) == "2.0", (
            "the Routing tab described the Mac's stereo routing using the Pi's 7.1")
    finally:
        U.layout = before


def test_with_no_routing_loaded_it_falls_back_rather_than_crashing():
    from corrector.gui_core import U
    before = U.layout
    try:
        U.layout = "5.1"
        assert shown_layout(None) == "5.1"
    finally:
        U.layout = before


def test_choosing_a_layout_for_another_instance_leaves_the_engines_alone():
    """`_apply_layout` writes U.layout, which is the engine's. Not while configuring elsewhere."""
    from corrector.gui_core import U
    from corrector.gui_feat_routing import _apply_layout
    keep = (U.layout, U.hw_host, U.remote_host, U.hw)
    try:
        U.layout, U.hw_host, U.remote_host = "7.1", "", "antinode.local"
        _apply_layout("2.0")               # configuring THIS computer, engine is the Pi
        assert U.layout == "7.1", "picking a layout for the Mac changed the engine's setup"
        assert shown_layout(U.hw) == "2.0", "the configured instance did not get the new layout"
    finally:
        U.layout, U.hw_host, U.remote_host, U.hw = keep


def test_choosing_a_layout_for_the_engine_itself_still_updates_it():
    """The guard must not make the engine's own layout unchangeable."""
    from corrector.gui_core import U
    from corrector.gui_feat_routing import _apply_layout
    keep = (U.layout, U.hw_host, U.remote_host, U.hw)
    try:
        U.layout, U.hw_host, U.remote_host = "2.0", "antinode.local", "antinode.local"
        _apply_layout("5.1")
        assert U.layout == "5.1"
    finally:
        U.layout, U.hw_host, U.remote_host, U.hw = keep
