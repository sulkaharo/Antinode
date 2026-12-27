"""The playback watchdog backs off an engine that cannot start, and says so on `/agent/*`.

Found on the owner's Mac on 2026-09-27: a `corrector.cli remote` orphaned since 2026-09-19 had
written 194,779 copies of

    watchdog: engine was down -> Playback error: Failed to find matching physical playback format.

into a 29 MB `service.log`, and each one was a CamillaDSP spawn that opened a CoreAudio input, so
macOS showed the microphone in use for a week. The watchdog retried every 5 s with no memory of the
last attempt. On the Pi the same loop is an SD-card wear problem (CLAUDE.md).

Driven, not read: these run the real `_watchdog_tick` against a fake clock, because a watchdog
closure inside `run()` is how a dead guard shipped ticked once already (`_servo_watchdog`).
See docs/changes/2026-09-27-watchdog-backoff.md.
"""
from __future__ import annotations

import os

import pytest

from corrector import remote, remote_base, remote_play, service_state
from corrector.service_state import STATE

WEEK_S = 7 * 86400
TICK_S = 5.0              # the watchdog's own sleep
ERR = "Playback error: Failed to find matching physical playback format."


class _Engine:
    def __init__(self):
        self.up = False

    def running(self):
        return "corrected" if self.up else ""


@pytest.fixture
def rig(monkeypatch, tmp_path, capsys):
    """A watchdog with nothing real behind it: a fake engine and a scripted resume."""
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    (tmp_path / "last_playback.json").write_text("{}")
    eng = _Engine()
    monkeypatch.setattr(remote, "PLAY", type("P", (), {"primary": eng})())
    monkeypatch.setattr(remote, "_measuring", lambda: False)
    monkeypatch.setattr(remote_base, "_measuring", lambda: False)
    monkeypatch.setattr(remote, "_group_reconcile", lambda *a, **k: None)
    monkeypatch.setattr(remote_play, "_group_reconcile", lambda *a, **k: None)
    monkeypatch.setattr(remote, "_servo_watchdog", lambda: None)
    monkeypatch.setattr(STATE, "want_playback", True)
    monkeypatch.setattr(STATE, "resume", service_state.ResumeBackoff())

    class Rig:
        engine = eng
        calls: list[float] = []
        script = [ERR]            # what successive resumes return; the last repeats

        def resume(self):
            self.calls.append(self.now)
            why = self.script[0] if len(self.script) == 1 else self.script.pop(0)
            if not why:
                eng.up = True
            return why

        def run(self, seconds, start=0.0):
            t = start
            while t < start + seconds:
                self.now = t
                remote._watchdog_tick(t)
                t += TICK_S
            return t

        def lines(self, about="watchdog"):
            return [ln for ln in capsys.readouterr().out.splitlines() if about in ln]

    r = Rig()
    r.calls = []
    monkeypatch.setattr(remote, "_resume_playback", r.resume)
    monkeypatch.setattr(remote_play, "_resume_playback", r.resume)
    return r


def test_a_week_of_the_same_failure_costs_bounded_attempts_and_lines(rig):
    """The Mac's week, replayed: 120,960 ticks, a resume that fails the same way every time."""
    rig.run(WEEK_S)
    lines = rig.lines()
    # 5, 10, 20 ... 600 s, then every 600 s: about 1015 attempts a week. Before: one per tick.
    assert len(rig.calls) <= 1100, f"{len(rig.calls)} resume attempts in a week"
    # The first failure, then one summary an hour: about 170. Before: 120,960.
    assert len(lines) <= 200, f"{len(lines)} log lines in a week"
    assert ERR in lines[0], "the first failure must be logged in full, straight away"
    gaps = [b - a for a, b in zip(rig.calls, rig.calls[1:])]
    assert gaps[0] == 5.0 and gaps[1] == 10.0, f"backoff did not start at 5 s, doubling: {gaps[:4]}"
    assert max(gaps) <= service_state.RESUME_CAP_S, "the delay must be capped"
    v = STATE.resume.view(rig.now)
    assert v["backing_off"] and v["last_error"] == ERR
    assert v["failures"] == len(rig.calls) == v["attempts"]
    assert v["consecutive"] == len(rig.calls)
    assert 0 < v["next_try_s"] <= service_state.RESUME_CAP_S
    # A summary names its count, so the log still says how many attempts it stands for.
    assert any("attempt" in ln and ERR in ln for ln in lines[1:]), lines[1:3]


def test_a_transient_failure_is_retried_in_5_s_and_recovery_is_said_once(rig):
    """The Pi's boot race: the tee not yet writing. One failure, then it starts."""
    rig.script = [ERR, ""]
    rig.run(60)
    assert rig.calls == [0.0, 5.0], f"transient retry cadence changed: {rig.calls}"
    lines = rig.lines()
    assert len(lines) == 2 and ERR in lines[0] and "resumed" in lines[1], lines
    v = STATE.resume.view(rig.now)
    assert not v["backing_off"] and v["consecutive"] == 0 and v["failures"] == 1


def test_a_new_episode_starts_the_backoff_again(rig):
    """After the engine has been found running, the next failure retries at 5 s, not 600."""
    rig.script = [ERR] * 8 + [""]
    t = rig.run(3600)
    rig.engine.up = False                 # it dies again later
    rig.script = [ERR]
    rig.calls.clear()
    rig.run(30, start=t)
    assert rig.calls[1] - rig.calls[0] == 5.0, rig.calls


def test_changing_error_text_does_not_escape_the_bound(rig):
    """An error carrying a pid or a device index changes every time. It must not reset the delay."""
    n = [0]

    def varying():
        rig.calls.append(rig.now)
        n[0] += 1
        return f"camilladsp (pid {1000 + n[0]}) exited"

    rig.resume = varying
    remote._resume_playback = varying     # restored by monkeypatch's undo of the fixture's setattr
    remote_play._resume_playback = varying
    rig.run(WEEK_S)
    assert len(rig.calls) <= 1100, f"{len(rig.calls)} attempts: a changing error reset the backoff"
    assert len(rig.lines()) <= len(rig.calls) + 1


def test_a_deliberate_stop_ends_the_episode(rig):
    rig.run(120)
    assert STATE.resume.view(rig.now)["consecutive"] > 0
    STATE.want_playback = False
    remote._watchdog_tick(rig.now + 5)
    assert STATE.resume.view(rig.now + 5)["consecutive"] == 0


def _hw(capture_device):
    from corrector import hardware
    return hardware.HardwareConfig(inputs=2, outputs=2, enabled=True,
                                   capture_device=capture_device,
                                   playback_device="MacBook Pro Speakers")


@pytest.mark.parametrize("chosen,routing_capture,resumes", [
    (False, "", False),                 # the Mac: spawned by the desktop, capture a guess
    (True, "", True),                   # the Pi: its unit passes --capture
    (False, "BlackHole 2ch", True),     # the owner chose one in Routing
])
def test_the_boot_resume_does_not_open_an_input_nobody_chose(monkeypatch, rig, chosen,
                                                             routing_capture, resumes):
    from corrector import hardware
    monkeypatch.setattr(hardware, "load", lambda: _hw(routing_capture))
    monkeypatch.setattr(STATE, "capture_chosen", chosen)
    monkeypatch.setattr(remote.time, "sleep", lambda s: None)
    rig.now = 0.0
    rig.script = [""]
    remote._boot_resume()
    assert bool(rig.calls) == resumes
    assert STATE.want_playback == resumes, "a skipped boot resume must leave the watchdog idle"
    if not resumes:
        # ...and the watchdog, ticking afterwards, does not open it either.
        rig.run(60)
        assert rig.calls == []
        said = rig.lines("playback:")
        assert len(said) == 1 and "not resumed" in said[0] and "capture" in said[0], said


def test_the_snapshot_and_engine_view_carry_the_watchdog(rig):
    rig.run(60)
    d = remote.snapshot()
    w = d["playing"]["watchdog"]
    assert w["backing_off"] and w["last_error"] == ERR and w["attempts"] >= 3
    assert "next_try_s" in w


def test_the_watchdog_loop_is_the_tick(monkeypatch):
    """`run()`'s loop must call `_watchdog_tick`, or every test above drives dead code."""
    import inspect
    src = inspect.getsource(remote.run)
    assert "_watchdog_tick(" in src
    assert os.path.basename(inspect.getsourcefile(remote._watchdog_tick)) == "remote.py"
