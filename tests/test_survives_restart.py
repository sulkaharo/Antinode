"""What the appliance owns, it must still own after it is restarted.

`test_engaged.py` gives the engaged profile this treatment -- write it, come back, read it -- and
that file exists because the Pi held a working correction and could not name it. The other things
the appliance owns had no equivalent, and each of them has been reported as lost at least once:

* 2026-07-29 *"I've selected the USB device for output multiple times now for the Pi, but it keeps
  reverting to loopback"* -- the routing;
* the master level, which CamillaDSP resets to 0 dB on every fresh spawn, so "restored after a
  restart" is a thing the appliance must actively do rather than a thing that happens;
* an output card's own mixer, which is not ours and survives us -- this appliance's DAC came back
  from being switched off and on again at step 4 of 7, a silent -18 dB, reported as *"audio
  returned but volume dropped a lot"*.

**What "a restart" means here.** Not `subprocess`: the interesting failure is not that a file
cannot be read, it is that a value lives only in a module global and is silently reconstructed as a
default. So each test writes through the real store, then reads back through the code path a FRESH
process would use -- re-invoking the loader rather than trusting the global that was set at import.
A test that asserted `remote.STATE.volume_db` after calling `_save_volume` would pass on an appliance
that forgets everything on boot.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import hardware, remote


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated CORRECTOR_HOME for both readers -- `remote` and `hardware` reach it separately."""
    monkeypatch.setattr("corrector.store.home", lambda: str(tmp_path))
    return tmp_path


def test_the_master_level_is_read_back_by_a_fresh_process(home):
    """The appliance owns its fader, and a restart must not begin at unity.

    Asserted through `_load_volume` rather than through the module global, because the global is
    what a restart LOSES. CamillaDSP resets its fader to 0 dB on a fresh spawn, so a value that
    only ever lived in memory means every reboot comes back at full -- which on this system is a
    room-filling difference, not a cosmetic one.
    """
    remote._save_volume(-13.5)
    assert remote._load_volume() == pytest.approx(-13.5), \
        "the level a fresh process reads is not the level that was set"
    with open(os.path.join(home, "volume.json"), encoding="utf-8") as fh:
        assert float(json.load(fh)["db"]) == pytest.approx(-13.5), \
            "the appliance is meant to be inspectable over ssh; the file must say what it holds"


def test_an_unset_level_reads_as_unity_rather_than_as_an_error(home):
    """A first boot has no file. Failing here would mean no audio at all on a fresh install."""
    assert remote._load_volume() == pytest.approx(0.0)


def test_a_corrupt_level_file_does_not_take_the_appliance_down(home):
    """An SD card that lost a write mid-flight must cost the remembered level, not the playback.

    This appliance writes to an SD card and the knob's debounce means a power cut within two
    seconds of a turn can truncate this file. That is a known, accepted cost -- but only because it
    degrades to a default instead of raising on the startup path.
    """
    with open(os.path.join(home, "volume.json"), "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert remote._load_volume() == pytest.approx(0.0)


def test_the_routing_survives_including_which_card_each_speaker_plays_out_of(home):
    """"It keeps reverting to loopback" is this, and the DEVICE fields are the part that reverted.

    A routing that round-trips its strips but loses `device`/`device_channel` looks entirely
    healthy -- the strips are all there, the crossovers are right -- and plays out of whatever
    `out` happens to index on whichever card enumerates first. So the assertion is per-strip and
    names the fields, rather than comparing objects and trusting `__eq__`.
    """
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    cfg = HardwareConfig(inputs=2, outputs=3, enabled=True, fs=48000, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Audio", device_channel=1),
        Strip(out=2, name="SUB", role="sub", lowpass=Crossover(freq=80.0, order=4),
              sends=[Send(input=0, gain_db=-6.02), Send(input=1, gain_db=-6.02)],
              device="Audio_1", device_channel=0)]).normalise()
    cfg.playback_device = "Audio"
    assert hardware.save(cfg) == "", "the routing could not be written at all"

    back = hardware.load()
    assert back.playback_device == "Audio", "the chosen output device reverted"
    assert len(back.strips) == 3
    for want, got in zip(sorted(cfg.strips, key=lambda s: s.out),
                         sorted(back.strips, key=lambda s: s.out)):
        assert (got.device, got.device_channel) == (want.device, want.device_channel), (
            f"{want.name} came back on {got.device!r} channel {got.device_channel} instead of "
            f"{want.device!r} channel {want.device_channel}")
        assert got.role == want.role and got.name == want.name
        assert [(s.input, round(s.gain_db, 2)) for s in got.sends] == \
               [(s.input, round(s.gain_db, 2)) for s in want.sends], \
            f"{want.name}'s sends changed across the restart"
    sub = next(s for s in back.strips if s.role == "sub")
    assert sub.lowpass and sub.lowpass.freq == pytest.approx(80.0), \
        "the crossover did not survive, so the sub comes back full-range"


def test_a_routing_that_cannot_be_read_falls_back_to_stereo_rather_than_raising(home):
    """`load()` promises "never raises", and the startup path depends on that promise."""
    with open(os.path.join(home, "hardware.json"), "w", encoding="utf-8") as fh:
        fh.write("[]not a config")
    cfg = hardware.load()
    assert cfg.inputs == 2 and cfg.outputs == 2, "the fallback is a plain stereo, not a crash"


def test_the_layout_is_derived_from_the_stored_routing_not_stored_beside_it(home):
    """There is no `layout` field on the appliance, and that is the design, not an omission.

    The routing IS the layout: three strips with a sub is a 2.1 however it got there. Storing the
    name alongside would create a second answer to one question and let the two drift -- which is
    the shape of *"the web remote shows the 5.1 profile as active, the Mac app keeps showing the
    2.1"*. Guarded because "add a layout field so the UI does not have to work it out" is an
    entirely reasonable-sounding change to make.
    """
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    cfg = HardwareConfig(inputs=2, outputs=3, enabled=True, fs=48000, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Audio", device_channel=1),
        Strip(out=2, name="SUB", role="sub", lowpass=Crossover(freq=80.0, order=4),
              sends=[Send(input=0)], device="Audio", device_channel=2)]).normalise()
    hardware.save(cfg)
    stored = json.load(open(os.path.join(home, "hardware.json"), encoding="utf-8"))
    assert "layout" not in stored, \
        "a layout name stored beside the routing is a second answer that can disagree with it"

    back = hardware.load()
    mains = sum(1 for s in back.strips if s.acoustic and s.role != "sub")
    subs = sum(1 for s in back.strips if s.acoustic and s.role == "sub")
    assert (mains, subs) == (2, 1), f"the stored routing no longer describes a 2.1: {mains}.{subs}"


def test_a_card_left_attenuated_is_raised_back_to_full_scale(home, monkeypatch):
    """The one thing here the appliance does NOT own, and therefore must re-assert.

    A card's own mixer survives us: this DAC came back from a power cycle at step 4 of 7, a silent
    -18 dB, reported as "audio returned but volume dropped a lot". Analogue attenuation after the
    correction has spent its digital headroom is the wrong direction anyway -- the listener turns
    the amplifier up and lifts the noise floor with it.
    """
    from corrector import devices as _dev
    from corrector.hardware import HardwareConfig, Send, Strip

    cfg = HardwareConfig(inputs=2, outputs=2, enabled=True, fs=48000, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Audio", device_channel=1),
    ]).normalise()
    hardware.save(cfg)

    raised = []
    monkeypatch.setattr(_dev, "card_attenuation", lambda dev: {"db": -18.0})
    monkeypatch.setattr(_dev, "set_card_volume",
                        lambda dev, pct=100: raised.append((dev, pct)) or "")
    remote._normalise_card_volumes()
    assert raised == [("Audio", 100)], f"a card sitting at -18 dB was left there: {raised}"

    # ...and a card already at full scale is not touched, so this cannot become a write per start.
    raised.clear()
    monkeypatch.setattr(_dev, "card_attenuation", lambda dev: {"db": 0.0})
    remote._normalise_card_volumes()
    assert raised == [], "a card already at full scale was written to anyway"
