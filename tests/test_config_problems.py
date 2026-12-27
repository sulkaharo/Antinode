"""The choke point must refuse a config that cannot do what it says -- and refuse nothing else.

`export.config_problems` exists because FIVE paths build a CamillaDSP config -- the primary start,
the per-card builder, the measurement hot-swap, the routing follow, the volume-only swap -- and
each is correct in isolation, which is precisely why unit tests never caught any of the three times
one shipped a config missing something essential. A secondary engine with no Conv filters, so a
subwoofer ran uncorrected for a session. A routing change carrying the measurement excitation's
sends. A routing change that dropped every Conv filter, so the fronts went muffled and the sub too
strong. Every one of them played.

The non-regression half (a channel that WAS corrected and now is not) is guarded in
`test_sync.py::test_a_config_that_would_drop_the_correction_is_refused`. This file is the other
half: structural invariants on the artefact alone.

**Every test here comes in two parts, and the second part is the important one.** This function
REFUSES a config, and a refused config on a live appliance means the room keeps playing the old
one -- so a false positive turns a cosmetic mistake into a system that will not accept a new
correction. Each check is therefore tested against the bad config it exists for AND against the
legitimate near-miss it must not fire on. That is also why nothing here consults the user's INTENT:
"is this output supposed to be corrected", "is this speaker supposed to be driven" have legitimate
exceptions -- a muted strip, a narrowed programme, the LF fold replacing the front pair's per-strip
processing -- and refusing those would be the worse bug. Intent is the routing matrix's job
(`test_routing_matrix.py`), which knows it.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector.export import config_problems


def _config(*, n_in=2, n_out=2, mapping=None, pipeline=None, filters=None, mixer_io=None):
    """A well-formed two-in two-out config, with one aspect replaceable per test."""
    m_in, m_out = mixer_io or (n_in, n_out)
    if mapping is None:
        mapping = [{"dest": d, "sources": [{"channel": min(d, n_in - 1), "gain": 0.0,
                                            "inverted": False}]}
                   for d in range(n_out)]
    if filters is None:
        filters = {f"corr_{c}": {"type": "Conv", "parameters": {"type": "Wav",
                                                                "filename": f"/f/c{c}.wav"}}
                   for c in range(n_out)}
    if pipeline is None:
        pipeline = [{"type": "Mixer", "name": "route"}] + [
            {"type": "Filter", "channels": [c], "names": [f"corr_{c}"]} for c in range(n_out)]
    return {
        "devices": {"samplerate": 48000,
                    "capture": {"device": "hw:Loopback,1,1", "channels": n_in},
                    "playback": {"device": "hw:Audio", "channels": n_out}},
        "filters": filters,
        "mixers": {"route": {"channels": {"in": m_in, "out": m_out}, "mapping": mapping}},
        "pipeline": pipeline}


def test_a_well_formed_config_is_accepted():
    """The baseline every other test here varies from. If this ever fails, the rest mean nothing."""
    assert config_problems(_config()) == []


def test_a_filter_aimed_at_a_channel_the_stream_does_not_have_is_refused():
    """The remap from logical to a card's local channels, gone wrong in the visible direction.

    A 2.1's sub is logical channel 2 and hardware channel 0 on its own card. The version that
    forgot to remap aimed the sub's filters at channel 2 of a two-channel stream -- which is the
    same arithmetic that, when it lands in range instead, silently puts one speaker's correction
    on another. Out of range, the artefact can say so on its own.
    """
    bad = _config(pipeline=[{"type": "Mixer", "name": "route"},
                            {"type": "Filter", "channels": [0], "names": ["corr_0"]},
                            {"type": "Filter", "channels": [2], "names": ["corr_1"]}])
    probs = config_problems(bad)
    assert any("filters channel(s) 2" in p and "has 2" in p for p in probs), probs


def test_a_filter_on_the_last_real_channel_is_not_refused():
    """The near-miss: channel n_out - 1 is in range and must stay accepted."""
    ok = _config(n_out=3, pipeline=[{"type": "Mixer", "name": "route"},
                                    {"type": "Filter", "channels": [2], "names": ["corr_2"]}],
                 filters={"corr_2": {"type": "Conv", "parameters": {"type": "Wav",
                                                                    "filename": "/f/c2.wav"}}})
    assert config_problems(ok) == []


def test_a_mixer_output_beyond_the_cards_width_is_refused():
    """`out 4 <- in 0` on a two-output card: the measurement excitation's broadcast, leaked.

    That one was found in a single request to /agent/engine after three explanations had been
    offered from reading the code. The mixer showed `out 4 <- in 0`, i.e. `out % 2` -- the
    measurement override reaching a routing change it had no business touching.
    """
    bad = _config(mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]},
                           {"dest": 4, "sources": [{"channel": 0, "gain": 0.0}]}])
    probs = config_problems(bad)
    assert any("maps output 4" in p for p in probs), probs


def test_a_mixer_input_beyond_the_capture_width_is_refused():
    """A send from an input the capture does not carry -- a 5.1 routing on a stereo bus."""
    bad = _config(mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]},
                           {"dest": 1, "sources": [{"channel": 5, "gain": 0.0}]}])
    probs = config_problems(bad)
    assert any("takes input 5" in p for p in probs), probs


def test_an_output_mapped_twice_is_refused():
    """Two answers for one speaker, and which wins is not for the engine to decide.

    It is exactly what a partial rebuild produces: the old mapping left in place and the new one
    appended, which reads as "the routing did apply" right up until the channel plays the wrong
    thing.
    """
    bad = _config(mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]},
                           {"dest": 1, "sources": [{"channel": 1, "gain": 0.0}]},
                           {"dest": 0, "sources": [{"channel": 1, "gain": -6.0}]}])
    probs = config_problems(bad)
    assert any("maps output 0 more than once" in p for p in probs), probs


def test_a_silent_output_is_not_refused():
    """A dest with no sources is how CamillaDSP writes silence, and it is LEGAL.

    A muted strip, an unrouted sub, a channel the card carries and the layout does not use. Making
    this a problem once trapped the user for real: the routing auto-applies only a problem-free
    config, so a single unrouted sub blocked every other edit -- including muting it -- from ever
    reaching the engine.
    """
    ok = _config(mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]},
                          {"dest": 1, "sources": []}])
    assert config_problems(ok) == []


def test_an_output_the_mixer_simply_omits_is_not_refused():
    """The other legal silence: a card opened wider than the layout uses.

    Cheap USB DACs accept exactly their own channel count, so a sub on a stereo card leaves
    channel 1 unused, and `_build_from_strips` builds the mapping from the strips -- an unused
    channel is absent, not empty. Both spellings must pass.
    """
    ok = _config(n_out=2, mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]}],
                 pipeline=[{"type": "Mixer", "name": "route"},
                           {"type": "Filter", "channels": [0], "names": ["corr_0"]}],
                 filters={"corr_0": {"type": "Conv", "parameters": {"type": "Wav",
                                                                    "filename": "/f/c0.wav"}}})
    assert config_problems(ok) == []


def test_a_mixer_built_for_a_different_layout_than_the_stream_is_refused():
    """Every index in range, and the whole thing still wrong.

    This is the shape of a routing change built for one layout reaching an engine opened for
    another: a six-output mixer handed to a two-channel stream. Nothing is individually out of
    bounds from the mixer's own point of view, which is why the check has to compare the mixer's
    declared width against the DEVICE's rather than only validating indices.
    """
    bad = _config(n_out=2, mixer_io=(2, 6),
                  mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]}],
                  pipeline=[{"type": "Mixer", "name": "route"},
                            {"type": "Filter", "channels": [0], "names": ["corr_0"]}],
                  filters={"corr_0": {"type": "Conv", "parameters": {"type": "Wav",
                                                                     "filename": "/f/c0.wav"}}})
    probs = config_problems(bad)
    assert any("declares 6 output(s)" in p and "has 2" in p for p in probs), probs


def test_a_capture_wider_than_the_routing_uses_is_not_refused():
    """The near-miss on the input side, and it is the appliance's normal state.

    snd-aloop requires both ends of a subdevice to agree, so a fan-out carrying an 8-channel
    source is OPENED as eight even when the routing uses two -- `_capture_channels` says so in as
    many words. The mixer therefore declares what the stream carries, and the routing decides what
    is used. A check that insisted the mixer's inputs match the routing's would refuse the
    appliance's own working config.
    """
    ok = _config(n_in=8, n_out=2,
                 mapping=[{"dest": 0, "sources": [{"channel": 0, "gain": 0.0}]},
                          {"dest": 1, "sources": [{"channel": 1, "gain": 0.0}]}])
    assert config_problems(ok) == []


def test_a_config_with_no_declared_widths_is_still_checkable():
    """Older and hand-written configs omit `channels`; the range checks must simply not apply.

    Silence rather than refusal, because refusing here would break the one path most likely to be
    used while diagnosing something else.
    """
    bare = {"filters": {"corr_0": {"type": "Conv"}},
            "mixers": {"route": {"mapping": [{"dest": 9, "sources": [{"channel": 7}]}]}},
            "pipeline": [{"type": "Mixer", "name": "route"},
                         {"type": "Filter", "channels": [9], "names": ["corr_0"]}]}
    assert config_problems(bare) == []
