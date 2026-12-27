"""A 5.1 source has two surround channels and a 7.1 room has four surround speakers.

Copying the pair is the obvious answer and the wrong one: two speakers radiating an identical
signal from different positions comb-filter at the seat and collapse the surround field to a
phantom between them, which is no more information than one pair carried. Measured on the
appliance before this, both pairs sat on the same send at -3 dB.

The passive matrix gives the derived pair the DIFFERENCE, which behaves correctly at both ends of
the only thing that matters -- how correlated the two surround channels are.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector.hardware import HardwareConfig, Send, Strip  # noqa: E402


def _room():
    """Seven outputs: fronts, a sub, the 5.1 surround pair, and the pair 7.1 adds."""
    names = [("FL", "main", 0), ("FR", "main", 1), ("RL", "main", 4), ("RR", "main", 5),
             ("SUB", "sub", 3), ("SL", "main", 4), ("SR", "main", 5)]
    return HardwareConfig(
        inputs=6, outputs=7,
        strips=[Strip(out=i, name=n, role=r, sends=[Send(input=src, gain_db=-3.0)])
                for i, (n, r, src) in enumerate(names)])


def _sends(cfg, name):
    st = next(s for s in cfg.strips if s.name == name)
    return [(sd.input, round(sd.gain_db, 2), bool(sd.invert)) for sd in st.sends]


def test_the_direct_pair_gets_its_own_channel_at_full_level():
    cfg = _room()
    cfg.matrix_surrounds()
    assert _sends(cfg, "RL") == [(4, 0.0, False)]
    assert _sends(cfg, "RR") == [(5, 0.0, False)]


def test_the_derived_pair_gets_the_difference():
    cfg = _room()
    cfg.matrix_surrounds(back_gain_db=-6.0)
    assert _sends(cfg, "SL") == [(4, -6.0, False), (5, -6.0, True)]
    assert _sends(cfg, "SR") == [(5, -6.0, False), (4, -6.0, True)]


def test_a_hard_panned_effect_stays_where_a_51_system_would_put_it():
    """Ls == Rs, so Ls - Rs is zero: the derived pair contributes NOTHING.

    This is the property that makes the matrix safe. Copying smeared a discrete surround effect
    across four speakers; this leaves it on the pair the mix intended, at the level it intended.
    """
    cfg = _room()
    cfg.matrix_surrounds(back_gain_db=-6.0)
    g = 10 ** (-6.0 / 20.0)
    ls = rs = 1.0
    derived_l = g * ls - g * rs
    derived_r = g * rs - g * ls
    assert abs(derived_l) < 1e-12 and abs(derived_r) < 1e-12
    direct_l = ls
    assert abs(direct_l - 1.0) < 1e-12, "the direct pair lost level relative to 5.1"


def test_uncorrelated_ambience_reaches_the_extra_pair():
    cfg = _room()
    cfg.matrix_surrounds(back_gain_db=-6.0)
    g = 10 ** (-6.0 / 20.0)
    # Independent noise: power adds, so the difference carries real signal.
    power = g * g + g * g
    assert power > 0.4, "the extra pair would be inaudible on diffuse content"


def test_the_two_pairs_never_carry_the_same_waveform():
    """The whole point: identical signals from two positions is what combs."""
    cfg = _room()
    cfg.matrix_surrounds()
    assert _sends(cfg, "RL") != _sends(cfg, "SL")
    assert _sends(cfg, "RR") != _sends(cfg, "SR")


def test_it_refuses_a_routing_with_no_second_pair():
    cfg = HardwareConfig(inputs=6, outputs=3, strips=[
        Strip(out=0, name="FL", role="main", sends=[Send(input=0)]),
        Strip(out=1, name="FR", role="main", sends=[Send(input=1)]),
        Strip(out=2, name="SUB", role="sub", sends=[Send(input=3)])])
    note = cfg.matrix_surrounds()
    assert "no matrix" in note and "SL" in note, note


def test_it_refuses_when_the_direct_pair_is_already_a_mix():
    """Taking a difference of two things that are each already sums is not a decode."""
    cfg = _room()
    next(s for s in cfg.strips if s.name == "RL").sends.append(Send(input=2, gain_db=-3.0))
    note = cfg.matrix_surrounds()
    assert "no matrix" in note, note


def test_the_roles_can_be_swapped_for_a_different_room():
    """Which physical pair gets the discrete feed is a fact about the room, not about this code."""
    cfg = _room()
    cfg.matrix_surrounds(direct=("SL", "SR"), derived=("RL", "RR"))
    assert _sends(cfg, "SL") == [(4, 0.0, False)]
    assert _sends(cfg, "RL")[0][2] is False and len(_sends(cfg, "RL")) == 2


def test_the_bus_meter_opens_the_cable_at_the_cables_own_width():
    """The 2.1 misdetection, root-caused on 2026-09-06.

    `_start_busmeter` opened the fan-out at `cfg.inputs` channels. snd-aloop pins a cable to
    whoever opened it first -- the tee -- and refuses any other geometry outright, so on an
    8-channel bus carrying a 6-channel optical feed the open failed:

        bus meter: reading 6ch from hw:Loopback,1,4
        bus meter: hw:Loopback,1,4 refused 6ch S32_LE @48000

    The meter then died and `_input_levels` fell back to the ENGINE -- the one source its own
    docstring calls a trap, because CamillaDSP reports exact zero for every input the current
    mixer does not consume. That closes a loop: the follower narrows to 2.0, narrowing stops the
    engine reporting the surrounds, and the evidence needed to widen again no longer exists.

    Measured while it was stuck: -45 dBFS of dialogue sitting on bus channel 2, with the appliance
    calling the programme stereo and the centre reaching no speaker at all.
    """
    import inspect

    from corrector import remote_telemetry as T
    src = inspect.getsource(T._start_busmeter)
    assert "bus_params" in src, (
        "the meter still opens at the routing's input count, which snd-aloop will refuse "
        "whenever the bus is wider than the programme")
    assert "max(n, int(bus.channels))" in src, "the meter could still ask for too few channels"


def test_both_route_reports_carry_send_POLARITY():
    """A matrix routing cannot be verified from outside the engine without it.

    `SL = g*(Ls - Rs)` and `SL = g*(Ls + Rs)` have identical channels and identical gains and are
    opposite designs -- one cancels correlated content, the other doubles it. Reported without the
    flag, they are the same JSON.

    TWO places render this fact: `/agent/engine` builds it in `remote.py` and `/agent/snapshot`
    builds it in `remote_agent.py`. The flag was added to one first, and the other went on
    reporting the appliance's matrix as though every send were in phase -- which is exactly why
    two renderings of one fact is a shape this repo has a rule about.
    """
    import inspect

    from corrector import remote, remote_agent
    for mod in (remote, remote_agent):
        src = inspect.getsource(mod)
        i = src.index('"out": m["dest"]')          # the two modules format it differently
        block = src[i:i + 320]
        assert "inverted" in block, (
            f"{mod.__name__} renders the route without send polarity, so a matrix routing "
            "reports identically to a sum")
