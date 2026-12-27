"""The STAGE view: which speaker is where, which ones are driven, and how loud each one is.

The panel draws every speaker of the routing at its position around the listener, lit by its own
output level, with a dot for the energy-weighted direction of the mains. Three facts cross from the
service into the C renderer to make that picture, and each one has a way to be quietly wrong:

* **Which output is which speaker.** The routing names them. The renderer gets the names, the
  angles and the sub flag from the service, never a guess of its own.
* **Which ones are driven.** `_programme_state` already decides this from the routing variant the
  format follower applied. The stage asks the SAME function (`_driven_outputs`), because a second
  derivation is how "the panel says 2.1 but lights the rears" would happen.
* **Levels by LOGICAL output.** CamillaDSP reports levels per HARDWARE channel. The appliance's own
  routing puts SUB (logical 4) on hardware channel 3 and RL (logical 2) on channel 4, so a stage
  indexed by hardware channel would light the sub when the rear left plays. This is the same class
  of bug as the level trims that landed on the wrong speakers (CLAUDE.md, "Why this is written
  down").

The fixture below is the owner's actual `hardware.json`, read off the appliance on 2026-09-27.
"""
import os
import re

import pytest

from corrector import hardware
from corrector.hardware import HardwareConfig, Send, Strip

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _appliance() -> HardwareConfig:
    dac = "hw:sndrpihifiberry"
    return HardwareConfig(
        inputs=6, outputs=7, enabled=True, playback_device=dac, input_format="5.1",
        input_roles={"0": "FL", "1": "FR", "2": "C", "3": "LFE", "4": "RL", "5": "RR"},
        strips=[
            Strip(out=0, name="FL", sends=[Send(input=0), Send(input=2)], device=dac, device_channel=0),
            Strip(out=1, name="FR", sends=[Send(input=1), Send(input=2)], device=dac, device_channel=1),
            Strip(out=2, name="RL", sends=[Send(input=4), Send(input=5)], device=dac, device_channel=4),
            Strip(out=3, name="RR", sends=[Send(input=5), Send(input=4)], device=dac, device_channel=5),
            Strip(out=4, name="SUB", role="sub",
                  sends=[Send(input=i) for i in (3, 0, 1, 2, 4, 5)], device=dac, device_channel=3),
            Strip(out=5, name="SL", sends=[Send(input=4)], device=dac, device_channel=6),
            Strip(out=6, name="SR", sends=[Send(input=5)], device=dac, device_channel=7),
        ])


@pytest.fixture
def state(monkeypatch):
    from corrector.service_state import STATE
    monkeypatch.setattr(STATE, "format_active", None)
    return STATE


def test_the_descriptor_names_places_and_flags_every_speaker_of_the_routing(state):
    from corrector import remote_telemetry as rt
    desc, _where = rt.stage_layout(_appliance())
    assert desc["n"] == ["FL", "FR", "RL", "RR", "SUB", "SL", "SR"]
    assert desc["a"] == [-30, 30, -150, 150, None, -90, 90], (
        "angles are by speaker name, and the sub has none: low bass has no direction")
    assert desc["sub"] == [False, False, False, False, True, False, False]
    assert desc["on"] == [True] * 7, "with no programme classified yet, every speaker is driven"


def test_a_narrowed_stereo_programme_drives_three_of_seven(state, monkeypatch):
    """The owner's stereo music: programme 2.0, driving 2.1 of 6.1. The rears and sides are OFF."""
    from corrector import remote_telemetry as rt
    monkeypatch.setattr(state, "format_active", {0, 1})
    desc, _ = rt.stage_layout(_appliance())
    lit = [n for n, on in zip(desc["n"], desc["on"]) if on]
    assert lit == ["FL", "FR", "SUB"], f"stereo lit {lit}"


def test_the_stage_and_the_programme_block_agree_about_what_is_driven(state, monkeypatch):
    """One owner: the count the panel prints and the speakers it lights come from one function."""
    from corrector import remote_srcfmt, remote_telemetry as rt
    monkeypatch.setattr(state, "format_active", {0, 1})
    cfg = _appliance()
    monkeypatch.setattr(hardware, "load", lambda: cfg)
    desc, _ = rt.stage_layout(cfg)
    prog = remote_srcfmt._programme_state()
    mains = sum(1 for on, sub in zip(desc["on"], desc["sub"]) if on and not sub)
    subs = sum(1 for on, sub in zip(desc["on"], desc["sub"]) if on and sub)
    assert prog["playing"] == f"{mains}.{subs}" == "2.1"


def test_levels_are_indexed_by_logical_output_not_hardware_channel(state):
    """SUB is logical 4 on hardware channel 3. Put a distinct level on every HARDWARE channel and
    read back which logical output got which."""
    from corrector import remote_telemetry as rt
    _desc, where = rt.stage_layout(_appliance())
    hw = [-10.0, -11.0, -99.0, -13.0, -14.0, -15.0, -16.0, -17.0]    # channel k reads -10-k
    rms, peak = rt.stage_levels(where, {"hw:sndrpihifiberry": {"playback_rms": hw,
                                                              "playback_peak": hw}})
    assert rms == [-10.0, -11.0, -14.0, -15.0, -13.0, -16.0, -17.0], (
        "logical order FL FR RL RR SUB SL SR must read hardware channels 0 1 4 5 3 6 7")
    assert peak == rms


def test_a_card_that_reported_nothing_is_no_reading_not_silence(state):
    from corrector import remote_telemetry as rt
    _desc, where = rt.stage_layout(_appliance())
    rms, _peak = rt.stage_levels(where, {})
    assert rms == [None] * 7, "absent is not -1000 dBFS: the panel must be able to say it cannot tell"


def test_the_dot_time_constant_crosses_into_c_and_is_integrated_against_dt():
    """The owner picked 300 ms from the mockup. One number, one owner, and it must be a time
    constant: a per-frame fraction would make the dot's feel depend on the frame rate."""
    from corrector import display_constants as dc
    assert abs(dc.STAGE_TAU_S - 0.30) < 1e-9
    with open(os.path.join(ROOT, "linux", "display-constants.h")) as f:
        assert re.search(r"#define AND_STAGE_TAU_S \(\(double\)0\.3\)", f.read())
    with open(os.path.join(ROOT, "linux", "antinode-display.c")) as f:
        src = f.read()
    body = src[src.index("static void stage_update"):]
    body = body[:body.index("\n}\n")]
    assert "AND_STAGE_TAU_S" in body and "expf(" in body and "dt" in body, (
        "the stage's averaging must integrate against measured dt")


def test_stage_is_in_the_swipe_cycle_and_persists_by_name():
    with open(os.path.join(ROOT, "linux", "antinode-display.c")) as f:
        src = f.read()
    m = re.search(r"typedef enum \{([^}]*)\} mode_t_;", src)
    modes = [x.strip().split("=")[0].strip() for x in m.group(1).split(",")]
    assert "M_STAGE" in modes and modes.index("M_STAGE") < modes.index("M_SLEEP")
    cyc = int(re.search(r"#define M_CYCLE (\d+)", src).group(1))
    assert modes.index("M_STAGE") < cyc, "STAGE must be reachable by a swipe"
    names = re.search(r"MODE_NAME\[M_COUNT\] = \{([^}]*)\}", src).group(1)
    assert '"stage"' in names


# ---- 1, 3 and 4 of the surround-metering survey: weighted dot, dialogue readout, HAZE --------


def test_the_dot_weights_follow_bs1770_surrounds_count_one_point_four_one(state):
    """ITU-R BS.1770 weights the surrounds 1.41 (+1.5 dB) and the fronts 1.0. The sub has none."""
    from corrector import remote_telemetry as rt
    desc, _ = rt.stage_layout(_appliance())
    assert desc["w"] == [1.0, 1.0, 1.41, 1.41, None, 1.41, 1.41]


def test_the_programme_layout_is_the_streams_channels_not_the_rooms_speakers(state):
    """The haze and the dialogue readout describe the SOURCE. A 5.1 stream's RL/RR image at the
    ITU surround angle, +-110 -- not at this room's rear speakers, which sit at +-150."""
    from corrector import remote_telemetry as rt
    desc, idx = rt.programme_layout(_appliance())
    assert idx == [0, 1, 2, 3, 4, 5]
    assert desc["n"] == ["FL", "FR", "C", "LFE", "RL", "RR"]
    assert desc["a"] == [-30, 30, 0, None, -110, 110]
    assert desc["k"] == [rt.KIND_FRONT, rt.KIND_FRONT, rt.KIND_CENTRE, rt.KIND_LFE,
                         rt.KIND_SURROUND, rt.KIND_SURROUND]


def test_a_71_programme_puts_rl_rr_at_the_back(state):
    from corrector import remote_telemetry as rt
    cfg = _appliance()
    cfg.inputs = 8
    cfg.input_roles = {"0": "FL", "1": "FR", "2": "C", "3": "LFE", "4": "RL", "5": "RR",
                       "6": "SL", "7": "SR"}
    desc, _ = rt.programme_layout(cfg)
    assert dict(zip(desc["n"], desc["a"]))["RL"] == -150
    assert dict(zip(desc["n"], desc["a"]))["SL"] == -90


def test_dialogue_is_the_centre_against_the_power_mean_of_the_surrounds(state):
    from corrector import remote_telemetry as rt
    desc, idx = rt.programme_layout(_appliance())
    dc, ds = rt.dialogue_levels([-20.0, -21.0, -15.0, -50.0, -30.0, -40.0], desc, idx)
    assert dc == -15.0
    assert ds == -32.6, "10*log10((10^-3 + 10^-4) / 2): a power mean, not the mean of decibels"


def test_stereo_in_a_51_wrapper_has_no_dialogue_to_call_buried(state, monkeypatch):
    """The owner's stereo music arrives as 5.1 with a silent centre. Present, silent, and NOT part
    of the programme: the readout must say there is no centre, not that the speech is lost."""
    from corrector import remote_telemetry as rt
    monkeypatch.setattr(state, "format_active", {0, 1})
    desc, idx = rt.programme_layout(_appliance())
    assert rt.dialogue_levels([-20.0, -21.0, -94.0, -120.0, -95.0, -95.0], desc, idx) == (None, None)


def _tone_monitor(ch_with_tone: int, freq: float = 1000.0, amp: float = 0.5):
    import numpy as np
    from corrector.monitor import SpectrumMonitor
    m = SpectrumMonitor(None, 48000)
    t = np.arange(8192) / 48000.0
    x = np.zeros((8192, 6), dtype=np.float32)
    x[:, ch_with_tone] = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    for k in range(0, 8192, 1024):
        m._push(x[k:k + 1024])
    return m


def test_haze_puts_a_tone_in_its_own_channel_and_band_at_its_true_level():
    """1 kHz at amplitude 0.5 on channel 4: that channel's 1 kHz band reads 10*log10(0.5^2/2) =
    -9 dBFS, and every other channel reads nothing."""
    import numpy as np
    from corrector import display_constants as dc
    m = _tone_monitor(4)
    h = m.haze_on()
    assert h is not None and h.shape == (6, dc.HAZE_BANDS)
    edges = dc.HAZE_F0 * (dc.HAZE_F1 / dc.HAZE_F0) ** (np.arange(dc.HAZE_BANDS + 1) / dc.HAZE_BANDS)
    band = int(np.searchsorted(edges, 1000.0) - 1)
    assert int(np.argmax(h[4])) == band
    assert abs(float(h[4, band]) - (-9.03)) < 1.0, f"read {h[4, band]:.2f} dBFS"
    others = np.delete(h, 4, axis=0)
    assert float(others.max()) < -100.0


def test_channel_levels_report_each_channel_separately():
    m = _tone_monitor(2)
    lv = m.channel_levels()
    assert abs(lv[2] - (-9.03)) < 0.5 and max(lv[:2] + lv[3:]) < -100.0


def test_haze_stops_costing_anything_when_nobody_asks():
    import time
    m = _tone_monitor(4)
    m.haze_on()
    m._want_haze = time.monotonic() - 3.0            # the last ask was three seconds ago
    import numpy as np
    m._push(np.zeros((1024, 6), dtype=np.float32))
    n = m.cost["haze_n"]
    m._push(np.zeros((1024, 6), dtype=np.float32))
    assert m.cost["haze_n"] == n and m._want_haze == 0.0


def test_the_haze_and_dialogue_constants_cross_into_c():
    with open(os.path.join(ROOT, "linux", "display-constants.h")) as f:
        h = f.read()
    for name in ("AND_HAZE_BANDS", "AND_HAZE_F0", "AND_HAZE_F1", "AND_HAZE_RELEASE_S",
                 "AND_DIALOGUE_CLEAR_DB", "AND_DIALOGUE_CLOSE_DB"):
        assert name in h, name


def test_haze_is_in_the_swipe_cycle():
    with open(os.path.join(ROOT, "linux", "antinode-display.c")) as f:
        src = f.read()
    m = re.search(r"typedef enum \{([^}]*)\} mode_t_;", src)
    modes = [x.strip().split("=")[0].strip() for x in m.group(1).split(",")]
    cyc = int(re.search(r"#define M_CYCLE (\d+)", src).group(1))
    assert "M_HAZE" in modes and modes.index("M_HAZE") < cyc
    assert '"haze"' in re.search(r"MODE_NAME\[M_COUNT\] = \{([^}]*)\}", src).group(1)
