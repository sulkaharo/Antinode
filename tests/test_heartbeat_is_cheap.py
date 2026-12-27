"""The transport heartbeat must not enumerate hardware.

Reported: a Python process at 14% in `top` on the appliance, only while the Mac app was connected,
with the Pi's fan audibly running. Measured rather than argued:

    /api/state                       76.75 ms of CPU per call
      of which _outputs()            48.70 ms
    desktop polls /api/state at      4 Hz

which is roughly 30% of one core spent asking which sound cards are plugged in, four times a
second, for as long as the app is open. The die sat at 63 C against a fan that ramps around 60.

`query_devices` is not doing anything wrong -- it re-initialises PortAudio's enumeration and
reconciles it against ALSA's card list, because a device the engine is playing through reports
zero usable channels and would otherwise vanish from the picker. It is simply an answer about
which hardware is plugged in, asked at the rate of a level meter.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector import remote_play as RP  # noqa: E402


def _counting(monkeypatch):
    calls = {"n": 0}

    def fake(rescan=False):
        calls["n"] += 1
        return [{"index": 0, "name": "DAC", "in": 0, "out": 8},
                {"index": 1, "name": "Mic", "in": 2, "out": 0}]

    import corrector.measure as m
    monkeypatch.setattr(m, "query_devices", fake)
    RP.invalidate_outputs()
    return calls


def test_the_heartbeat_enumerates_once_not_once_per_poll(monkeypatch):
    calls = _counting(monkeypatch)
    for _ in range(40):                       # ten seconds of polling at 4 Hz
        RP._outputs()
    assert calls["n"] == 1, f"forty heartbeats enumerated the hardware {calls['n']} times"


def test_it_still_answers_correctly(monkeypatch):
    _counting(monkeypatch)
    assert RP._outputs() == ["DAC"], "only devices that can PLAY belong in this list"
    assert RP._outputs() == ["DAC"], "the cached answer differs from the fresh one"


def test_the_cache_expires(monkeypatch):
    """Hardware does get plugged in, and nobody should have to restart the service for it."""
    calls = _counting(monkeypatch)
    RP._outputs()
    RP._OUTPUTS_CACHE["at"] -= RP.OUTPUTS_TTL_S + 1.0
    RP._outputs()
    assert calls["n"] == 2, "the list was cached forever"


def test_an_explicit_rescan_drops_it(monkeypatch):
    """A rescan is the one request that must never be answered from a cache."""
    calls = _counting(monkeypatch)
    RP._outputs()
    RP.invalidate_outputs()
    RP._outputs()
    assert calls["n"] == 2, "a rescan was served the stale list"


def test_the_ttl_is_short_enough_to_be_invisible():
    assert 1.0 <= RP.OUTPUTS_TTL_S <= 30.0, RP.OUTPUTS_TTL_S
