"""What the design computes must reach the SPEAKER it was computed for, on any card topology.

`tests/test_source_profiles.py` matrixes the SOURCE and does it well. Nothing matrixed the SINK,
and that is where this project's most-reported bug class lives -- a logical channel arriving at the
wrong hardware output, or its processing arriving somewhere its channel did not:

* 2026-07-31 "the sub seems to just labeled '2' and is rendered as if its full range"
* 2026-08-14 "4.1 still reverts to custom. 5.1 selected now and no audio or input signals"
* 2026-08-15 "the front speakers are weirdly muffled and the subwoofer is too strong on a 2.0
  source"
* the rears on a 4.1 measured 5.6 and 7.9 dB hot because `build_device_config` had no
  `channel_gains` parameter at all, so `inter_channel_align` computed the trims and the compiler
  that the appliance actually plays through dropped them on the floor
* the trims that landed on the SUBWOOFER because a logical-keyed dict was indexed with a hardware
  channel number

Every one of those passed the suite, because the compile path was exercised for exactly one
topology: `_stereo_21`, the user's own 2.1, where logical channel order and hardware channel order
happen to agree for the mains and there is only one other card. Agreement by coincidence is what a
matrix is for.

So: every layout in the registry crossed with four plausible card topologies, asserting AGREEMENT
between what the design keys on (LOGICAL channels) and what the engine receives (that card's LOCAL
channels) -- rather than the correctness of either in isolation.

The load-bearing topology is `reversed-mains`. Logical order and hardware order are deliberately
opposite there, so any code that treats the two as interchangeable produces a config that is
internally consistent, passes every structural check, and puts the front-left correction on the
front-right speaker. Nothing else in the suite distinguishes the two numbers.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import export, layouts

LAYOUTS = list(layouts.LAYOUTS)
FS = 48000


# ---- the topologies -------------------------------------------------------------------------
#
# Each places every strip on a card and returns {device: channels the card opens}. They are
# written as real arrangements someone could wire, not as adversarial permutations: the point is
# that all four are ordinary, and that only one of them accidentally hides the logical/hardware
# distinction.

def _one_wide_card(cfg) -> dict:
    """Everything on one card, hardware channel == logical channel. The easy case, and the one
    that hides the bug: here the two numbers are equal, so confusing them costs nothing."""
    for st in cfg.strips:
        st.device, st.device_channel = "Audio", int(st.out)
    return {"Audio": max(int(s.out) for s in cfg.strips) + 1}


def _two_cards(cfg) -> dict:
    """Mains on one card, sub(s) on another -- the appliance's own shape. Two clock domains, so
    two engines, so anything that goes wrong per-engine goes wrong visibly."""
    mains = [s for s in cfg.strips if s.role != "sub"]
    subs = [s for s in cfg.strips if s.role == "sub"]
    for i, st in enumerate(sorted(mains, key=lambda s: s.out)):
        st.device, st.device_channel = "Audio", i
    for i, st in enumerate(sorted(subs, key=lambda s: s.out)):
        st.device, st.device_channel = "Audio_1", i
    out = {"Audio": max(2, len(mains))}
    if subs:
        out["Audio_1"] = max(2, len(subs))
    return out


def _reversed_mains(cfg) -> dict:
    """Mains wired to the card in the OPPOSITE order to their logical channels.

    Perfectly legal -- it is what you get when the amplifier's inputs are cabled right-to-left --
    and it is the only arrangement in this file where a logical number used as a hardware number
    produces a config that looks entirely correct and plays the wrong speaker.
    """
    mains = sorted([s for s in cfg.strips if s.role != "sub"], key=lambda s: s.out)
    subs = sorted([s for s in cfg.strips if s.role == "sub"], key=lambda s: s.out)
    n = len(mains)
    for i, st in enumerate(mains):
        st.device, st.device_channel = "Audio", n - 1 - i
    for i, st in enumerate(subs):
        st.device, st.device_channel = "Audio_1", i
    out = {"Audio": max(2, n)}
    if subs:
        out["Audio_1"] = max(2, len(subs))
    return out


def _shared_dai_even(cfg) -> dict:
    """One 8-channel HAT whose four stereo I2S lines share a DAI, so only EVEN counts open.

    A 2.1's three channels can never be opened on it; they round up to four. This is the 8xOUT
    that reported 2 channels in both directions for weeks, and the reason a channel count is a
    property of the CARD and not of the layout.
    """
    for i, st in enumerate(sorted(cfg.strips, key=lambda s: s.out)):
        st.device, st.device_channel = "DAC8x", i
    n = len(cfg.strips)
    return {"DAC8x": n + (n % 2)}


TOPOLOGIES = {
    "one-wide-card": _one_wide_card,
    "two-cards": _two_cards,
    "reversed-mains": _reversed_mains,
    "shared-dai-even": _shared_dai_even,
}


# ---- the fixture ----------------------------------------------------------------------------

def _compile(layout_key: str, topology: str, *, trims=None, lf_sub_fir=False, monkeypatch=None):
    """Compile a whole engine group for one (layout, topology) cell.

    Returns (cfg, per_device_channels, {device: config}). Trims are keyed by LOGICAL channel,
    which is how `inter_channel_align` produces them and how the playback path passes them --
    the entire question this file exists to ask is where they land.
    """
    cfg = layouts.to_hardware(layout_key, fs=FS)
    cfg.enabled = True
    chans = TOPOLOGIES[topology](cfg)
    cfg.normalise()

    # The correction is designed per LOGICAL channel, for every acoustic output.
    corr = {int(s.out): f"/f/c{int(s.out)}.wav"
            for s in cfg.strips if s.acoustic and s.source == "corrected"}
    lf = None
    if lf_sub_fir:
        subs = [int(s.out) for s in cfg.strips if s.role == "sub"]
        if subs:
            lf = {"crossover_hz": 80.0, "delay_ms": 0.0, "invert": False,
                  "fir_files": {c: f"/f/lf{c}.wav" for c in subs}}

    # The capture width is the routing's, not a device's: no card is present to ask.
    monkeypatch.setattr(export, "_capture_channels", lambda dev, want: int(want))

    out = {}
    for dev, n in chans.items():
        out[dev] = export.build_device_config(
            cfg, dev, corr, lf_modes=lf, capture_device="hw:Loopback,1,1",
            out_channels=n, channel_gains=trims)
    return cfg, chans, out


def _local(cfg, logical: int) -> tuple:
    """(device, local channel) for a logical channel -- the mapping under test."""
    st = next(s for s in cfg.strips if int(s.out) == int(logical))
    return cfg.resolved_output(st)


CELLS = [(lay, top) for lay in LAYOUTS for top in TOPOLOGIES]
IDS = [f"{lay}-{top}" for lay, top in CELLS]


# ---- the assertions -------------------------------------------------------------------------

@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_every_logical_channel_lands_on_exactly_one_hardware_output(layout_key, topology,
                                                                    monkeypatch):
    """No speaker unrouted, no two speakers sharing an output.

    A collision is silent in the artefact -- two strips writing one dest is a valid mixer -- and
    audible immediately, as a channel that is missing and another that is doubled.
    """
    cfg, _chans, _cfgs = _compile(layout_key, topology, monkeypatch=monkeypatch)
    seen = {}
    for st in cfg.strips:
        key = _local(cfg, st.out)
        assert key not in seen, (
            f"logical {st.out} ({st.label()}) and logical {seen[key]} both land on {key}")
        seen[key] = int(st.out)
    assert len(seen) == len(cfg.strips), "a logical channel resolved nowhere"


@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_each_correction_is_convolved_on_the_channel_its_speaker_plays_out_of(layout_key,
                                                                              topology,
                                                                              monkeypatch):
    """`corr_N` must be keyed by the LOCAL channel the logical channel resolved to.

    This is the one `reversed-mains` exists for. With logical and hardware order opposed, a
    compiler that emits `corr_<logical>` produces a config that is structurally perfect and plays
    the left speaker's room correction through the right speaker.
    """
    cfg, _chans, cfgs = _compile(layout_key, topology, monkeypatch=monkeypatch)
    expected = {}
    for st in cfg.strips:
        if not (st.acoustic and st.source == "corrected"):
            continue
        dev, ch = _local(cfg, st.out)
        expected.setdefault(dev, {})[f"corr_{ch}"] = f"/f/c{int(st.out)}.wav"

    for dev, want in expected.items():
        filters = cfgs[dev]["filters"]
        got = {k: v["parameters"]["filename"]
               for k, v in filters.items() if k.startswith("corr_")}
        assert got == want, (
            f"{dev}: correction filters landed on the wrong channels.\n"
            f"  expected {want}\n  got      {got}")


@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_a_level_trim_lands_on_the_speaker_it_was_measured_for(layout_key, topology, monkeypatch):
    """A distinct trim per logical channel must appear in that channel's own gain.

    Measured on a 4.1: the rears ran 5.6 and 7.9 dB hot against the fronts, correctly computed by
    the design and never applied, because this compiler had no `channel_gains` parameter. Then,
    once it did, a logical-keyed dict indexed with a hardware number put the rears' trims on the
    subwoofer. The values here are deliberately all different, so a permutation cannot pass.
    """
    trims = {int(s.out): 1.0 + int(s.out) for s in cfg_strips(layout_key)}
    cfg, _chans, cfgs = _compile(layout_key, topology, trims=trims, monkeypatch=monkeypatch)

    for st in cfg.strips:
        dev, ch = _local(cfg, st.out)
        want = trims[int(st.out)] + float(st.gain_db)
        params = cfgs[dev]["filters"].get(f"lvl_{ch}", {}).get("parameters")
        assert params is not None, (
            f"{dev}: logical {st.out} ({st.label()}) resolved to channel {ch}, but no lvl_{ch} "
            f"gain carries its {want:+.1f} dB trim")
        assert params["gain"] == pytest.approx(want, abs=1e-6), (
            f"{dev}: logical {st.out} ({st.label()}) on channel {ch} got {params['gain']:+.2f} dB, "
            f"expected {want:+.2f} dB -- a trim landed on the wrong speaker")


def cfg_strips(layout_key: str):
    """The strips a layout produces, for building a per-logical-channel trim table."""
    return layouts.to_hardware(layout_key, fs=FS).strips


@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_an_lf_drive_reaches_only_the_engine_that_carries_its_channel(layout_key, topology,
                                                                      monkeypatch):
    """A mode-null drive designed for logical N must be convolved on N's card and nowhere else.

    An engine that references a filter file for a speaker on another card is a config that cannot
    start; one that silently drops the drive is a design half-applied, which is worse because it
    plays. `lf_source_channel` is the convention carrying the logical number across the remap, and
    it is a convention rather than a type -- so it needs a guard.
    """
    subs = [int(s.out) for s in layouts.to_hardware(layout_key, fs=FS).strips if s.role == "sub"]
    if not subs:
        pytest.skip(f"{layout_key} has no sub, so there is no LF drive to place")

    cfg, _chans, cfgs = _compile(layout_key, topology, lf_sub_fir=True, monkeypatch=monkeypatch)
    placed = {}
    for dev, conf in cfgs.items():
        for name, f in conf["filters"].items():
            if name.startswith("lfm_"):
                placed[(dev, int(name[4:]))] = f["parameters"]["filename"]

    want = {}
    for logical in subs:
        dev, ch = _local(cfg, logical)
        want[(dev, ch)] = f"/f/lf{logical}.wav"
    assert placed == want, (
        f"LF drives landed wrong.\n  expected {want}\n  got      {placed}")


@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_every_driven_output_has_a_source_and_every_silent_one_has_none(layout_key, topology,
                                                                        monkeypatch):
    """Silence is expressed two ways here, and only one of them is a bug when it is wrong.

    A card is opened at ITS channel count, not the layout's -- cheap USB DACs accept exactly their
    own count and reject anything narrower -- so a 2.1's sub on a stereo card leaves channel 1
    unused. `_build_from_strips` builds the mixer from the strips, so an unused channel is simply
    absent from the mapping, and CamillaDSP renders an unlisted dest as silence. A dest that IS
    listed with no sources is the same silence written explicitly, which is what a muted or
    unrouted strip produces.

    (The first version of this test asserted the mixer names every channel the card opens. That
    was the test being wrong, not the code: `build_device_config` says in as many words that the
    unused channels are left silent by the route mixer. Recorded because "a test that fails is
    evidence" cuts both ways -- twelve cells failing identically was the shape of a mistaken
    expectation, not of twelve bugs.)

    What must hold: every speaker the layout drives has a source, nothing is routed to a channel
    that carries no speaker, and no dest is invented beyond the card's width. An output with a
    stray send it was never meant to have keeps playing, which is how a routing change carrying
    the measurement excitation's sends went unnoticed.
    """
    cfg, chans, cfgs = _compile(layout_key, topology, monkeypatch=monkeypatch)
    driven = {}
    for st in cfg.strips:
        dev, ch = _local(cfg, st.out)
        driven.setdefault(dev, set()).add(ch)

    for dev, conf in cfgs.items():
        mixer = conf["mixers"]["route"]
        assert mixer["channels"]["out"] == chans[dev], \
            f"{dev}: the mixer's width must be the card's, not the layout's"
        mapping = {int(m["dest"]): m["sources"] for m in mixer["mapping"]}
        assert set(mapping) <= set(range(chans[dev])), \
            f"{dev}: the mixer names a dest the card does not have: {sorted(mapping)}"
        for ch in driven.get(dev, set()):
            assert mapping.get(ch), f"{dev} channel {ch} drives a speaker but has no source"
        for ch, sources in mapping.items():
            if ch not in driven.get(dev, set()):
                assert not sources, (
                    f"{dev} channel {ch} carries no speaker but has {len(sources)} source(s)")


@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_the_engine_group_covers_the_layout_exactly(layout_key, topology, monkeypatch):
    """Every speaker driven once, by exactly one engine. Nothing dropped, nothing doubled.

    Before `PlaybackService`, `CAM.running()` answered for the primary engine only, so a dead
    second card left the API reporting `corrected` while the sub was silent. The group is the
    unit of correctness; a per-engine check cannot see a channel that fell between two of them.
    """
    cfg, _chans, cfgs = _compile(layout_key, topology, monkeypatch=monkeypatch)
    corrected = {int(s.out) for s in cfg.strips if s.acoustic and s.source == "corrected"}

    seen: list = []
    for dev, conf in cfgs.items():
        for name in conf["filters"]:
            if name.startswith("corr_"):
                seen.append((dev, int(name[5:])))
    assert len(seen) == len(set(seen)), "a channel is convolved twice across the group"
    assert len(seen) == len(corrected), (
        f"the group convolves {len(seen)} channels; the layout has {len(corrected)} corrected "
        f"speakers")


@pytest.mark.parametrize("layout_key,topology", CELLS, ids=IDS)
def test_every_compiled_config_passes_the_choke_point_check(layout_key, topology, monkeypatch):
    """`config_problems` refuses a config at the one place every builder funnels through.

    Running it over the whole matrix is nearly free and closes the gap it was built for: five
    paths build a config, each correct in isolation, and the check is what makes "correct" mean
    the same thing in all five.
    """
    _cfg, _chans, cfgs = _compile(layout_key, topology, trims={0: 1.5}, monkeypatch=monkeypatch)
    for dev, conf in cfgs.items():
        assert export.config_problems(conf) == [], f"{dev} compiled to a config it would refuse"


@pytest.mark.parametrize("topology", list(TOPOLOGIES), ids=list(TOPOLOGIES))
def test_a_shared_dai_card_is_opened_at_an_even_channel_count(topology, monkeypatch):
    """The 8xOUT's four stereo I2S lines share a DAI, so odd counts do not open at all.

    A 2.1 is three channels and can never be one of them: it rounds up to four and leaves the
    fourth silent. Asserted here rather than assumed because the compiler sizes the stream from
    the card, and getting this wrong is `snd_pcm_hw_params_set_channels: Invalid argument` from
    every engine at once.
    """
    if topology != "shared-dai-even":
        pytest.skip("only the shared-DAI topology constrains the channel count")
    for layout_key in LAYOUTS:
        _cfg, chans, cfgs = _compile(layout_key, topology, monkeypatch=monkeypatch)
        n = chans["DAC8x"]
        assert n % 2 == 0, f"{layout_key}: {n} channels cannot be opened on a shared-DAI card"
        assert cfgs["DAC8x"]["devices"]["playback"]["channels"] == n


# ---- the remap has exactly one owner ---------------------------------------------------------

def test_only_one_place_turns_a_logical_channel_into_a_hardware_one():
    """The rewrite lived in two compilers, each with its own copy of the reasoning.

    `export.build_device_config` and the playback path in `runtime.py` both rewrote `out` to a
    card-local channel and both smuggled the original onto the frozen dataclass with
    `object.__setattr__`. Two copies of a rule is how the rule drifts, and this one drifting is
    what put the rears' trims on the subwoofer -- so AGENTS.md's "if you find yourself fixing the
    same rule in a second place, consolidate the owners first" applies exactly.

    Asserted on the source because the failure is structural: a second remap would be locally
    correct and would still be the bug.
    """
    import re

    src_dir = os.path.join(ROOT, "src", "corrector")
    offenders = []
    for name in sorted(os.listdir(src_dir)):
        if not name.endswith(".py") or name == "hardware.py":
            continue
        text = open(os.path.join(src_dir, name), encoding="utf-8").read()
        for m in re.finditer(r"^(?!\s*#).*dataclasses\.replace\([^)]*\bout\s*=", text, re.M):
            offenders.append(f"{name}: {m.group(0).strip()[:80]}")
        if "object.__setattr__" in re.sub(r"#[^\n]*", "", text):
            offenders.append(f"{name}: smuggles a field onto a frozen strip")
    assert not offenders, (
        "the logical -> hardware remap has grown a second owner; it belongs to "
        "HardwareConfig.remapped_for_device: " + "; ".join(offenders))


def test_a_remapped_strip_still_knows_which_channel_the_design_keyed_on():
    """`logical` must survive the rewrite, whatever `out` becomes.

    With the mains cabled in reverse, logical 0 lands on hardware 1 -- and every correction, trim,
    delay and mode-null drive was computed against the 0.
    """
    from corrector.hardware import HardwareConfig, Send, Strip

    cfg = HardwareConfig(inputs=2, outputs=2, enabled=True, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=1),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Audio", device_channel=0)])
    local, mapping = cfg.remapped_for_device("Audio")
    assert mapping == {0: 1, 1: 0}
    assert {s.name: (int(s.out), s.logical) for s in local} == {"FL": (1, 0), "FR": (0, 1)}
    # An un-remapped strip answers with its own out, so every other caller is unaffected.
    assert Strip(out=3).logical == 3


def test_the_remap_artefact_is_not_stored_in_the_routing():
    """A derived value beside the configuration is a second answer free to drift from the first."""
    from corrector.hardware import HardwareConfig, Send, Strip

    cfg = HardwareConfig(inputs=2, outputs=2, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=1)])
    local, _m = cfg.remapped_for_device("Audio")
    assert local[0].logical == 0
    assert "lf_source_channel" not in cfg.as_dict()["strips"][0], \
        "the compile-time remap leaked into the stored routing"
