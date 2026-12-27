"""A design's intended level relationship must survive compilation into the engine's config.

Three symptoms, one root, all of them level bookkeeping that was visible in the artefact before
anything played:

* the mains trimmed 49 dB to match a subwoofer, because `level_db` is the median across
  200-2000 Hz -- the mid-band for a loudspeaker and the STOPBAND for a sub;
* the 4.1 rears running 5.6 and 7.9 dB hot, because the compiler the appliance actually plays
  through had no `channel_gains` parameter and dropped the trims on the floor;
* *"the volume dropped when switching to a newly generated profile"* (2026-07-24).

Both halves of the arithmetic are already tested -- `_level_trims` in isolation, `_chain_gain_db`
in isolation. **Nothing tested that they agree.** The design computes a trim in one place and the
engine receives a gain in another, and the whole failure class lives in the gap: every one of the
three above was a correct calculation whose result did not arrive, or arrived somewhere else.

So this goes end to end on real artefacts -- real FIR wavs on disk, a real compiled config -- and
asserts the RELATIONSHIP rather than any single number. A test that asserted "FL gets -6.0 dB" would
pass while measuring nothing, since -6.0 is what the fixture put in. What matters is that the
compiled chain cancels exactly the imbalance the measurement found.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import numpy as np
import pytest

from corrector import export, remote
from corrector.design import Correction
from corrector.hardware import Crossover, HardwareConfig, Send, Strip

FS = 48000

#: Measured mid-band levels, in dB. The mains differ by 6 dB -- the imbalance a level match exists
#: to remove -- and the sub sits 50 dB below, which is not an imbalance at all but a band-limited
#: output being asked a question about a band it does not reproduce.
LEVEL_FL, LEVEL_FR, LEVEL_SUB = -39.0, -45.0, -89.0


def _fir(path: str, gain_db: float = 0.0) -> str:
    """A one-tap FIR wav with a known broadband gain. Returns the path.

    A delta is used rather than a designed filter because the question here is bookkeeping: a
    scaled delta has exactly `gain_db` at every frequency, so any deviation the chain reports is
    the chain's arithmetic and not the filter's shape.
    """
    import soundfile as sf

    taps = np.zeros(64, dtype=np.float32)
    taps[0] = 10.0 ** (gain_db / 20.0)
    sf.write(path, taps, FS, subtype="FLOAT")
    return path


def _routing() -> HardwareConfig:
    """The appliance's own 2.1: mains on one card, sub on another, so two engines."""
    return HardwareConfig(inputs=2, outputs=3, enabled=True, fs=FS, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Audio", device_channel=1),
        Strip(out=2, name="SUB", role="sub", lowpass=Crossover(freq=80.0, order=4),
              sends=[Send(input=0, gain_db=-6.02), Send(input=1, gain_db=-6.02)],
              device="Audio_1", device_channel=0)]).normalise()


def _corrections(tmp_path, fir_gains=(0.0, 0.0, 0.0)) -> tuple:
    """(corrections keyed by LOGICAL channel, {logical: fir path})."""
    levels = (LEVEL_FL, LEVEL_FR, LEVEL_SUB)
    corrs, files = {}, {}
    for ch, (lvl, g) in enumerate(zip(levels, fir_gains)):
        files[ch] = _fir(str(tmp_path / f"c{ch}.wav"), g)
        corrs[ch] = Correction(fir=np.zeros(64), fs=FS, taps=64, latency_samples=0, level_db=lvl)
    return corrs, files


def _compile(monkeypatch, cfg, files, trims, volume_db=0.0) -> dict:
    monkeypatch.setattr(export, "_capture_channels", lambda dev, want: int(want))
    return {dev: export.build_device_config(
        cfg, dev, files, capture_device="hw:Loopback,1,1", out_channels=2,
        channel_gains=trims, volume_db=volume_db)
        for dev in ("Audio", "Audio_1")}


def test_the_compiled_chain_cancels_exactly_the_imbalance_that_was_measured(tmp_path,
                                                                            monkeypatch):
    """FL measured 6 dB louder than FR, so the compiled chains must differ by 6 dB the other way.

    The relationship, not the value. `inter_channel_align` decides the trims, `build_device_config`
    folds them into each strip's gain, and `_chain_gain_db` reads what the engine will actually
    apply -- three separate pieces of code, and the claim is that the number the measurement
    produced is the number the engine ends up with.
    """
    cfg = _routing()
    corrs, files = _corrections(tmp_path)
    trims, _delays = export.inter_channel_align(corrs, FS)
    cfgs = _compile(monkeypatch, cfg, files, trims)

    gains = remote._chain_gain_db(cfgs["Audio"])
    measured_imbalance = LEVEL_FL - LEVEL_FR            # +6: FL is the loud one
    applied_imbalance = gains[0] - gains[1]             # must be -6: FL is turned down
    assert applied_imbalance == pytest.approx(-measured_imbalance, abs=0.05), (
        f"the room measured FL {measured_imbalance:+.1f} dB against FR, and the compiled config "
        f"applies {applied_imbalance:+.1f} dB -- the level match did not arrive at the engine")


def test_a_band_limited_output_is_left_alone_rather_than_matched_into_the_mains(tmp_path,
                                                                                monkeypatch):
    """The 49 dB bug, asserted on the artefact.

    The sub's mid-band median sits 50 dB below the mains because it does not reproduce that band.
    Matching it would either trim both mains 49 dB (what happened) or boost the sub 49 dB. Its
    level relative to the mains is a CROSSOVER decision, made by the routing's own send gain and by
    what the alignment measures in the shared band.
    """
    cfg = _routing()
    corrs, files = _corrections(tmp_path)
    trims, _delays = export.inter_channel_align(corrs, FS)

    assert trims[2] == pytest.approx(0.0), \
        f"the subwoofer was level-matched on a band it does not reproduce: {trims[2]:+.1f} dB"
    for ch in (0, 1):
        assert trims[ch] > -20.0, (
            f"main channel {ch} was trimmed {trims[ch]:+.1f} dB -- this is the failure where both "
            f"mains were pulled 49 dB down to meet a subwoofer's stopband")

    cfgs = _compile(monkeypatch, cfg, files, trims)
    sub_gain = remote._chain_gain_db(cfgs["Audio_1"]).get(0, 0.0)
    assert sub_gain == pytest.approx(0.0, abs=0.05), (
        f"the sub's own engine applies {sub_gain:+.1f} dB of level match; its level belongs to "
        f"the crossover, not to a mid-band comparison")


def test_the_corrections_own_broadband_gain_is_counted(tmp_path, monkeypatch):
    """A channel made quieter by its own correction filter must not look identical to one that is not.

    The Conv's broadband gain is invisible in both a chain listing and the Gain parameters, so
    "why is this speaker quieter than that one" could not be answered without pulling the WAVs by
    hand. Here FL's correction carries -6 dB that no Gain filter mentions.
    """
    cfg = _routing()
    corrs, files = _corrections(tmp_path, fir_gains=(-6.0, 0.0, 0.0))
    cfgs = _compile(monkeypatch, cfg, files, trims=None)      # no trims: isolate the FIR's own gain

    gains = remote._chain_gain_db(cfgs["Audio"])
    assert gains[0] - gains[1] == pytest.approx(-6.0, abs=0.3), (
        f"FL's correction is 6 dB quieter than FR's and the chain reports "
        f"{gains[0] - gains[1]:+.2f} dB of difference")


def test_the_master_fader_cannot_create_or_hide_a_channel_imbalance(tmp_path, monkeypatch):
    """Moving the master must move every output together, so it never explains a difference.

    `volume` is a Gain like any other and only its name distinguishes it from a level trim, which
    is why the comparison excludes it by name. Asserted because the exclusion is a list of strings:
    it is one rename away from the fader being counted as a per-channel trim, and then every
    channel would appear to drift together whenever anyone touched the volume.
    """
    cfg = _routing()
    corrs, files = _corrections(tmp_path)
    trims, _delays = export.inter_channel_align(corrs, FS)

    quiet = remote._chain_gain_db(_compile(monkeypatch, cfg, files, trims, volume_db=-40.0)["Audio"])
    loud = remote._chain_gain_db(_compile(monkeypatch, cfg, files, trims, volume_db=0.0)["Audio"])
    assert quiet == loud, (
        f"a 40 dB move of the master changed the per-channel comparison: {quiet} vs {loud}")


def test_a_symmetric_system_compiles_to_matched_channels(tmp_path, monkeypatch):
    """The control: with nothing to correct, nothing is applied.

    Without this the tests above could pass on a compiler that always emitted the same trim -- the
    difference would still be right, and every one of them would be wrong.
    """
    cfg = _routing()
    corrs, files = _corrections(tmp_path)
    for ch in (0, 1):
        corrs[ch] = Correction(fir=np.zeros(64), fs=FS, taps=64, latency_samples=0,
                               level_db=LEVEL_FL)
    trims, _delays = export.inter_channel_align(corrs, FS)
    gains = remote._chain_gain_db(_compile(monkeypatch, cfg, files, trims)["Audio"])
    assert gains[0] == pytest.approx(gains[1], abs=0.05), \
        f"two identical channels compiled to different gains: {gains}"
    assert gains[0] == pytest.approx(0.0, abs=0.05), \
        f"a system with nothing to match still applied {gains[0]:+.2f} dB"
