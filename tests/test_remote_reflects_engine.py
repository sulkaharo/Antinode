"""The remote's statuses are what the ENGINE is doing, not what was asked for.

Each of these was wrong on the appliance on 2026-09-26, with analog direct live:

* `/agent/sources` said TOSLINK was playing while the engine captured the HDMI extractor on the
  ADC -- the TV's optical copy is still live on the bus, so the arbiter's winner was a true fact
  about the wrong thing;
* the profile it named was `engaged.json`'s selection, not what the width rule had substituted;
* the spectrum, drawn from the bus, passed for what the room was hearing;
* `analog_direct` and `width_profiles` could only be changed by editing JSON on the Pi.
"""
import pytest

from corrector import arbiter, direct, remote_agent, srcformat, store
from corrector.service_state import STATE

ADC = "hw:sndrpihifiberry"
FANOUT = "hw:Loopback,1,1"


def _bus(tv_live=True, airplay_live=False):
    rows = [arbiter.Source(name="AirPlay", kind="airplay", device="hw:Loopback,1,0",
                           active=airplay_live),
            arbiter.Source(name="TOSLINK", kind="toslink", device="hw:Loopback,1,4",
                           active=tv_live)]
    live = [s for s in rows if s.active]
    return arbiter.Decision(source=live[0] if live else None, why="test"), rows


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    monkeypatch.setattr(direct, "analog_device", lambda: ADC)
    monkeypatch.setattr(store, "list_profiles", lambda: ["7.1", "7.1 FIR for 2.1"])
    return tmp_path


def test_analog_direct_names_the_hdmi_input_as_playing_not_the_bus(home):
    direct.save(analog_direct=True)
    decision, rows = _bus(tv_live=True)
    v = remote_agent.sources_view(decision, rows, ADC, [-20.0, -21.0, -100, -100, -100, -100])
    assert v["playing"] == "HDMI"
    assert v["bus"] == "TOSLINK"          # still reported, under its own name
    assert v["input"] == "analog"
    by = {r["name"]: r for r in v["sources"]}
    assert by["HDMI"]["heard"] and by["HDMI"]["active"]
    assert by["TOSLINK"]["active"] and not by["TOSLINK"]["heard"]
    assert "165 ms behind" in v["spectrum"]


def test_a_silent_adc_is_heard_but_not_active(home):
    direct.save(analog_direct=True)
    decision, rows = _bus(tv_live=False)
    v = remote_agent.sources_view(decision, rows, ADC, [-100.0] * 6)
    hdmi = [r for r in v["sources"] if r["name"] == "HDMI"][0]
    assert hdmi["heard"] and not hdmi["active"]
    assert "silent" in v["why"]
    assert "not available" in v["spectrum"]


def test_on_the_fan_out_the_view_is_the_arbiters_decision(home):
    decision, rows = _bus(tv_live=False, airplay_live=True)
    v = remote_agent.sources_view(decision, rows, FANOUT, [-20.0] * 6)
    assert v["playing"] == v["bus"] == "AirPlay"
    assert v["input"] == "bus"
    assert [r["name"] for r in v["sources"] if r["heard"]] == ["AirPlay"]
    assert "HDMI" not in {r["name"] for r in v["sources"]}


def test_the_running_profile_names_the_rule_that_chose_it(home, monkeypatch):
    """The reason comes from the RULES, not from a memo of which rule ran last.

    It used to read `STATE.width_profile` and `STATE.direct_profile`. The first went stale when
    another path restarted the engine; the second is written by every `_play`, so it could name the
    width rule's pick as the optical input's low-latency profile.
    """
    from corrector import store
    monkeypatch.setattr(store, "list_profiles", lambda: ["7.1", "7.1 FIR for 2.1"])
    direct.save(width_profiles={"2.0": "7.1 FIR for 2.1"})
    monkeypatch.setattr(STATE, "programme_label", "2.0")
    monkeypatch.setattr(STATE, "running_profile", "7.1 FIR for 2.1")
    from corrector.remote_play import running_profile_view
    v = running_profile_view("7.1")
    assert v["running_profile"] == v["wanted_profile"] == "7.1 FIR for 2.1"
    assert "width" in v["running_why"]
    # The 2026-09-27 fault, as the view shows it: the rules choose the FIR, the engine runs 7.1.
    monkeypatch.setattr(STATE, "running_profile", "7.1")
    v = running_profile_view("7.1")
    assert v["running_why"] == "" and v["wanted_profile"] == "7.1 FIR for 2.1"


def test_play_records_what_it_engaged(monkeypatch):
    """`_play` is the ONE writer. Asserted from its source so the guard cannot pass on a stub."""
    import ast, inspect
    from corrector import remote_play
    tree = ast.parse(inspect.getsource(remote_play._play))
    writes = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Attribute) and t.attr == "running_profile"]
    assert writes, "_play no longer records STATE.running_profile"


def test_the_mode_edit_refuses_what_would_play_the_wrong_thing(home):
    with pytest.raises(ValueError):
        direct.apply_mode_edit({"analog_direct": "yes"})
    with pytest.raises(ValueError):
        direct.apply_mode_edit({"width_profiles": {"2.0": "no such profile"}})
    with pytest.raises(ValueError):
        direct.apply_mode_edit({"width_profiles": {"7.1": "7.1"}})
    with pytest.raises(ValueError):
        direct.apply_mode_edit({"toslink_direct": True})
    assert direct.load() == {}             # a refused edit writes nothing


def test_the_mode_edit_merges_and_clears(home):
    direct.save(toslink_profile="keep me")
    direct.apply_mode_edit({"width_profiles": {"2.0": "7.1 FIR for 2.1", "2.1": "7.1 FIR for 2.1"}})
    v = direct.apply_mode_edit({"analog_direct": True, "width_profiles": {"2.1": ""}})
    assert v["analog_direct"] is True
    assert v["width_profiles"] == {"2.0": "7.1 FIR for 2.1"}
    assert direct.load()["toslink_profile"] == "keep me"


def test_describe_emits_only_labels_in_widths():
    """`width_profiles` keys are validated against WIDTHS; a label describe() gains and WIDTHS
    lacks would be a mapping the owner could never set."""
    import itertools
    roles = {0: "FL", 1: "FR", 2: "C", 3: "LFE", 4: "RL", 5: "RR"}
    seen = set()
    for n in range(1, 7):
        for active in itertools.combinations(range(6), n):
            label = srcformat.describe(active, roles)
            if not label.endswith("channel(s)"):
                seen.add(label)
    assert seen == set(srcformat.WIDTHS)


# ---- the fallback: a stream takes the room from the HDMI extractor, and gives it back ----------

from corrector import feeder  # noqa: E402


@pytest.mark.parametrize("kind,want", [("airplay", FANOUT), ("bluetooth", FANOUT), ("upnp", FANOUT),
                                       ("toslink", ADC), ("hardware", ADC), ("", ADC)])
def test_analog_direct_yields_to_streams_only(home, monkeypatch, kind, want):
    direct.save(analog_direct=True)
    monkeypatch.setattr(feeder, "_LAST_KIND", kind)
    assert direct.engine_capture(FANOUT) == want


def test_with_analog_off_a_stream_changes_nothing(home, monkeypatch):
    monkeypatch.setattr(feeder, "_LAST_KIND", "airplay")
    monkeypatch.setattr(direct, "_live_source_device", lambda: "hw:Loopback,1,6")
    assert direct.engine_capture(FANOUT) == FANOUT


def test_on_the_fan_out_the_overlay_is_the_ordinary_bus_config(home, monkeypatch):
    """Keyed on the DEVICE: a fallen-back engine must get the resampler back, not the ADC stanza."""
    direct.save(analog_direct=True)
    cfg = {"devices": {"capture": {"device": FANOUT}, "resampler": {"type": "AsyncSinc"},
                       "enable_rate_adjust": True}}
    import copy
    assert direct.overlay(copy.deepcopy(cfg), FANOUT) == cfg


def test_tick_records_the_winners_kind(monkeypatch):
    src = arbiter.Source(name="AirPlay", kind="airplay", device="hw:Loopback,1,6", active=True)
    monkeypatch.setattr(feeder, "pick_now", lambda cap, now=None: (arbiter.Decision(src, "x"), 0.0))
    monkeypatch.setattr(feeder, "source", lambda: "hw:Loopback,1,6")      # already feeding it
    monkeypatch.setattr(feeder, "_LAST_KIND", "")
    feeder.tick("hw:Loopback,1,1")
    assert feeder.winner_kind() == "airplay"
    monkeypatch.setattr(feeder, "pick_now", lambda cap, now=None: (arbiter.Decision(None, "x"), 0.0))
    monkeypatch.setattr(feeder, "source", lambda: "")
    feeder.tick("hw:Loopback,1,1")
    assert feeder.winner_kind() == ""


class _Meter:
    def __init__(self, lv): self.lv = lv
    def levels(self): return self.lv


class _Play:
    def __init__(self, rms): self.rms = rms
    def levels(self): return {"capture_rms": self.rms}


def test_the_stream_gate_reads_the_bus_not_the_engine(home, monkeypatch):
    """The circularity the fallback would otherwise have: in analog direct the engine hears the ADC,
    so a gate that asked the engine would judge AirPlay by the Apple TV."""
    import corrector.remote as remote
    direct.save(analog_direct=True)
    monkeypatch.setattr(remote, "PLAY", _Play([-20.0, -20.0]))           # the ADC: loud
    monkeypatch.setattr(STATE, "direct_capture", ADC)
    monkeypatch.setattr(STATE, "bus", _Meter([-200.0, -200.0]))          # the bus: silent
    assert feeder._bus_level() == -200.0
    monkeypatch.setattr(STATE, "bus", _Meter(None))                      # meter stale
    assert feeder._bus_level() is None                                   # no evidence, not -20
    monkeypatch.setattr(STATE, "direct_capture", FANOUT)                 # engine on the bus
    assert feeder._bus_level() == -20.0
