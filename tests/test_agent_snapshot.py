"""One call must answer everything an investigation starts from, and must answer it when broken.

Measured over this project's agent transcripts: 5508 shell calls, roughly 500 of them an ad-hoc
`ssh antinode.local '...'` re-deriving the same appliance ground truth with a slightly different
inline script. Five to fifteen round trips at the start of every investigation, assembled by hand in
a different shape each time, so no two investigations could be compared.

`remote.snapshot()` replaces that. These guards are about the properties that make it worth using
rather than about any single number in it, because the numbers change and the properties are what
break silently:

* it must not raise when a subsystem is down -- that is exactly when it is wanted;
* the structural sections must be stable between calls, or a before/after diff is unreadable;
* a channel running UNCORRECTED must be visible in it. That failure has shipped three times and is
  silent every time.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import remote, remote_agent


class _FakeWS:
    def __init__(self, cfg_json: str):
        self._cfg = cfg_json

    def _cmd(self, name: str):
        assert name == "GetConfigJson", name
        return self._cfg


class _FakeEngine:
    def __init__(self, cfg_json: str, running: bool = True):
        self.ws = _FakeWS(cfg_json)
        self._running = running

    def running(self):
        return self._running


def _config_json(conv_channels) -> str:
    """A minimal but WELL-FORMED CamillaDSP config driving two outputs.

    Well-formed matters: the point of the corrected-channel assertion is that a config missing a
    correction is perfectly valid and wrong only against the one it displaces, so the fixture must
    not be detectably broken in some other way.
    """
    import json
    filters = {"volume": {"type": "Gain", "parameters": {"gain": 0.0}}}
    steps = []
    for ch in conv_channels:
        filters[f"corr_{ch}"] = {"type": "Conv", "parameters": {"type": "Wav",
                                                               "filename": f"fir_{ch}.wav"}}
        steps.append({"type": "Filter", "channels": [ch], "names": [f"corr_{ch}", "volume"]})
    return json.dumps({
        "devices": {"samplerate": 48000, "capture_samplerate": 44100,
                    "capture": {"device": "hw:Loopback,1,1", "format": "S32_LE"},
                    "playback": {"device": "hw:Audio", "format": "S32_LE"},
                    "resampler": {"type": "AsyncSinc"}, "enable_rate_adjust": True},
        "filters": filters,
        "mixers": {"route": {"channels": {"in": 2, "out": 2}, "mapping": [
            {"dest": 0, "sources": [{"channel": 0, "gain": 0.0, "inverted": False}]},
            {"dest": 1, "sources": [{"channel": 1, "gain": 0.0, "inverted": False}]}]}},
        "pipeline": [{"type": "Mixer", "name": "route"}] + steps})


def test_the_snapshot_carries_every_section_an_investigation_starts_from():
    """The sections are the contract. Dropping one sends the next agent back to ad-hoc ssh."""
    d = remote.snapshot()
    for section in ("host", "playing", "programme", "routing", "plan", "engines", "cards", "live"):
        assert section in d, f"the snapshot lost its {section!r} section"


def test_the_snapshot_answers_even_when_a_subsystem_is_broken(monkeypatch):
    """A failure is recorded IN its section; every other section still answers.

    The moment this is most wanted is the moment something is broken. A snapshot that refuses
    because one subsystem is down is worthless exactly then -- and that is not hypothetical here:
    `path_plan` reads the hardware and raises off-appliance all the time.
    """
    def boom():
        raise RuntimeError("the plan could not be solved")
    monkeypatch.setattr(remote_agent, "path_plan", boom)

    d = remote.snapshot()                    # must not raise
    assert "error" in d["plan"], "a broken subsystem must record its failure, not hide it"
    assert "the plan could not be solved" in d["plan"]["error"]
    assert "host" in d and "routing" in d, "one broken section took the others with it"


def test_volatile_readings_are_kept_out_of_the_structural_sections():
    """Everything but `live` must be stable between two calls, or before/after diffing is noise.

    Levels and the resampler servo change on every read. Mixing them into the structural sections
    would mean every diff showed a difference, which is the same as showing none.
    """
    import json
    a, b = remote.snapshot(), remote.snapshot()
    a.pop("live"), b.pop("live")
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True), \
        "a structural section changed between two consecutive reads"


def test_the_snapshot_carries_no_timestamp():
    """For the same reason: a clock in the payload makes every diff report a change."""
    import json
    text = json.dumps(remote.snapshot()).lower()
    for word in ("timestamp", "uptime", '"at":', "elapsed"):
        assert word not in text, f"{word} in the payload defeats before/after diffing"


def test_a_channel_running_uncorrected_is_visible(monkeypatch):
    """`conv_channels` is the load-bearing field, and it must report what the ENGINE has.

    This is the failure that has shipped three times -- a secondary engine built with no Conv
    filters so a subwoofer ran uncorrected for a session; a routing follow that dropped every Conv;
    a routing change carrying the measurement excitation's sends. Every one of them was silent:
    playback continued, no error anywhere, and the room simply sounded wrong. A snapshot that
    cannot show it is not worth taking.
    """
    both = _FakeEngine(_config_json([0, 1]))
    only_one = _FakeEngine(_config_json([0]))
    monkeypatch.setattr(remote.PLAY, "engines",
                        lambda: [("hw:Audio", both), ("hw:Audio_1", only_one)])

    eng = remote.snapshot()["engines"]
    assert eng["hw:Audio"]["conv_channels"] == [0, 1]
    assert eng["hw:Audio_1"]["conv_channels"] == [0], \
        "the engine missing a correction did not show it"
    assert eng["hw:Audio"]["running"] is True
    # And the structural facts an investigation asks for next, in the same call.
    assert eng["hw:Audio"]["capture"]["device"] == "hw:Loopback,1,1"
    assert eng["hw:Audio"]["playback"]["device"] == "hw:Audio"
    assert eng["hw:Audio"]["rate_adjust"] is True
    # [channel, gain, inverted]. The polarity flag was added on 2026-09-06 because a matrix
    # routing is DEFINED by it: `SL = g*(Ls - Rs)` and `SL = g*(Ls + Rs)` have identical channels
    # and identical gains and are opposite designs, one cancelling correlated content and one
    # doubling it. Without the flag a matrix could not be verified from outside the engine at all.
    assert eng["hw:Audio"]["route"] == [{"out": 0, "from": [[0, 0.0, False]]},
                                        {"out": 1, "from": [[1, 0.0, False]]}]


def test_an_engine_that_will_not_answer_does_not_hide_the_other(monkeypatch):
    """One dead engine must not blank the group. `CAM.running()` reporting only the primary is
    exactly how a dead second card left the API saying `corrected` while the sub was silent."""
    class _Dead:
        ws = None

        def running(self):
            raise OSError("connection refused")

    monkeypatch.setattr(remote.PLAY, "engines",
                        lambda: [("hw:Audio", _FakeEngine(_config_json([0, 1]))),
                                 ("hw:Audio_1", _Dead())])
    eng = remote.snapshot()["engines"]
    assert eng["hw:Audio"]["conv_channels"] == [0, 1], "a dead engine took a healthy one with it"
    assert "unknown" in str(eng["hw:Audio_1"]["running"]) \
        or "config_error" in eng["hw:Audio_1"], "the dead engine was reported as healthy"


def test_the_live_section_says_that_silence_is_not_a_fault():
    """The caveat must travel with the number.

    A quiet meter proves nothing when nothing is being played, and that has been misread here
    before -- `snd_pcm_recover`'s silent flag meant the tee healed capture xruns and told nobody,
    so every counter honestly read zero for hours. Whoever reads `live.levels` gets the warning in
    the payload rather than in a document they have not opened.
    """
    live = remote.snapshot()["live"]
    assert "note" in live and "not a fault" in live["note"]
