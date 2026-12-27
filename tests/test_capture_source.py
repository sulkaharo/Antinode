"""Which physical socket of a multi-input card feeds the ADC.

A USB adapter with optical, line and mic inputs has ONE ADC behind a selector, so the device
string cannot say which socket is live -- and nothing in this project could see it. A new card
arrived selected to 'Mic', with an unconnected analogue input at 100% capture gain and +11.06 dB
of boost, switched on. The appliance recorded that floating input and the level meters showed
programme material with nothing playing at all: "the input registers as if something is playing
all the time".

It is not guessable, either. Optical is usually what is wanted, but Line may be deliberate. So it
is queried, shown, chosen and stored.
"""
from __future__ import annotations

import corrector.devices as devices
from corrector.hardware import HardwareConfig


class _Run:
    """Stand-in for amixer. Records the calls so the mute side can be asserted too."""

    def __init__(self, items=("Mic", "Line", "IEC958 In", "Mixer"), current="Mic"):
        self.items, self.current, self.calls = items, current, []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        out, rc = "", 0
        if "sget" in argv and "PCM Capture Source" in argv:
            out = (f"Simple mixer control 'PCM Capture Source',0\n"
                   f"  Items: {' '.join(repr(i) for i in self.items)}\n"
                   f"  Item0: '{self.current}'\n")
        elif "sget" in argv:
            rc = 1
        return type("R", (), {"returncode": rc, "stdout": out, "stderr": ""})()


def test_the_options_and_the_live_choice_are_reported(monkeypatch):
    r = _Run(current="Mic")
    monkeypatch.setattr(devices.subprocess if hasattr(devices, "subprocess") else devices,
                        "run", r, raising=False)
    import subprocess as _sp
    monkeypatch.setattr(_sp, "run", r)
    opts, cur = devices.capture_sources("hw:ICUSBAUDIO7D")
    assert list(opts) == ["Mic", "Line", "IEC958 In", "Mixer"]
    assert cur == "Mic", "the UI has to show what the card is on, not what we hope"


def test_a_card_with_no_selector_says_so_rather_than_guessing(monkeypatch):
    import subprocess as _sp

    def no_selector(argv, **kw):
        return type("R", (), {"returncode": 1, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(_sp, "run", no_selector)
    assert devices.capture_sources("hw:Audio") == ([], "")
    # ...and selecting on such a card is a no-op, not an error: most cards have one input.
    assert devices.select_capture_source("hw:Audio", "IEC958") == ""


def test_selecting_optical_also_kills_the_floating_analogue_inputs(monkeypatch):
    """Leaving a live mic input behind the selector is asking for it to come back."""
    import subprocess as _sp
    r = _Run(current="Mic")
    monkeypatch.setattr(_sp, "run", r)
    assert devices.select_capture_source("hw:ICUSBAUDIO7D", "IEC958") == ""
    sets = [c for c in r.calls if "sset" in c]
    assert any("PCM Capture Source" in c and "IEC958 In" in c for c in sets), sets
    for dead in ("Mic", "Line"):
        assert any(dead in c and "mute" in c for c in sets), f"{dead} left live: {sets}"


def test_an_input_the_card_does_not_have_is_reported_not_silently_ignored(monkeypatch):
    import subprocess as _sp
    monkeypatch.setattr(_sp, "run", _Run(items=("Mic", "Line"), current="Mic"))
    err = devices.select_capture_source("hw:ICUSBAUDIO7D", "IEC958")
    assert "IEC958" in err and "Mic" in err, err


def test_the_choice_is_a_stored_setting_not_a_mixer_poke():
    """It must survive a reboot. A hand-set mixer does not."""
    h = HardwareConfig.stereo()
    h.capture_device, h.capture_source = "hw:ICUSBAUDIO7D", "IEC958 In"
    back = HardwareConfig.from_dict(h.as_dict())
    assert back.capture_source == "IEC958 In"
    assert HardwareConfig.stereo().capture_source == "", "empty means leave the card alone"


def test_the_routing_tab_offers_the_picker():
    """Exposed where the capture device is chosen, since it is part of choosing it."""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "src" / "corrector"
           / "gui_feat_routing.py").read_text()
    assert "_capture_source_options" in src
    assert "Capture input on that card" in src
    # Changing card must clear the choice: a different card's selector is a different question.
    assert 'cfg.capture_source = ""' in src
