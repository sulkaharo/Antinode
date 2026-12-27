"""The bus is pinned to what the SELECTED program source produces -- not to AirPlay's.

`tee._bus_params` decides the `-r/-f/-c` the tee opens the bus with, and every engine's capture is
rebound to match. It used to answer "44100 / S32_LE / 2 channels" for any loopback capture, on the
reasoning that a loopback source *is* AirPlay. That was true while shairport wrote the bus itself.

It stopped being true when each source got its own cable and a feeder in between. On 2026-09-06 the
optical input -- 48 kHz, six channels -- was selected, the bus was pinned to 44100/2, and
`antinode-tee` then failed to open the engine's eight-channel fan-out about twice a second for an
hour with the room silent. `put_config` had returned success.

These tests fail on that code: each one asserts the bus follows the source that was chosen.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector import tee  # noqa: E402


SOURCES = [
    {"kind": "airplay", "label": "AirPlay", "device": "hw:Loopback,1,6",
     "channels": 2, "rate": 44100, "active": False},
    {"kind": "bluetooth", "label": "Bluetooth", "device": "hw:Loopback,1,7",
     "channels": 2, "rate": 44100, "active": False},
    {"kind": "upnp", "label": "UPnP", "device": "hw:Loopback2,1,0",
     "channels": 2, "rate": 44100, "active": False},
    {"kind": "toslink", "label": "TOSLINK (optical)", "device": "hw:Loopback2,1,1",
     "channels": 6, "rate": 48000, "active": False},
]


@pytest.fixture
def appliance(monkeypatch):
    """The four program sources, with every cable CLOSED so the declaration is what answers."""
    from corrector import devices as dev, sources
    monkeypatch.setattr(sources, "program_sources", lambda: SOURCES)
    monkeypatch.setattr(dev, "running", lambda _d: dev.Params(0, "", 0))
    # Nothing is streaming. `stream_open` is what gates the live probe -- see `_bus_params` --
    # so a test that only silenced `running` would be testing a branch that never runs.
    monkeypatch.setattr(dev, "stream_open", lambda _d, direction="": False)
    return SOURCES


def _as_dict(argv):
    return {argv[i]: argv[i + 1] for i in range(0, len(argv) - 1, 2)}


def test_optical_input_pins_the_bus_to_48k_six_channels(appliance):
    """The fault of 2026-09-06, exactly: TOSLINK selected, bus pinned to AirPlay's stereo 44.1."""
    got = _as_dict(tee._bus_params("hw:Loopback2,1,1"))
    assert got["-r"] == "48000", (
        f"the optical input runs at 48 kHz but the bus would be pinned to {got['-r']} Hz")
    assert got["-c"] == "6", (
        f"the optical input carries six channels but the bus would be pinned to {got['-c']}. "
        "The tee cannot then open the engine's fan-out at all and the appliance is silent.")


def test_airplay_still_pins_the_bus_to_its_own_44k1_stereo(appliance):
    """The old answer was not wrong -- it was wrong for everything EXCEPT this. Keep it right."""
    got = _as_dict(tee._bus_params("hw:Loopback,1,6"))
    assert got["-r"] == "44100" and got["-c"] == "2"


def test_every_named_source_pins_the_bus_to_its_own_declaration(appliance):
    for s in appliance:
        got = _as_dict(tee._bus_params(str(s["device"])))
        assert got["-r"] == str(s["rate"]) and got["-c"] == str(s["channels"]), (
            f"{s['label']} produces {s['rate']} Hz / {s['channels']}ch but the bus would carry "
            f"{got['-r']} Hz / {got['-c']}ch")


def test_a_cable_that_is_open_beats_the_declaration(monkeypatch, appliance):
    """UPnP plays whatever rate the track is, so a live reading is better than a common case."""
    from corrector import devices as dev
    monkeypatch.setattr(dev, "stream_open",
                        lambda d, direction="": d == "hw:Loopback2,1,0")
    monkeypatch.setattr(dev, "running",
                        lambda d: dev.Params(96000, "S24_3LE", 2)
                        if d == "hw:Loopback2,1,0" else dev.Params(0, "", 0))
    got = _as_dict(tee._bus_params("hw:Loopback2,1,0"))
    assert got["-r"] == "96000", "the live rate did not beat the declared one"
    # The FORMAT deliberately does not follow: plug converts it for free, so the bus keeps the
    # appliance's wider one rather than inheriting a narrower source's.
    assert got["-f"] == "S32_LE", "the bus took the source's format and lost headroom for nothing"


def test_the_source_is_matched_however_the_cable_is_spelled(appliance):
    """`plughw:`, a picker label, a bare address -- one socket, one answer."""
    for spelling in ("hw:Loopback2,1,1", "plughw:Loopback2,1,1",
                     "Loopback: PCM (hw:Loopback2,1,1)"):
        got = _as_dict(tee._bus_params(spelling))
        assert got["-c"] == "6", f"{spelling!r} did not resolve to the optical input"


def test_a_different_subdevice_is_a_different_source(appliance):
    """UPnP and TOSLINK share a card and differ only by subdevice; they are not interchangeable."""
    upnp = _as_dict(tee._bus_params("hw:Loopback2,1,0"))
    toslink = _as_dict(tee._bus_params("hw:Loopback2,1,1"))
    assert upnp["-c"] == "2" and toslink["-c"] == "6", (
        "the subdevice was dropped, so both cables on Loopback2 resolved to the same source")


def test_a_named_card_keeps_its_subdevice_through_storage():
    """`stable_device` is what `hardware.json` stores, and it dropped the subdevice.

    Only on the branch where the card is already a NAME and the string is a display label -- which
    is exactly how the desktop's picker hands a device over. The by-index branch had always kept
    it. So picking the optical input in the UI stored `hw:Loopback2,1`, which on that card names
    UPnP (cable 0), the optical input (cable 1) and the live tap (cable 2) equally well.
    """
    from corrector.devices import stable_device
    assert stable_device("Loopback: PCM (hw:Loopback2,1,1)") == "hw:Loopback2,1,1"
    assert stable_device("Loopback: PCM (hw:Loopback2,1,0)") == "hw:Loopback2,1,0"
    # Nothing else moves: an address with no subdevice stays without one, and a string that is
    # not an ALSA address at all is returned untouched rather than invented into one.
    assert stable_device("Loopback: PCM (hw:Loopback2,1)") == "hw:Loopback2,1"
    assert stable_device("USB HIFI Audio: Audio (hw:Audio,0)") == "hw:Audio,0"
    assert stable_device("antinode_out") == "antinode_out"


def test_the_stored_routing_can_still_name_the_optical_input(appliance):
    """End to end: what the picker offers -> what is stored -> what the bus is pinned to."""
    from corrector.devices import stable_device
    stored = stable_device("Loopback: PCM (hw:Loopback2,1,1)")
    got = _as_dict(tee._bus_params(stored))
    assert got["-c"] == "6" and got["-r"] == "48000", (
        f"the optical input stored as {stored!r} pinned the bus to "
        f"{got['-r']} Hz / {got['-c']}ch")


def test_a_closed_cable_never_answers_with_its_neighbours_parameters(monkeypatch, appliance):
    """`running` falls back to any subdevice of the card, so it must not be asked alone.

    Measured on the appliance: `running("hw:Loopback,1,6")` returned the BUS's 8ch/48000 while the
    AirPlay cable was closed, and every closed cable on Loopback2 returned the optical bridge's
    6ch/S16_LE. Pinning the bus from a neighbour is the fault this whole module was fixed for, so
    the live probe is gated on `stream_open`, which asks about ONE cable.
    """
    from corrector import devices as dev
    monkeypatch.setattr(dev, "stream_open", lambda _d, direction="": False)
    monkeypatch.setattr(dev, "running", lambda _d: dev.Params(48000, "S16_LE", 8))
    got = _as_dict(tee._bus_params("hw:Loopback,1,6"))
    assert got["-r"] == "44100" and got["-c"] == "2", (
        "a closed AirPlay cable was pinned from whatever else the card was carrying")


def test_an_ambiguous_capture_leaves_the_bus_alone_instead_of_guessing(tmp_path, monkeypatch,
                                                                       appliance):
    """A routing stored before the subdevice was kept must not silence the appliance.

    `hw:Loopback2,1` names UPnP, the optical input and the live tap equally. The old code answered
    anyway -- with AirPlay's 44100/2ch -- and that answer is what the tee pins the bus to, so a
    stale routing file was one `put_config` away from a silent room. Refusing is safe: a bus that
    keeps working beats one re-pinned from a guess.
    """
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    assert tee._bus_params("hw:Loopback2,1") is None
    note = tee.ensure("hw:Loopback2,1")
    assert "LEFT AS IT IS" in note, note
    assert not (tmp_path / "tee.env").exists(), "the bus was re-pinned from a guess"


def test_the_bus_itself_is_still_the_legacy_spelling_of_airplay(appliance):
    """Old routings store the BUS as their capture device, meaning "whatever the arbiter picks".

    That must keep working, and it must keep AirPlay's parameters: letting the tee choose 48 kHz
    puts shairport's plug layer in front of CamillaDSP's AsyncSinc, which is the better resampler
    and the one the drift servo acts on.
    """
    from corrector import devices
    got = _as_dict(tee._bus_params("plughw:Loopback,1,0"))
    assert got["-r"] == str(devices.DEFAULT_RATE) and got["-f"] == devices.DEFAULT_FORMAT


def test_a_source_can_be_named_rather_than_addressed(appliance):
    """The desktop picks by label long before the routing holds an address."""
    assert (tee.program_source("AirPlay") or {}).get("kind") == "airplay"
    assert (tee.program_source("TOSLINK (optical)") or {}).get("kind") == "toslink"
    assert (tee.program_source("toslink") or {}).get("kind") == "toslink"
    assert tee.program_source("MacBook Pro Speakers") is None
