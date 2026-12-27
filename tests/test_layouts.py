"""Named speaker setups, and the settings they are the single source of truth for.

The point under test: picking "5.1" must mean the same thing to measurement, bass
management, routing and the graph labels — previously those were assembled from a channel
count, a checkbox and a sub-channel number that could disagree.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest                   # noqa: E402

from corrector import layouts   # noqa: E402


def test_registry_is_sane():
    for key, lay in layouts.LAYOUTS.items():
        assert lay.key == key
        assert lay.n_channels == len(lay.channels)
        assert lay.mains(), f"{key} has no main speakers"
        for i in range(lay.n_channels):
            assert lay.label(i)
            assert lay.role(i) in ("main", "sub")
    # Keys land in settings.json, so the ones that exist today must never vanish.
    assert {"2.0", "2.1", "5.1"} <= set(layouts.keys())


def test_five_one_is_smpte_order():
    """Channel 3 of a 5.1 stream IS the LFE, on the wire and in every multichannel WAV.
    Putting the sub anywhere else would route bass to a rear speaker the day a real 5.1
    source is connected."""
    lay = layouts.get("5.1")
    assert [l for l, _r in lay.channels] == ["FL", "FR", "C", "LFE", "RL", "RR"]
    assert lay.sub_channel == 3
    assert lay.mains() == [0, 1, 2, 4, 5]


def test_two_one_keeps_the_historic_sub_channel():
    """2.1 predates the picker with the sub on channel 2; the layout must agree with every
    existing profile and settings file."""
    lay = layouts.get("2.1")
    assert lay.sub_channel == 2 and lay.n_channels == 3


def test_measure_groups_cover_every_channel_alone():
    lay = layouts.get("5.1")
    assert lay.measure_groups() == [[0], [1], [2], [3], [4], [5]]
    assert lay.measure_groups(mixed=True)[-1] == [0, 1]
    assert layouts.get("2.0").measure_groups(mixed=True) == [[0], [1], [0, 1]]


def test_infer_maps_legacy_settings_onto_names():
    """Settings older than the picker carry (count, checkbox, sub channel); nobody's setup
    may change meaning on upgrade."""
    assert layouts.infer(2) == "2.0"
    assert layouts.infer(3, bass_enabled=True, sub_channel=2) == "2.1"
    assert layouts.infer(4) == "4.0"
    assert layouts.infer(6, bass_enabled=True, sub_channel=3) == "5.1"
    # Anything the old UI could express but no name describes stays custom.
    assert layouts.infer(3, bass_enabled=False) == layouts.CUSTOM
    assert layouts.infer(8) == layouts.CUSTOM


def test_to_hardware_builds_a_valid_config_with_roles():
    from corrector.hardware import HardwareConfig
    cfg = layouts.to_hardware("5.1")
    assert isinstance(cfg, HardwareConfig)
    assert cfg.problems() == [], cfg.problems()
    assert cfg.inputs == cfg.outputs == 6
    st = {s.name: s for s in cfg.strips}
    assert st["LFE"].role == "sub"
    assert st["FL"].role == "main"
    assert 3 in cfg.measured_outputs()
    unknown = layouts.to_hardware("no-such-layout")
    assert unknown.outputs == 2, "an unknown key must fall back to stereo, not crash"


def test_bass_managed_layout_has_a_stereo_source_not_a_phantom_input():
    """The reported confusion: picking 2.1 grew a third INPUT. A 2.1 system plays a stereo
    source and derives the sub, so it has two inputs, not three."""
    cfg = layouts.to_hardware("2.1")
    assert cfg.inputs == 2, "2.1 must take a stereo source, not a phantom third input"
    assert cfg.outputs == 3
    st = {s.name: s for s in cfg.strips}
    # The sub is summed from both mains and low-passed; the mains are high-passed.
    assert sorted(x.input for x in st["SUB"].sends) == [0, 1]
    assert st["SUB"].lowpass is not None and st["SUB"].highpass is None
    assert st["FL"].highpass is not None and [x.input for x in st["FL"].sends] == [0]


def test_discrete_layout_maps_each_output_to_its_own_source_channel():
    """5.1 carries a real LFE, so every output takes its own input by index -- RL is input 4,
    not "the fourth main". A regression here silently sent rears to the wrong source."""
    cfg = layouts.to_hardware("5.1")
    st = {s.name: s for s in cfg.strips}
    assert [x.input for x in st["RL"].sends] == [4]
    assert [x.input for x in st["RR"].sends] == [5]
    assert [x.input for x in st["LFE"].sends] == [3]
    assert st["LFE"].lowpass is None, "a discrete LFE is band-limited at the source"


def test_titles_align_with_keys_plus_custom():
    assert len(layouts.titles()) == len(layouts.keys()) + 1
    assert layouts.titles()[-1].startswith("custom")


def test_apply_layout_makes_the_settings_agree():
    """The GUI-side application point: count, sub channel and bass default all follow the
    layout, and custom leaves the count alone."""
    from corrector import gui_imgui as g
    g._apply_layout("5.1")
    assert (g.U.layout, g.U.n_channels, g.U.bass_enabled, g.U.sub_channel) == \
        ("5.1", 6, True, 3)
    g._apply_layout("2.0")
    assert (g.U.n_channels, g.U.bass_enabled) == (2, False)
    g.U.n_channels = 7
    g._apply_layout(layouts.CUSTOM)
    assert g.U.n_channels == 7, "custom must keep the user's channel count"
    g._apply_layout("2.0")                        # leave shared state tidy


def test_group_labels_follow_the_layout():
    from corrector import gui_imgui as g
    g._apply_layout("5.1")
    assert g._group_label([3]) == "LFE"
    assert g._group_label([0, 1]) == "FL+FR"
    g._apply_layout("2.0")
    assert g._group_label([0, 1]) == "FL+FR"


def test_layout_is_persisted_and_inferred_on_restore():
    """The settings writer stores the key; the reader infers one for files that predate it."""
    from tests.split_modules import gui_source

    # The whole app, not `gui_imgui.py`: `_save_settings` moved to `gui_data` with the split, and a
    # scan pinned to a filename goes quietly green when its subject moves next door.
    src = gui_source()
    assert '"layout": U.layout' in src, "the layout is not saved"
    assert "layouts.infer(" in src, "old settings files would lose their setup"


def test_applying_a_layout_rebuilds_the_configured_instances_routing():
    """Picking a layout must lay out the strips there and then -- the user expected Routing to
    change on selection. It rebuilds whichever instance is being configured, local OR remote:
    the speaker-setup picker lives in Routing precisely so a remote Pi's layout can be set, and
    the device selection carries across the rebuild rather than being wiped."""
    from corrector import gui_imgui as g
    saved = (g.U.hw, g.U.hw_host, g.U.layout)
    try:
        g.U.hw_host = ""                          # configuring this computer
        g.U.hw = layouts.to_hardware("2.0")
        g._apply_layout("2.1")
        assert g.U.hw is not None
        assert g.U.hw.outputs == 3 and g.U.hw.inputs == 2
        assert any(s.role == "sub" for s in g.U.hw.strips)
        assert g.U.hw_dirty
        # A remote instance IS rebuilt now -- and the chosen devices survive the change.
        g.U.hw_host = "pi.local:8080"
        g.U.hw.capture_device = "plughw:Loopback,1,0"
        g.U.hw.playback_device = "hw:Audio"
        g._apply_layout("5.1")
        assert g.U.hw.outputs == 6, "applying a layout must rebuild a remote instance too"
        assert g.U.hw.capture_device == "plughw:Loopback,1,0", "device selection was wiped"
        assert g.U.hw.playback_device == "hw:Audio"
    finally:
        g.U.hw, g.U.hw_host, g.U.layout = saved


def test_selected_routing_is_engaged_for_playback():
    """The user's expectation: the routing you just picked is what plays. Picking a named
    setup engages the strips path (hw.enabled), so playback goes through the configured
    routing rather than the legacy stereo-fold recipe -- which silently mishandles a discrete
    5.1's real LFE. Now that the strips compiler also folds in LF mode-nulling, this holds for
    EVERY named layout, including stereo with LF mode control on (no measured-path exception).
    """
    from corrector import gui_imgui as g
    saved = (g.U.hw, g.U.hw_host, g.U.layout, g.U.lfmode_enabled)
    try:
        g.U.hw_host = ""
        for lfm in (False, True):
            g.U.lfmode_enabled = lfm
            for key in ("5.1", "7.1", "2.1", "2.0"):
                g._apply_layout(key)
                assert g.U.hw.enabled, (
                    f"{key} (lfmode={lfm}): selected routing was not engaged for playback")
    finally:
        g.U.hw, g.U.hw_host, g.U.layout, g.U.lfmode_enabled = saved


def test_frequency_response_channels_get_distinct_colours():
    """The regression: colours were keyed on the label strings "L"/"R", which the named
    layouts changed to "FL"/"FR", so every channel fell through to one accent colour and the
    Measure plot went all-blue. Colour is by POSITION now."""
    from corrector import gui_imgui as g
    from corrector.gui_imgui import PAL
    # A 5.1 set of labels: five mains plus the LFE, all distinct, plus the summed pair green.
    labels = ["FL", "FR", "C", "LFE", "RL", "RR"]
    cols = [g._chan_color(i, lab) for i, lab in enumerate(labels)]
    assert len(set(cols)) >= 5, f"channels collapsed to too few colours: {cols}"
    assert all(c in PAL for c in cols), f"a channel colour is not in the palette: {cols}"
    assert g._chan_color(9, "FL+FR") == "LR", "a summed group should read as the mix (green)"
    # Every colour in the cycle must be a real palette entry.
    assert all(c in PAL for c in g._CHAN_COLS)
    # The label-keyed map that caused the bug must be gone.
    from tests.split_modules import gui_source

    # The whole app, not `gui_imgui.py`: `_save_settings` moved to `gui_data` with the split, and a
    # scan pinned to a filename goes quietly green when its subject moves next door.
    src = gui_source()
    assert 'cmap = {"L": "L"' not in src, "the label-keyed colour map is back"


def test_layouts_module_is_not_fingerprinted():
    """Renaming a channel label must not mark every profile stale — the numbers a layout
    feeds a design are stored in the profile itself."""
    from corrector.fingerprint import DESIGN_MODULES
    assert "layouts.py" not in DESIGN_MODULES


def test_the_two_bass_sum_paths_agree_for_every_layout():
    """A routing built from the registry and one built by bass-managing a config must MATCH.

    They did not. `HardwareConfig.bass_manage_sub` followed -20*log10(n) -- the voltage-preserving
    rule, arrived at from a measurement on the reference appliance -- and `layouts.to_hardware`
    emitted a flat -6.0 dB whatever the count. Right for the 2.1 it was written against (-6.02 dB,
    which no ear distinguishes), and **+3.5 dB on a 3.1, +6.0 dB on a 4.1**: the same shape as this
    project's recurring class, a constant correct for the one configuration it was written for and
    silently wrong for every wider one.

    Asserted as AGREEMENT rather than against a table of numbers on purpose. A table is a third
    copy of the rule and would have to be edited in step with it; agreement stays true if the rule
    itself is ever revised, and goes red the moment a second opinion appears.
    """
    import math

    from corrector.hardware import bass_sum_gain_db

    for key in layouts.LAYOUTS:
        lay = layouts.get(key)
        if lay is None or not lay.bass_managed:
            continue                       # discrete LFE: one send at its own level, no sum
        cfg = layouts.to_hardware(key)
        sub = next(s for s in cfg.strips if s.role == "sub")
        n = len(sub.sends)
        want = bass_sum_gain_db(n)
        assert n == lay.source_channels, (
            f"{key}: the sub sums {n} inputs but the source has {lay.source_channels}")
        for send in sub.sends:
            assert send.gain_db == want, (
                f"{key}: the registry sums {n} mains at {send.gain_db} dB while the bass-management "
                f"path uses {want} dB. Two owners for one rule, which is how a 4.1 got +6 dB of sub.")
        # ...and the rule is the voltage-preserving one, not the power-preserving one.
        assert want == pytest.approx(-20.0 * math.log10(n), abs=0.05), (
            f"{key}: {want} dB is not -20*log10({n}); -10*log10(n) is for INCOHERENT sources and "
            f"put roughly 14 dB of extra level into this appliance's sub when it was used")


def test_a_wider_bass_managed_layout_sums_quieter_than_a_narrower_one():
    """The behavioural half: more mains into one sub must mean less gain each, monotonically.

    The agreement test above would still pass if both paths were changed to the same wrong
    constant. This one fails on any flat value, whatever it is -- which is the defect that
    shipped. And it compares 2.1 against 4.1, where the difference is 6 dB and unmistakable,
    rather than two cases whose answers round to the same number.
    """
    def sub_gain(key):
        cfg = layouts.to_hardware(key)
        return next(s for s in cfg.strips if s.role == "sub").sends[0].gain_db

    two, three, four = sub_gain("2.1"), sub_gain("3.1"), sub_gain("4.1")
    assert two > three > four, (
        f"2.1 {two} dB, 3.1 {three} dB, 4.1 {four} dB -- a flat constant, so a wider system "
        f"over-drives its sub by the whole difference")
    assert two - four == pytest.approx(6.0, abs=0.1), (
        f"doubling the mains should halve the voltage twice: {two} dB vs {four} dB")
