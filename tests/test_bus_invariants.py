"""Two invariants from AGENTS.md section 3 that its guard column exposed as unguarded.

Both are the kind whose failure is silent and audible rather than loud: the appliance keeps running,
nothing raises, and a speaker plays the wrong thing or nothing at all. That is the whole reason
those rows are in that table, and the reason a row saying `(none)` was worth adding a column to
discover.

**Whoever changes the bus's parameters makes the engines let go.** snd-aloop keeps a subdevice's
parameters for as long as either end is open, so a fan-out an engine still holds stays pinned to the
OLD triple and the tee's reopen fails. Nothing resolves it: the tee retries once a second forever,
the engine has no reason to exit, and the DAC keeps running and plays an empty cable. The failure
therefore reads as a channel that has gone quiet, not as an error.

**Exactly one async resampler between two clocks, and CamillaDSP is it.** The tee copies; it never
resamples. A fixed-ratio converter in the tee fights the engine's servo, and the plug layer ALSA
inserts for a `plughw:` device is exactly such a converter -- silent, and upstream of everything.
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import pytest

from corrector import remote, remote_play, tee



def _code_only(text: str) -> str:
    """Source with every string literal AND every `#` comment removed.

    The first version stripped only triple-quoted strings, and went red on a correct codebase the
    day `remote.py` was split: `remote_base.py` and `remote_measure.py` each mention "AsyncSinc" in
    a `#` comment explaining the servo. A comment cannot configure a resampler.

    Sixth time on this branch that a scan has matched PROSE rather than code -- the rule is in
    CLAUDE.md as habit 4, and it keeps being paid for in a new place. `ast` knows exactly where
    every literal begins and ends; the comments are what is left.
    """
    import ast

    lines = text.splitlines()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for i in range(node.lineno - 1, min(node.end_lineno, len(lines))):
                lines[i] = ""
    return re.sub(r"#[^\n]*", "", "\n".join(lines))


# ---- "whoever changes the bus's parameters makes the engines let go" --------------------------

def test_nothing_playing_needs_no_rebind(monkeypatch):
    """With no engine holding a fan-out, the tee can re-pin freely and this must be a no-op.

    Stopping and restarting playback that was not running would be a gap in the audio invented for
    nothing -- and this runs on every bus parameter change.
    """
    monkeypatch.setattr(remote.PLAY, "running", lambda: "")
    stopped = []
    monkeypatch.setattr(remote.PLAY, "stop", lambda: stopped.append(True))
    assert remote.rebind_engines("test") == ""
    assert not stopped, "playback was stopped when nothing was playing"


def test_a_running_group_is_actually_released_and_put_back(monkeypatch):
    """The sequence is stop, wait past one retry, start -- and the order is the whole point.

    Restarting before the engines have let go leaves the fan-out pinned to the old triple, which is
    the deadlock this exists to prevent. So the test asserts the ORDER, not merely that both
    happened.
    """
    events = []
    monkeypatch.setattr(remote.PLAY, "running", lambda: "corrected")
    monkeypatch.setattr(remote.PLAY, "stop", lambda: events.append("stop"))
    import time as _time
    monkeypatch.setattr(_time, "sleep", lambda s: events.append(f"wait {s}"))
    monkeypatch.setattr(remote_play, "_resume_playback", lambda: events.append("start") or "")

    note = remote.rebind_engines("the bus changed")
    assert events[0] == "stop", f"playback was not released first: {events}"
    assert events[-1] == "start", f"playback was not put back: {events}"
    waits = [e for e in events if e.startswith("wait")]
    assert waits, "no wait between releasing and restarting; the tee retries about once a second"
    assert float(waits[0].split()[1]) >= 1.0, (
        f"the wait is {waits[0]} -- shorter than the tee's ~1 s retry, so the engines can be back "
        f"before the fan-out was picked up")
    assert "the bus changed" in note, note


def test_a_failed_restart_is_reported_rather_than_swallowed(monkeypatch):
    """A rebind that releases and cannot restart leaves the room silent. It must say so.

    Silence with a cheerful return value is the exact shape of this bug class: every component
    reports success and the music has stopped.
    """
    monkeypatch.setattr(remote.PLAY, "running", lambda: "corrected")
    monkeypatch.setattr(remote.PLAY, "stop", lambda: None)
    import time as _time
    monkeypatch.setattr(_time, "sleep", lambda s: None)
    monkeypatch.setattr(remote_play, "_resume_playback", lambda: "the DAC is busy")
    note = remote.rebind_engines()
    assert "did not come back" in note and "the DAC is busy" in note, note


# ---- "the tee copies; it never resamples" -----------------------------------------------------

@pytest.mark.parametrize("source", ["hw:Loopback,1,0", "hw:Loopback,1", "Loopback", "hw:3,0"])
def test_the_tee_never_resolves_its_source_to_a_converting_device(source, monkeypatch):
    """A `plughw:` capture inserts ALSA's conversion layer -- a second resampler, upstream of all.

    It would fight CamillaDSP's servo, which is the one async resampler the chain is allowed, and
    it does so silently: the audio still flows. `plug` also breaks snd-aloop's capture, which is why
    the C tee keeps soft-resample off for the capture side.
    """
    monkeypatch.setattr(tee._dev, "card_id", lambda c: "Loopback")
    got = tee.source_for(source)
    # An empty answer is legitimate: `source_for` returns "" for something it cannot resolve, and
    # `test_tee.py::test_an_unresolvable_source_changes_nothing` is the guard for that. The claim
    # here is narrower -- whatever it DOES resolve to must not convert.
    assert isinstance(got, str), f"source_for({source!r}) returned {got!r}"
    if got:
        assert not got.startswith("plug"), (
            f"{source!r} resolved to {got!r} -- a plug device resamples, and the tee only copies")


def test_the_service_unit_gives_the_tee_only_raw_devices():
    """The fan-outs the unit names must be `hw:` too. A `plughw:` fan-out converts on the way out."""
    with open(os.path.join(ROOT, "linux", "antinode-tee.service"), encoding="utf-8") as fh:
        unit = fh.read()
    exec_line = next(l for l in unit.splitlines() if l.startswith("ExecStart="))
    devices = re.findall(r"\b(plug)?hw:[\w,]+", exec_line)
    assert devices, f"no ALSA devices found in {exec_line!r}"
    assert not any(devices), (
        f"the tee's unit names a plug device, which resamples: {exec_line}")


def test_the_c_tee_keeps_soft_resample_off_for_the_capture():
    """ALSA's soft-resample is the same conversion by another name, and the C is where it is chosen.

    Asserted on the source because there is no way to observe it from Python, and because the file
    already carries the reasoning: "soft-resample stays OFF for the CAPTURE: the plug layer it
    inserts breaks snd-aloop's capture". Only the OUTPUT side may ask for it -- an output may have
    to rate-convert to a DAC that cannot take the bus's rate.
    """
    with open(os.path.join(ROOT, "linux", "antinode-tee.c"), encoding="utf-8") as fh:
        src = fh.read()
    calls = re.findall(r"set_params\(\s*\w+\s*,\s*(\d+)\s*\)", src)
    assert calls, "no set_params call sites found; the scan has lost them"
    assert calls.count("1") <= 1, (
        f"more than one call asks for soft-resample: {calls}. Only the playback side may, and only "
        f"because a DAC may not accept the bus's rate.")
    assert "soft-resample stays OFF for the CAPTURE" in src, (
        "the reasoning for keeping conversion off the capture side has gone from antinode-tee.c")


def test_only_the_engine_config_carries_an_async_resampler():
    """`AsyncSinc` may appear only where CamillaDSP's config is built -- never in the tee's path.

    One async resampler between two clocks, and the engine is it. A second one anywhere else does
    not add conversion, it adds a FIGHT: two servos chasing each other's output.
    """
    import glob

    offenders = []
    for path in glob.glob(os.path.join(ROOT, "src", "corrector", "*.py")):
        name = os.path.basename(path)
        # export.py and camilla.py BUILD engine configs; remote.py reports what one is running and
        # configdiff.py reads it. Everything else in the package is downstream of the bus and has no
        # business configuring a resampler at all.
        if name in ("export.py", "camilla.py", "remote.py", "configdiff.py"):
            continue
        with open(path, encoding="utf-8") as fh:
            body = _code_only(fh.read())
        if "AsyncSinc" in body:
            offenders.append(name)
    assert not offenders, (
        f"an async resampler is configured outside the engine's config builder: {offenders}")


# ---- the tee's latency budget ------------------------------------------------------------------

def test_the_tee_buffer_stays_short_because_this_appliance_plays_films():
    """The queue is short ON PURPOSE, and the obvious fix for a full fan-out would lengthen it.

    The user's constraint, 2026-08-30: *"we've intentionally made buffering relatively short so
    there's little audio lag with movies."* Latency here is lip-sync, which is a visible fault, so
    a fan-out that keeps filling may not be answered by giving it more room -- and a biased random
    walk fills a bigger ring just as surely, only slower.

    This guards the constant against a well-meaning increase and records why. See docs/backlog.md
    for what a buffer change cost in the other direction: halving CamillaDSP's was audibly wrong
    within minutes while every counter read clean.
    """
    with open(os.path.join(ROOT, "linux", "antinode-tee.c"), encoding="utf-8") as fh:
        src = fh.read()
    m = re.search(r"#define TEE_LATENCY_US\s+(\d+)", src)
    assert m, "TEE_LATENCY_US is gone"
    assert int(m.group(1)) <= 40000, (
        f"the tee's buffer grew to {int(m.group(1)) / 1000:g} ms on every hop it owns. That is the "
        f"A/V delay budget on a machine that plays films; if a fan-out needs more headroom, take "
        f"it from the FILL rather than from the ring.")
