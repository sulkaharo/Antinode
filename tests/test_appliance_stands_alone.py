"""The appliance keeps playing calibrated audio with the desktop shut down and after a reboot.

Stated by the user as the goal, 2026-08-29: *"I can shut down the mac, reboot the Pi and keep
hearing the calibrated audio."* That is a property of the WHOLE system rather than of any one
field, and it is the thing six separate bug reports were circling -- an output that reverts to
loopback, a 5.1 choice that comes back as 2.1, two interfaces disagreeing about which profile is
engaged, a volume that jumps when a tab opens.

So this file tests the property, not the fields. The question each test asks is the same: **if the
desktop never speaks again, does the appliance still produce the same engine configuration?**
Anything that differs between "the Mac started it" and "the Pi resumed it by itself" is a value the
desktop owns and the appliance needs, which is exactly the D3 debt list.

`tests/test_survives_restart.py` covers the individual stores round-tripping. This is the level
above: the composed result.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector.runtime import Playback


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated CORRECTOR_HOME, the way `test_survives_restart.py` does it.

    Both readers reach the store separately, and a test that patched only one would pass while the
    appliance forgot everything on boot.
    """
    monkeypatch.setattr("corrector.store.home", lambda: str(tmp_path))
    return tmp_path


def test_the_appliances_own_play_path_sets_every_field_the_desktop_sends():
    """A Playback built by the appliance must not be missing a field the desktop's carries.

    `remote_play._play` builds the same `Playback` the desktop sends, from the appliance's own
    profile store and `hardware.json` -- that is the whole ownership model, and it works for
    thirteen of the fifteen fields. This asserts the LIST, read out of the source of both builders,
    so a field added to one and not the other is caught when it is added rather than when a room
    sounds different.

    Read with `ast` and not by calling either: `_play` needs a store, a routing and an engine.
    """
    import ast

    from tests.split_modules import SRC

    def fields_set_by(module, func):
        tree = ast.parse(open(os.path.join(SRC, module), encoding="utf-8").read())
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == func)
        for call in ast.walk(fn):
            if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "Playback":
                return {kw.arg for kw in call.keywords if kw.arg}
        raise AssertionError(f"{module}:{func} no longer constructs a Playback")

    appliance = fields_set_by("remote_play.py", "_play")
    desktop = fields_set_by("gui_workers.py", "_camilla_worker")

    # Fields the desktop legitimately owns: they describe THIS machine or a design not yet saved.
    #
    # `bass` is here on the strength of a measurement, not an opinion: `runtime_local.start` sets
    # `pb.bass = None` whenever a routing is present, because the routing's own crossovers already
    # do bass management and applying both reproduces the band twice. The appliance always has a
    # routing, so the field is inert there by construction.
    DESKTOP_ONLY = {"capture_loopback", "capture", "output", "hw", "in_channels", "volume", "bass"}
    missing = sorted(desktop - appliance - DESKTOP_ONLY)
    assert not missing, (
        f"the desktop sends {missing} and the appliance's own play path does not set them, so a "
        f"Pi-only resume plays with the default instead. Either the appliance should read the "
        f"value from its own store (docs/agent-todo.md D3), or the field belongs in DESKTOP_ONLY "
        f"above with a reason.")


def test_the_makeup_gain_is_an_appliance_fact_and_survives_the_desktop_going_away(home):
    """`makeup_db` lands in the same gain as the master fader, so a default of 0 is a level change.

    `export` builds the volume filter at `volume_db + makeup_db`. The value was a DESKTOP slider in
    the Mac's `settings.json`, sent with every `/api/start`, and the appliance's own play path had
    nothing to set -- so the same profile played quieter after a Pi-only resume, by however much
    clip-safety headroom the correction had asked for. Quieter is the safe direction and still not
    the same system.

    It is stored beside the master volume now, in the appliance's own `volume.json`, because it is
    the same kind of fact and lands in the same place. Asserted through the real store and a fresh
    read, the way `test_survives_restart.py` does it: a test that set `STATE.makeup_db` and read it
    back would pass on an appliance that forgets on boot.
    """
    import json

    from corrector import remote_volume

    remote_volume._save_volume(-4.5, 3.4)
    with open(os.path.join(home, "volume.json"), encoding="utf-8") as fh:
        assert json.load(fh) == {"db": -4.5, "makeup_db": 3.4}
    assert remote_volume._load_makeup() == 3.4, "a fresh read must find the makeup gain"
    assert remote_volume._load_volume() == -4.5

    # The knob writes the level and has no opinion about makeup. It must not zero it.
    remote_volume._save_volume(-12.0)
    assert remote_volume._load_makeup() == 3.4, (
        "a volume-only write erased the makeup gain -- every knob detent would silently change "
        "the level the correction plays at")
    assert remote_volume._load_volume() == -12.0


def test_loudness_already_travels_with_the_profile_and_not_with_the_request():
    """The other half of D3, measured: loudness is ALREADY an appliance fact. It needed no fix.

    `_play` reads `meta["loudness"]` and `meta["loudness_ref"]` off the profile the appliance
    stores, so a Pi-only resume applies exactly what the profile was designed with. The item said
    "loudness and makeup_db still travel with the request"; half of that was already untrue, and
    checking beat assuming.
    """
    import ast

    from tests.split_modules import SRC

    tree = ast.parse(open(os.path.join(SRC, "remote_play.py"), encoding="utf-8").read())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_play")
    src = ast.unparse(fn)
    assert "meta.get('loudness')" in src or 'meta.get("loudness")' in src, (
        "the appliance no longer reads loudness off the profile; a Pi-only resume would play "
        "without the loudness curve the correction was designed with")
    assert "loudness_ref" in src, (
        "the loudness reference must come from the profile too -- the curve is meaningless "
        "without the level it is referenced to")


def test_a_fresh_start_actually_applies_the_modal_decay_shaping():
    """The link that was missing: `Camilla` never handed `cap_sections` to the config builder.

    `export.build_config` has taken `cap_sections` all along, and only `_hotswap_pipeline` and the
    measurement path ever supplied it. So a fresh START -- every boot resume, every profile change,
    every desktop `/api/start` -- built a config with **no modal decay shaping at all**, silently,
    while `Playback.cap` carried the coefficients the whole way and was dropped at the last step.

    Found on the reference appliance, not by reading: its engaged profile's `meta.json` carries a
    cap section for channel 4 and `/agent/engine` showed that channel's chain as
    `corr_4, hp_4, volume, limiter`. No `cap_4_0` anywhere.

    Driven through the real `_config` rather than asserted against the source, because the defect
    was a missing keyword argument -- exactly the thing a source scan reports as present because
    the WORD appears three lines away in a docstring.
    """
    import dataclasses

    from corrector import layouts
    from corrector.camilla import Camilla

    strips = [dataclasses.replace(s, device="hw:Test")
              for s in layouts.to_hardware("5.1").strips]
    sections = {4: [{"b": [1.0, -2.0, 1.0], "a": [1.0, -1.9, 0.9]}]}

    def built(cap):
        return Camilla()._config("corrected", 48000, 6, {}, "hw:Loopback,1,1", "hw:Test",
                                 None, None, None, None, 0.0, None,
                                 strips=strips, in_channels=6, cap_sections=cap)

    with_cap = sorted(k for k in built(sections).get("filters", {}) if k.startswith("cap_"))
    assert with_cap == ["cap_4_0"], (
        f"a start carrying modal shaping produced {with_cap or 'no'} cap filters. The shaping is "
        f"designed, saved into the profile, and then dropped on the floor -- which is silent in "
        f"every log and audible in the room.")

    # ...and the control, without which the assertion above could pass on a builder that emits a
    # cap filter unconditionally.
    assert not [k for k in built(None).get("filters", {}) if k.startswith("cap_")], (
        "cap filters appear with no modal shaping requested")


def test_passthrough_never_gets_the_correction_s_shaping():
    """Modal shaping is part of the CORRECTION, so passthrough must be flat.

    Passthrough exists to hear the system uncorrected. A biquad that survived into it would make
    the comparison a lie, and the same mistake has already been made once here with the channel
    gains and delays -- which is why `_config` gates those on `mode == "corrected"` too.
    """
    import dataclasses

    from corrector import layouts
    from corrector.camilla import Camilla

    strips = [dataclasses.replace(s, device="hw:Test")
              for s in layouts.to_hardware("5.1").strips]
    cfg = Camilla()._config("passthrough", 48000, 6, {}, "hw:Loopback,1,1", "hw:Test",
                            None, None, None, None, 0.0, None,
                            strips=strips, in_channels=6,
                            cap_sections={4: [{"b": [1.0, -2.0, 1.0], "a": [1.0, -1.9, 0.9]}]})
    assert not [k for k in cfg.get("filters", {}) if k.startswith("cap_")], (
        "passthrough carries the correction's modal shaping, so it is not passthrough")


def test_the_modal_shaping_lands_on_the_speaker_it_was_designed_for():
    """A logical-keyed dict indexed with a hardware channel. This repo's oldest recurring fault.

    `cap` is keyed by LOGICAL channel, like the corrections; the compiler keys filters by the
    CARD's local channel. On the reference appliance the sub is logical output 4 and hardware
    channel 3, because outputs 2 and 3 (the rears) carry no sends -- so shipping `pb.cap`
    unremapped put a 68 Hz decay section designed for the SUB onto a rear whose mixer row is
    empty. It would have been completely inaudible and completely wrong.

    It was caught on the appliance a minute after deploying, by reading `/agent/engine` and
    noticing `cap_4_0` on a channel whose route was `[]` -- not by the suite, which had no test
    for it. `runtime_local` already carried a comment about exactly this happening to the level
    trims. **Adding a second logical-keyed dict and remapping only the first is how the comment
    came to be there, and it is how it nearly happened again.**
    """
    from corrector.hardware import Crossover, HardwareConfig, Send, Strip

    # The reference appliance's own routing, which is where this was found: five logical outputs
    # on one 6-channel card, wired so the SUB is logical 4 and hardware 3 while the rears sit on
    # hardware 4 and 5. `device_channel` is what makes the two numberings differ, and a fixture
    # without it remaps to identity and proves nothing.
    cfg = HardwareConfig(inputs=2, outputs=5, enabled=True, strips=[
        Strip(out=0, name="FL", role="main", device_channel=0,
              sends=[Send(input=0)], device="hw:Card"),
        Strip(out=1, name="FR", role="main", device_channel=1,
              sends=[Send(input=1)], device="hw:Card"),
        Strip(out=2, name="RL", role="main", device_channel=4, sends=[], device="hw:Card"),
        Strip(out=3, name="RR", role="main", device_channel=5, sends=[], device="hw:Card"),
        Strip(out=4, name="SUB", role="sub", device_channel=3,
              sends=[Send(input=0), Send(input=1)],
              device="hw:Card", lowpass=Crossover(freq=80.0))])
    moved, _ = cfg.remapped_for_device("hw:Card")
    by_logical = {int(s.logical): int(s.out) for s in moved}
    assert by_logical[4] != 4, (
        "precondition: this fixture must actually remap the sub, or it tests nothing")

    # Driven through the REAL `LocalRuntime.start` with a recording engine, not asserted on the
    # arithmetic: the first version of this test checked that remapping a dict remaps it, which is
    # true of the broken code as well, since the defect was that nobody called the remap.
    from corrector.runtime import LocalRuntime, Playback

    seen = {}

    class RecordingCam:
        headroom = 0.0

        def start(self, *a, **kw):
            seen.update(kw)

        def running(self):
            return ""

        def error(self):
            return ""

        def stop(self):
            pass

        def levels(self):
            return None

        def log_path(self):
            return ""

    rt = LocalRuntime(cam=RecordingCam())
    rt.start(Playback(mode="corrected", fs=48000, n_channels=5, output="hw:Card",
                      capture="hw:Loopback,1,1", hw=cfg.as_dict(),
                      cap={4: [{"b": [1.0, -2.0, 1.0], "a": [1.0, -1.9, 0.9]}]}))
    got = seen.get("cap_sections") or {}
    assert list(got) == [by_logical[4]], (
        f"the shaping for logical channel 4 reached the engine on channel(s) {list(got)}; it "
        f"belongs on hardware channel {by_logical[4]}, which is where the sub is wired")

    # ...and the channel it lands on is one that actually plays.
    plays = {int(s.out) for s in moved if s.sends}
    assert set(got) <= plays, (
        f"the modal shaping landed on hardware channel(s) {sorted(set(got) - plays)}, which have "
        f"no sends -- designed for the sub and applied to silence")


def test_the_desktop_reflects_the_appliances_makeup_rather_than_imposing_its_own():
    """The other half of ownership: the appliance stores it, so the desktop must READ it.

    Persisting the value on the appliance is only half the fix. The desktop restores `U.makeup`
    from its own `settings.json` at launch and sends it with every `/api/start`, so a Mac that has
    driven a different system would push a stale slider into a room it just connected to -- which
    is the complaint this whole ownership model exists to answer, and the exact shape of "I just
    opened the view and it changed the volume".

    So `Transport` carries `makeup_db` and the desktop reflects it beside the master level it
    already reflects. Asserted on the transport contract, which is the thing both runtimes have to
    honour -- `tests/test_runtime.py` runs one conformance suite against both, and a field only one
    of them fills is how they drift.
    """
    from corrector.runtime import Transport

    assert hasattr(Transport(), "makeup_db"), (
        "the engine no longer reports the makeup gain, so a desktop has nothing to reflect and "
        "falls back to imposing its own")

    import ast

    from tests.split_modules import SRC

    for module, where in (("runtime_local.py", "the local engine"),
                          ("runtime_remote.py", "an appliance over HTTP")):
        tree = ast.parse(open(os.path.join(SRC, module), encoding="utf-8").read())
        # Every FULL Transport -- the ones that report headroom rather than just an error string.
        # `runtime_remote.transport` delegates to a helper, so scanning the method by name found
        # three lines and proved nothing; the CONSTRUCTION is the thing that has to carry the field.
        full = [n for n in ast.walk(tree)
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "Transport"
                and any(kw.arg == "headroom_db" for kw in n.keywords)]
        assert full, f"{module} no longer builds a full Transport; the scan has lost it"
        for call in full:
            assert any(kw.arg == "makeup_db" for kw in call.keywords), (
                f"{module}:{call.lineno} builds a Transport without makeup_db, so {where} reports "
                f"nothing and the desktop keeps imposing. One conformance suite runs against both; "
                f"a field only one fills is how they diverge.")


def _fake_engine(level, target=2048, rate=47746):
    """An engine that answers the three websocket commands the servo watchdog actually issues."""
    import json

    class WS:
        def _cmd(self, cmd):
            if cmd == "GetConfigJson":
                return json.dumps({"devices": {"target_level": target}})
            if cmd == "GetBufferLevel":
                return level
            if cmd == "GetCaptureRate":
                return rate
            raise KeyError(cmd)

    class Eng:
        ws = WS()

        def running(self):
            return "corrected"

    return Eng()


def _drive_watchdog(monkeypatch, level, cycles, measuring=False):
    """Run the REAL watchdog `cycles` times against an engine stuck at `level`. Returns events."""
    from corrector import remote, remote_play

    events = []
    eng = _fake_engine(level)
    play = type("P", (), {"primary": eng,
                          "stop": lambda self: events.append("stop")})()
    monkeypatch.setattr(remote, "PLAY", play)
    monkeypatch.setattr(remote, "_measuring", lambda: measuring)
    # Both bindings. `_servo_watchdog` lives in `remote` and reads `remote`'s copy, but
    # `remote_play` calls the same name at home -- so patching only the facade would be a partial
    # stub, and `test_config_paths.py::test_no_test_patches_a_name_a_facade_only_re_exports`
    # refuses it. That guard was written for exactly this and caught this test.
    monkeypatch.setattr(remote, "_resume_playback",
                        lambda: events.append("start") or "")
    monkeypatch.setattr(remote_play, "_resume_playback",
                        lambda: events.append("start") or "")
    monkeypatch.setattr(remote.time, "sleep", lambda s: events.append(f"wait {s}"))
    remote._servo_bad[0] = 0
    for _ in range(cycles):
        remote._servo_watchdog()
    return events


def test_the_watchdog_fires_on_B7s_own_numbers(monkeypatch):
    """Driven, not read -- because the version that shipped could never fire, and read fine.

    B7: a rebooted appliance played the right profile through the right routing with the right
    filters, `prove-chain` all PASS, while its rate servo had locked onto a fan-out nothing was
    writing to and it shed about 5% of the stream for minutes. The watchdog answers the SYMPTOM
    deliberately, because the cause is still unknown.

    **It shipped unable to fire.** It called `_servo_state(eng, None)`, and with no config that
    returns the target as the string "unavailable: pass the running config to read it" -- so the
    numeric gate reset the strike counter and returned, every five seconds, forever. Proven by
    executing it with B7's own numbers (level 7164, target string, rate 47746): the gate answered
    False. It was ticked off, described in CLAUDE.md, AGENTS.md and the unit, and guarded by a test
    asserting the SOURCE contained the words "target" and "level" -- which it did, in dead code.

    That is precisely the failure this repository had diagnosed twice the same day in other
    guards: asserting a function exists proves nothing about whether anything calls it. So this
    builds an engine answering the real commands, runs the real loop body, and asserts the engine
    was stopped and then resumed -- in that ORDER, because restarting before the fan-out is
    released is the deadlock the sequence exists to avoid.
    """
    events = _drive_watchdog(monkeypatch, level=7164, cycles=4)
    assert "stop" in events, f"the watchdog never acted on a stuck servo: {events}"
    assert events.index("stop") < events.index("start"), (
        f"the engine was restarted before it was released: {events}")
    waits = [e for e in events if str(e).startswith("wait")]
    assert waits and float(str(waits[0]).split()[1]) >= 1.0, (
        f"no pause between releasing the fan-out and reopening it: {events}")


def test_a_healthy_servo_is_left_alone(monkeypatch):
    """The other half. Without it the test above passes on a watchdog that restarts unconditionally,
    which would be far worse than the fault -- a gap in the audio every twenty seconds forever."""
    assert _drive_watchdog(monkeypatch, level=2096, cycles=20) == [], \
        "a servo sitting near its target was restarted"


def test_one_bad_reading_is_not_enough(monkeypatch):
    """A servo hunts by design. Four consecutive strikes, so a single deep sample does nothing."""
    assert _drive_watchdog(monkeypatch, level=7164, cycles=3) == [], \
        "the watchdog acted before its strike count was reached"


def test_a_measurement_is_not_a_stuck_servo(monkeypatch):
    """A sweep stops the engine on purpose; restarting underneath it would corrupt the measurement.

    The shipped version had no such gate -- it could not fire at all, so nobody noticed it would
    have fought every measurement if it had.
    """
    assert _drive_watchdog(monkeypatch, level=7164, cycles=8, measuring=True) == [], \
        "the watchdog interfered with a measurement in progress"


def test_the_service_starts_after_the_tee_that_feeds_it():
    """The base unit is ordered even if the optional installer never ran.

    NOT the fix for B7 -- `airplay-setup.sh` has written the same ordering as a drop-in since
    2026-07-29, so a provisioned appliance already had it and still hit the fault. This is here so
    a base install that never runs that script is ordered too.

    Ordering only, not `Wants=`. This service is useful on a machine with no tee at all -- the
    desktop-driven split setup -- so a missing tee must not keep the control API down. It says "if
    it is going to start, start it first", which is the whole claim.
    """
    from tests.split_modules import ROOT

    unit = open(os.path.join(ROOT, "linux", "antinode-remote.service"), encoding="utf-8").read()
    after = [l for l in unit.splitlines() if l.startswith("After=")]
    assert any("antinode-tee.service" in l for l in after), (
        "antinode-remote is not ordered after antinode-tee, so at boot they race and the engine "
        "can lock its rate servo onto a cable nothing is writing to yet")
    assert not any(l.startswith("Wants=") and "antinode-tee" in l for l in unit.splitlines()), (
        "a missing tee must not keep the control API down; this is an ordering claim only")
