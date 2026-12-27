"""Which socket the programme arrives on belongs to the APPLIANCE, not to a client.

Reported: "if I set the capture device to the TOSLINK in the Mac antinode and restart, the setting
doesn't stick and switches back to the hifiberry when I restart the mac app".

`Playback.hw` carries the desktop's whole routing so what the user is looking at is what gets
played, and `/api/start` persists it. That is deliberate and stays. But the desktop cannot see the
optical cable: it restores a capture device from its own settings at launch and sends it with the
first play, silently undoing a choice made on the appliance.

Not merely a lost preference. The capture device is what `tee.ensure` pins the bus from, so a stale
one arriving with a play request re-pins the bus -- which on 2026-09-06 took the room down.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector import remote  # noqa: E402
from corrector.hardware import HardwareConfig  # noqa: E402


def _appliance(monkeypatch, capture: str, source: str = ""):
    cfg = HardwareConfig(inputs=2, outputs=2, capture_device=capture, capture_source=source)
    from corrector import hardware
    monkeypatch.setattr(hardware, "load", lambda: cfg)
    return cfg


def test_a_play_request_cannot_change_which_input_the_appliance_uses(monkeypatch):
    _appliance(monkeypatch, "hw:Loopback2,1,1")            # the optical input, chosen here
    got = remote._keep_own_input({"inputs": 2, "outputs": 2,
                                  "capture_device": "hw:sndrpihifiberry,0"})   # the desktop's idea
    assert got.capture_device == "hw:Loopback2,1,1", (
        "a play request from the desktop overwrote the appliance's own program input")


def test_the_capture_SOURCE_is_kept_too(monkeypatch):
    """One ADC behind a selector -- which socket is live is a property of the card."""
    _appliance(monkeypatch, "hw:Audio,0", "IEC958 In")
    got = remote._keep_own_input({"inputs": 2, "outputs": 2,
                                  "capture_device": "hw:Other,0", "capture_source": "Mic"})
    assert (got.capture_device, got.capture_source) == ("hw:Audio,0", "IEC958 In")


def test_everything_else_in_the_routing_still_travels(monkeypatch):
    """The design is the client's to send; only the input is not."""
    _appliance(monkeypatch, "hw:Loopback2,1,1")
    got = remote._keep_own_input({"inputs": 6, "outputs": 7, "fs": 48000,
                                  "capture_device": "hw:elsewhere,0",
                                  "input_format": "5.1"})
    assert (got.inputs, got.outputs, got.input_format) == (6, 7, "5.1")


def test_an_appliance_with_no_input_of_its_own_accepts_the_clients(monkeypatch):
    """A fresh install has nothing to protect, and refusing would leave it unconfigurable."""
    _appliance(monkeypatch, "")
    got = remote._keep_own_input({"inputs": 2, "outputs": 2,
                                  "capture_device": "hw:sndrpihifiberry,0"})
    assert got.capture_device == "hw:sndrpihifiberry,0"


def test_choosing_an_input_deliberately_still_works(monkeypatch):
    """Routing's Apply posts /agent/config, which is a user action, and is untouched by this."""
    import inspect
    src = inspect.getsource(remote)
    i = src.index('if path == "/agent/config":')
    block = src[i:i + 400]
    assert "_keep_own_input" not in block, (
        "the deliberate path was guarded too, so an input could never be changed at all")
