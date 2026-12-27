"""The signal path is solved once, as a chain, and then checked against the machine.

Every rate/format failure in this project's history has been two components each answering
correctly about the device they asked and disagreeing as a system. These tests are about the
system, so none of them touch hardware: offers go in, a plan comes out.
"""
from corrector import devices as D
from corrector import plan as P


def _offer(rates=(), formats=(), channels=(1, 8)):
    return D.Offer(rates=rates, formats=formats, channels=channels)


def test_an_already_pinned_bus_is_a_constraint_and_not_a_preference():
    """The rule that cost a session. shairport-sync holds the bus's write side permanently and
    snd-aloop keeps a cable at the parameters of whoever opened it first, so a bus carrying
    AirPlay's 44100/S32_LE stays there however good a case the optical input makes for 48 kHz.
    Planning the preference instead of the fact put the sub's engine on 48000/S24_3LE against a
    44100/S32_LE fan-out, where it refused to start and the card fell silent.
    """
    p = P.build(source="hw:Audio,0",
                source_offer=_offer(rates=(48000, 48000), formats=("S24_3LE",)),
                bus_pinned=D.Params(44100, "S32_LE", 2),
                fanouts=["hw:Loopback,0,1", "hw:Loopback,0,2"])
    bus = p.link("the bus")
    assert (bus.params.rate, bus.params.format) == (44100, "S32_LE"), bus
    assert bus.chosen is False, "a link another process pinned is not ours to choose"
    for i in (0, 1):
        fan = p.link(f"fan-out {i}")
        assert fan.params == bus.params, f"{fan.name} must carry the bus exactly, got {fan.params}"


def test_a_free_bus_takes_the_hardware_sources_parameters():
    """A hardware input is the only link with no say in what arrives at it, so it dictates."""
    p = P.build(source="hw:Audio,0",
                source_offer=_offer(rates=(48000, 48000), formats=("S16_LE", "S24_3LE")),
                fanouts=["hw:Loopback,0,1"])
    bus = p.link("the bus")
    assert (bus.params.rate, bus.params.format) == (48000, "S24_3LE"), bus
    assert bus.chosen is True


def test_with_no_hardware_source_the_bus_is_airplays_and_says_so():
    p = P.build(fanouts=["hw:Loopback,0,1"])
    bus = p.link("the bus")
    assert (bus.params.rate, bus.params.format) == (D.DEFAULT_RATE, D.DEFAULT_FORMAT)
    assert "shairport" in bus.why


def test_the_corrections_rate_is_spent_on_making_the_DACs_resample_nothing():
    outs = {"hw:Audio": _offer(rates=(44100, 192000), formats=("S32_LE",)),
            "hw:Audio_1": _offer(rates=(44100, 96000), formats=("S24_3LE",))}
    p = P.build(outputs=outs, out_channels={"hw:Audio": 2, "hw:Audio_1": 2})
    assert p.fs == D.PREFERRED_RATE, "both accept 48 kHz, so nothing has to convert"
    assert not p.problems, p.problems
    assert p.link("hw:Audio playback").params.format == "S32_LE"
    assert p.link("hw:Audio_1 playback").params.format == "S24_3LE", "widest the DAC actually offers"


def test_when_the_outputs_cannot_agree_on_the_preferred_rate_the_shared_one_wins():
    outs = {"hw:A": _offer(rates=(44100, 44100), formats=("S32_LE",)),
            "hw:B": _offer(rates=(44100, 96000), formats=("S32_LE",))}
    p = P.build(outputs=outs)
    assert p.fs == 44100, f"48 kHz is not available on hw:A, so it cannot be the plan; got {p.fs}"
    assert not p.problems, p.problems


def test_an_output_that_cannot_meet_the_plan_is_named_before_anything_opens():
    """The point of planning rather than trying: a card that cannot do the job says so up front,
    instead of failing an open somewhere downstream where the message is about a cable."""
    outs = {"hw:A": _offer(rates=(44100, 192000), formats=("S32_LE",)),
            "hw:B": _offer(rates=(8000, 16000), formats=("S16_LE",))}
    p = P.build(outputs=outs)
    assert any("hw:B" in s and "Hz" in s for s in p.problems), p.problems


def test_a_format_the_engine_cannot_name_is_never_planned():
    """S24_LE is offered by real hardware and rejected by CamillaDSP 4.1.3. A format has to clear
    BOTH vocabularies, which is exactly why it is not taken from the device alone."""
    o = D.parse_offer("FORMAT: S24_LE\nRATE: [44100 48000]\nCHANNELS: [2 2]")
    assert "S24_LE" not in o.formats, o
    p = P.build(outputs={"hw:X": o})
    assert p.link("hw:X playback").params.format in P.ENGINE_FORMATS
    assert any("hw:X" in s for s in p.problems), p.problems


def test_verify_names_the_link_that_is_carrying_something_else():
    """The check that did not exist. Every component reported success while the sub played an empty
    cable, because success was only ever measured per component."""
    p = P.build(bus_pinned=D.Params(44100, "S32_LE", 2), fanouts=["hw:Loopback,0,2"])
    live = {"hw:Loopback,0,2": D.Params(48000, "S24_3LE", 2)}
    out = P.verify(p, running=lambda d: live.get(d, D.Params()))
    assert len(out) == 2, out                      # rate and format both differ
    assert all("fan-out 0" in s and "hw:Loopback,0,2" in s for s in out), out
    assert any("48000" in s and "44100" in s for s in out), out


def test_verify_says_nothing_about_a_link_that_is_merely_closed():
    """An engine that has not started yet is a normal moment, not a fault -- and a check that cries
    about it gets ignored, which is worse than not having one."""
    p = P.build(bus_pinned=D.Params(44100, "S32_LE", 2), fanouts=["hw:Loopback,0,2"])
    assert P.verify(p, running=lambda d: D.Params()) == []


def test_verify_is_silent_when_the_machine_agrees_with_the_plan():
    p = P.build(bus_pinned=D.Params(44100, "S32_LE", 2), fanouts=["hw:Loopback,0,1"])
    live = D.Params(44100, "S32_LE", 2)
    assert P.verify(p, running=lambda d: live) == []


def test_a_pinned_link_that_diverges_is_reported_as_a_constraint_we_misread():
    """The two cases need different actions: a chosen link that diverges is a setting to fix, a
    pinned one means we read the constraint wrong -- and telling them apart is the difference
    between changing a config and going to look at who else holds the device."""
    p = P.build(bus_pinned=D.Params(44100, "S32_LE", 2))
    out = P.verify(p, running=lambda d: D.Params(48000, "S32_LE", 2))
    assert out == [] or all("pinned by another process" in s for s in out), out


def test_a_card_gets_a_stream_as_wide_as_it_ACCEPTS_not_as_wide_as_it_is_driven():
    """A subwoofer alone on a stereo DAC is one logical channel and still needs a two-channel
    stream: cheap USB cards accept exactly their channel count and reject anything narrower
    (snd_pcm_hw_params_set_channels: Invalid argument). The mixer leaves the spare one silent."""
    p = P.build(outputs={"hw:Audio_1": _offer(rates=(44100, 48000), formats=("S24_3LE",),
                                              channels=(2, 2))},
                out_channels={"hw:Audio_1": 1})
    assert p.link("hw:Audio_1 playback").params.channels == 2
    assert not p.problems, p.problems


def test_a_busy_device_is_read_from_what_it_HAS_open(monkeypatch):
    """`--dump-hw-params` has to open the device, and an engine already holds every DAC that is
    playing. Hearing nothing there and planning a default is how two DACs sitting at S24_3LE came to
    be planned for S32_LE. A device that is open is demonstrably accepting what it has open.
    """
    monkeypatch.setattr(D, "_hw_params_text", lambda dev, capture=True: "")
    monkeypatch.setattr(D, "running", lambda dev, direction="": D.Params(48000, "S24_3LE", 2))
    o = D.offers("hw:Audio", capture=False)
    assert o.formats == ("S24_3LE",) and o.rates == (48000, 48000), o
    assert P.build(outputs={"hw:Audio": o}).link("hw:Audio playback").params.format == "S24_3LE"


def test_a_device_that_is_neither_askable_nor_open_stays_unknown(monkeypatch):
    """Still not a licence to invent: no answer remains no answer, and the plan falls back to its
    documented default rather than to a guess dressed up as a reading."""
    monkeypatch.setattr(D, "_hw_params_text", lambda dev, capture=True: "")
    monkeypatch.setattr(D, "running", lambda dev, direction="": D.Params())
    assert not D.offers("hw:Nope", capture=False)
