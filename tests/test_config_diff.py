"""The running engine, compared against the routing that was configured.

The question CLAUDE.md's opening exists because of: three explanations for a 2.0-into-5.1 routing
were offered from reading the code, all three were wrong, and one request to `/agent/engine` settled
it. A hot-swap goes over the websocket and never rewrites `live.yml`, so the file on disk cannot
answer "did my change actually land" either.

**Most of these tests are about NOT reporting a difference.** A diff tool that cries wolf is a tool
nobody reads, and this one has two large legitimate sources of difference built into the system:

* the running config is the NARROWED variant, so on a stereo programme a 5.1 routing correctly runs
  with its rears unrouted;
* the compiler FOLDS the measurement's level trims and alignment delays into each strip's own gain
  and delay, so the live numbers differ from the routing's by design.

Both were observed on the appliance while this was written -- outputs 4 and 5 unrouted, the sub
delayed 6.125 ms, the front-left trimmed 0.20 dB, and nothing wrong.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import configdiff

DEV = "hw:Audio"


def _routing(**over):
    """A 2.1: two mains high-passed at 80 Hz, a sub low-passed, all on one card."""
    strips = [
        {"out": 0, "name": "FL", "role": "main", "source": "corrected", "device": DEV,
         "device_channel": 0, "mute": False, "muted": False, "gain_db": 0.0, "delay_ms": 0.0,
         "sends": [{"input": 0, "gain_db": 0.0}],
         "highpass": {"freq": 80.0, "order": 4, "type": "LinkwitzRiley"}, "lowpass": None},
        {"out": 1, "name": "FR", "role": "main", "source": "corrected", "device": DEV,
         "device_channel": 1, "mute": False, "muted": False, "gain_db": 0.0, "delay_ms": 0.0,
         "sends": [{"input": 1, "gain_db": 0.0}],
         "highpass": {"freq": 80.0, "order": 4, "type": "LinkwitzRiley"}, "lowpass": None},
        {"out": 2, "name": "SUB", "role": "sub", "source": "corrected", "device": DEV,
         "device_channel": 2, "mute": False, "muted": False, "gain_db": 0.0, "delay_ms": 0.0,
         "sends": [{"input": 0, "gain_db": -6.0}, {"input": 1, "gain_db": -6.0}],
         "highpass": None, "lowpass": {"freq": 80.0, "order": 4, "type": "LinkwitzRiley"}},
    ]
    cfg = {"inputs": 2, "outputs": 3, "strips": strips}
    cfg.update(over)
    return cfg


def _engine(*, route=None, chain=None, params=None):
    if route is None:
        route = [{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
                 {"out": 2, "from": [[0, -6.0], [1, -6.0]]}]
    if chain is None:
        chain = [{"ch": [0], "names": ["corr_0", "hp_0", "volume"]},
                 {"ch": [1], "names": ["corr_1", "hp_1", "volume"]},
                 {"ch": [2], "names": ["corr_2", "lp_2", "volume"]}]
    if params is None:
        params = {"corr_0": {}, "corr_1": {}, "corr_2": {},
                  "hp_0": {"freq": 80.0}, "hp_1": {"freq": 80.0}, "lp_2": {"freq": 80.0},
                  "volume": {"gain": -12.0}}
    return {"engines": {DEV: {"route": route, "chain": chain, "params": params}}}


def test_an_engine_that_matches_its_routing_reports_nothing():
    """The baseline, and the one that matters most: without it every check below could be noise."""
    assert configdiff.differences(_routing(), _engine()) == []


def test_a_send_the_engine_does_not_have_is_reported():
    """The shape behind "changing profile no longer causes the music to pause, so I think the
    profile is not actually being applied"."""
    eng = _engine(route=[{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": []},
                         {"out": 2, "from": [[0, -6.0], [1, -6.0]]}])
    diffs = configdiff.differences(_routing(), eng)
    assert any("FR" in d and "routing sends [1], engine has []" in d for d in diffs), diffs


def test_a_send_the_engine_invented_is_reported():
    """The `out 4 <- in 0` shape: the measurement excitation's broadcast leaking into a routing."""
    eng = _engine(route=[{"out": 0, "from": [[0, 0.0], [1, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
                         {"out": 2, "from": [[0, -6.0], [1, -6.0]]}])
    diffs = configdiff.differences(_routing(), eng)
    assert any("FL" in d and "engine has [0, 1]" in d for d in diffs), diffs


def test_a_narrowed_programme_is_not_reported_as_a_difference():
    """The false positive that would have made this tool useless.

    Observed live: a 5.1 routing on a stereo programme runs with outputs 4 and 5 unrouted, and
    nothing is wrong. Reporting two dead speakers every time somebody plays an album trains the
    reader to ignore the tool, which costs more than the tool was worth.
    """
    routing = _routing()
    routing["strips"].append(
        {"out": 3, "name": "RL", "role": "main", "source": "corrected", "device": DEV,
         "device_channel": 3, "mute": False, "muted": False, "gain_db": 0.0, "delay_ms": 0.0,
         "sends": [{"input": 4, "gain_db": 0.0}], "highpass": None, "lowpass": None})
    eng = _engine(route=[{"out": 0, "from": [[0, 0.0]]}, {"out": 1, "from": [[1, 0.0]]},
                         {"out": 2, "from": [[0, -6.0], [1, -6.0]]},
                         {"out": 3, "from": []}],
                  chain=[{"ch": [0], "names": ["corr_0", "hp_0"]},
                         {"ch": [1], "names": ["corr_1", "hp_1"]},
                         {"ch": [2], "names": ["corr_2", "lp_2"]},
                         {"ch": [3], "names": ["corr_3"]}],
                  params={"corr_0": {}, "corr_1": {}, "corr_2": {}, "corr_3": {},
                          "hp_0": {"freq": 80.0}, "hp_1": {"freq": 80.0}, "lp_2": {"freq": 80.0}})
    # Inputs 0 and 1 are live; input 4 is not, so the rear is correctly unrouted.
    assert configdiff.differences(routing, eng, active={0, 1}) == []
    # ...and with the full programme it IS a difference, or the check above proves nothing.
    diffs = configdiff.differences(routing, eng, active={0, 1, 4})
    assert any("RL" in d for d in diffs), diffs


def test_a_speaker_playing_uncorrected_is_reported():
    """Three shipped configs had this and every one of them played."""
    eng = _engine(chain=[{"ch": [0], "names": ["corr_0", "hp_0"]},
                         {"ch": [1], "names": ["hp_1"]},
                         {"ch": [2], "names": ["corr_2", "lp_2"]}])
    diffs = configdiff.differences(_routing(), eng)
    assert any("FR" in d and "UNCORRECTED" in d for d in diffs), diffs


def test_a_crossover_the_engine_disagrees_about_is_reported():
    """A crossover that did not follow a routing edit is inaudible until you listen for it."""
    p = dict(_engine()["engines"][DEV]["params"])
    p["hp_0"] = {"freq": 120.0}
    diffs = configdiff.differences(_routing(), _engine(params=p))
    assert any("FL" in d and "120 Hz in the engine, 80 Hz in the routing" in d for d in diffs), diffs


def test_a_missing_crossover_is_reported():
    p = {k: v for k, v in _engine()["engines"][DEV]["params"].items() if k != "lp_2"}
    diffs = configdiff.differences(_routing(), _engine(params=p))
    assert any("SUB" in d and "the engine has none" in d for d in diffs), diffs


def test_a_muted_strip_the_engine_still_feeds_is_reported():
    """Muting was honoured only in a comment once, so a muted channel went on playing.

    Both spellings are asserted. `/agent/config` uses `mute` (the dataclass field) and the
    snapshot's summary uses `muted`; the first version of this checker read only `muted`, so a
    mute in the REAL routing -- the one it is pointed at -- would never have been detected. The
    fixture happened to use the spelling the code read, which is how a test can confirm its own
    assumption instead of the behaviour.
    """
    for key in ("mute", "muted"):
        routing = _routing()
        routing["strips"][1].pop("mute", None)
        routing["strips"][1].pop("muted", None)
        routing["strips"][1][key] = True
        diffs = configdiff.differences(routing, _engine())
        assert any("FR" in d and "muted" in d for d in diffs), (key, diffs)


def test_the_measurements_trims_and_delays_are_notes_rather_than_differences():
    """The other large legitimate difference, and it must not be flagged.

    The compiler folds `inter_channel_align`'s output into each strip's own gain and delay, so the
    live numbers differ from the routing's by design. Observed live: the sub delayed 6.125 ms and
    the front-left trimmed 0.20 dB, with the routing asking for neither. Reporting them as faults
    would bury the real ones; not reporting them at all would lose the answer to "why is this
    speaker quieter".
    """
    p = dict(_engine()["engines"][DEV]["params"])
    p["lvl_0"] = {"gain": -0.2}
    p["dly_2"] = {"delay": 6.125, "unit": "ms"}
    eng = _engine(params=p)
    assert configdiff.differences(_routing(), eng) == [], "a folded trim was reported as a fault"

    lines = configdiff.notes(_routing(), eng)
    assert any("FL" in ln and "-0.20 dB" in ln for ln in lines), lines
    assert any("SUB" in ln and "6.125" in ln for ln in lines), lines


def test_nothing_to_compare_says_so_rather_than_reporting_agreement():
    """An empty answer must never read as "they match" -- the vacuous-green failure again."""
    assert configdiff.differences({"strips": []}, _engine())
    assert configdiff.differences(_routing(), {"engines": {}})


def test_sends_are_read_from_either_shape():
    """`/agent/config` gives send dicts; the snapshot summary gives bare ints.

    Comparing the wrong one silently is how this tool produced five false differences on its first
    live run -- against the summary, which omits crossovers entirely.
    """
    routing = _routing()
    for st in routing["strips"]:
        st["sends"] = [s["input"] for s in st["sends"]]
    assert configdiff.differences(routing, _engine()) == []
