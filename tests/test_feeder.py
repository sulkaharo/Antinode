"""Getting the program onto the bus, and getting out of the way for a measurement.

The bug this file exists for, reported 2026-08-01: "I still get the 'excitation is injected to
Loopback' error when trying to measure, so looks like the routing is not used."

The routing WAS used -- the sweep plays out of the routing's output devices -- but the excitation
had nowhere to enter. The tee's source followed the routing's CAPTURE device, so with a hardware
input as the program the tee was reading that, and the excitation written to the bus reached
nothing. Measuring then required changing where the music comes from, which is backwards: a sweep
is about the speakers.

The dependency is inverted now. The tee always reads the bus; a feeder copies a hardware source
onto it; a measurement pauses the feeder. Nothing restarts.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector import devices, feeder, tee


def test_only_a_hardware_source_needs_a_feeder(monkeypatch):
    """AirPlay writes the bus itself -- shairport's output device IS plughw:Loopback,0,0 -- so a
    feeder would be the cable copying itself into itself."""
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    monkeypatch.setattr(devices, "card_id", lambda card: str(card))

    assert feeder.wanted("plughw:Loopback,1,0") == "", "a loopback source needs no feeder"
    assert feeder.wanted("Loopback: PCM (hw:Loopback,1,0)") == ""
    assert feeder.wanted("") == "", "nothing configured, nothing to copy"
    assert feeder.wanted("MacBook Pro Speakers") == "", "no ALSA address, nothing to copy"
    assert feeder.wanted("USB HIFI Audio: Audio (hw:Audio,0)") == "hw:Audio,0"


def test_the_tee_never_follows_the_routing_any_more():
    """The inversion itself, asserted structurally: whatever the routing captures, the tee's source
    is the bus. This is the property that decouples measurement from the program source, and it is
    easy to undo by accident."""
    import inspect
    src = inspect.getsource(tee.ensure)
    assert "BUS_READ" in src, "the tee's source must be the bus, not the routing's capture device"
    # borrow/restore are gone: switching the tee mid-measurement was tried three times and silenced
    # every output, because restarting it closes the fan-outs and the engines' capture dies too.
    assert not hasattr(tee, "borrow") and not hasattr(tee, "restore"), (
        "switching the tee for a measurement does not work; do not reintroduce the helpers")


def test_a_measurement_pauses_the_feeder_and_puts_it_back(monkeypatch):
    """One snd-aloop cable admits one writer, so the excitation cannot share the bus with the
    program. Pausing a child process is the whole cost -- the tee does not restart, the fan-outs keep
    their parameters, and the engines are not touched."""
    started, stopped = [], []
    monkeypatch.setattr(feeder, "binary", lambda: "/bin/true")

    class FakeProc:
        def __init__(self, cmd, **kw):
            started.append(cmd)
            self._alive = True

        def poll(self):
            return None if self._alive else 0

        def terminate(self):
            self._alive = False
            stopped.append(True)

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self._alive = False

    monkeypatch.setattr(feeder.subprocess, "Popen", FakeProc)
    try:
        assert "hw:Audio,0" in feeder.ensure("hw:Audio,0")
        assert feeder.source() == "hw:Audio,0"
        assert started and started[-1][1:] == ["hw:Audio,0", feeder.BUS_WRITE_PLUG], started[-1]

        assert "paused" in feeder.pause()
        assert feeder.source() == "", "the bus must be free for the excitation"
        assert stopped, "the feeder was not actually stopped"

        assert "hw:Audio,0" in feeder.resume()
        assert feeder.source() == "hw:Audio,0", "the program must come back afterwards"

        # Pausing when there is no feeder still HOLDS THE BUS. It used to return early and hold
        # nothing, so a measurement that began in the gap between the arbiter stopping one feeder
        # and starting the next was unprotected -- and the arbiter runs twice a second, so it
        # started one part-way through and the next burst got "Device or resource busy".
        feeder.ensure("")
        assert feeder.source() == ""
        assert "held the bus" in feeder.pause(), "a measurement with no feeder held nothing"
        assert feeder.tick("hw:Audio,0") == "", (
            "the arbiter started a feeder underneath a measurement")
        assert feeder.resume() == ""            # nothing to put back, and that is not an error
        assert "hw:Audio,0" in feeder.tick("hw:Audio,0"), "the hold was never released"
    finally:
        feeder._stop()
        feeder._HELD_UNTIL_MEAS = 0.0


def test_a_hold_expires_so_a_crashed_client_cannot_silence_the_appliance(monkeypatch):
    """`measure_release` can simply never arrive.

    On 2026-09-06 the desktop crashed part-way through a measurement and the appliance was silent
    afterwards. A hold with no expiry turns any client that dies mid-measurement -- a crash, a
    closed laptop, a dropped wifi link -- into an appliance that plays nothing at all until someone
    restarts the service. Every burst refreshes the hold, so a real measurement never expires under
    itself; a dead one costs minutes.
    """
    import time
    from corrector import feeder
    try:
        feeder.pause()
        assert feeder._HELD_UNTIL_MEAS > time.monotonic(), "the bus was not held"
        # Wind the deadline into the past: the client is gone and release never came.
        feeder._HELD_UNTIL_MEAS = time.monotonic() - 1.0
        assert feeder.tick("") is not None, "an expired hold still blocked the arbiter"
        assert feeder._HELD_UNTIL_MEAS < time.monotonic()
    finally:
        feeder._HELD_UNTIL_MEAS = 0.0
        feeder._stop()


def test_the_feeder_is_not_restarted_when_nothing_changed(monkeypatch):
    """Starting it interrupts the program, so a config save that changes something else must not."""
    starts = []
    monkeypatch.setattr(feeder, "binary", lambda: "/bin/true")

    class FakeProc:
        def __init__(self, cmd, **kw):
            starts.append(cmd)

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(feeder.subprocess, "Popen", FakeProc)
    try:
        feeder.ensure("hw:Audio,0")
        assert len(starts) == 1
        assert feeder.ensure("hw:Audio,0") == "", "unchanged source, no restart"
        assert len(starts) == 1, starts
    finally:
        feeder._stop()


def test_measure_prepare_no_longer_refuses_a_hardware_program(monkeypatch):
    """The reported symptom, gone: prepare used to return an error naming both devices, because the
    excitation could not reach the engines. It pauses the feeder instead."""
    import inspect
    from corrector import remote
    src = inspect.getsource(remote.measure_prepare)
    assert "feeder.pause()" in src
    assert "the excitation is injected into" not in src, "the refusal should be gone"
    rel = inspect.getsource(remote.measure_release)
    assert "feeder.resume()" in rel, "and the program has to come back"


def test_toslink_is_enumerated_and_asks_about_the_writer_not_the_cable(monkeypatch):
    """The optical input appears among the sources, and is detected the way the others are.

    Two traps, both of which have already cost this project a session:

    * **snd-aloop mirrors a cable's two ends**, so asking whether the cable is open means the
      feeder's own reading answers yes -- the arbiter detects itself, the source never looks idle,
      and the bus is never handed back. The question is only ever "is a WRITER there", which is the
      PLAYBACK end.
    * **TOSLINK is on the second card.** A detector that rebuilt the device string from a card name
      and a cable number would ask `Loopback` about cable 1 -- a real cable, belonging to the mains
      engine's fan-out -- and answer confidently about the wrong thing.
    """
    from corrector import devices, feeder

    asked: list[tuple[str, str]] = []

    def fake_stream_open(device, direction):
        asked.append((device, direction))
        return False

    # `feeder` imports devices inside the function, so the module itself is the patch target.
    monkeypatch.setattr(devices, "stream_open", fake_stream_open)
    monkeypatch.setattr(feeder, "wanted", lambda _d: None)

    out = feeder.sources("hw:sndrpihifiberry,0", now=100.0)
    kinds = {s.kind: s for s in out}
    assert "toslink" in kinds, f"TOSLINK missing from {sorted(kinds)}"
    assert kinds["toslink"].device == feeder.TOSLINK_READ

    assert (feeder.TOSLINK_WRITE_PLUG.replace("plughw:", "hw:"), "p") in asked, (
        f"must ask the WRITER's end of the TOSLINK cable; asked {asked}"
    )
    # The second card, and cable 1 on it -- not cable 1 of the first card.
    assert feeder.TOSLINK_CARD == "Loopback2" and feeder.TOSLINK_CABLE == 1
    assert "Loopback2" in feeder.TOSLINK_READ
