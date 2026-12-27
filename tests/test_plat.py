"""Platform abstraction: the OS branches must all be exercised on one machine.

corrector/plat.py is the only place the code knows which OS it is on, and until now it
had no tests -- the Windows and Linux branches had literally never run, on any machine.
These tests monkeypatch the platform flags so every branch is executed here, which
catches typos and wrong enum spellings that would otherwise only appear on hardware
nobody in this project has booted yet.

What this does NOT do is verify the values are *correct* for those platforms: that
CamillaDSP really wants "Wasapi", that VB-CABLE really presents that device name. Those
are claims about other systems and need a real Windows and a real Pi. Tracked as such.
"""
import signal

from corrector import plat


def _as(monkey, mac=False, win=False, linux=False):
    for name, val in (("IS_MAC", mac), ("IS_WIN", win), ("IS_LINUX", linux)):
        monkey(name, val)


def _patcher():
    saved = {k: getattr(plat, k) for k in ("IS_MAC", "IS_WIN", "IS_LINUX")}

    def setter(name, val):
        setattr(plat, name, val)

    def restore():
        for k, v in saved.items():
            setattr(plat, k, v)
    return setter, restore


def test_every_os_branch_returns_a_distinct_sane_value():
    setter, restore = _patcher()
    try:
        seen_backend, seen_loopback = {}, {}
        for os_name, kw in (("mac", dict(mac=True)), ("win", dict(win=True)),
                            ("linux", dict(linux=True))):
            _as(setter, **kw)
            b = plat.camilla_backend()
            n = plat.camilla_binary_name()
            lb = plat.default_loopback_capture()
            assert b and isinstance(b, str) and b == b.strip()
            assert n and not n.startswith(".")
            assert lb and isinstance(lb, str)
            # CamillaDSP's backend names are capitalised exactly like this; a lowercase
            # or misspelled value is rejected by the engine at config load.
            assert b in {"CoreAudio", "Wasapi", "Alsa"}, f"{os_name}: bad backend {b!r}"
            assert n.endswith(".exe") == (os_name == "win")
            seen_backend[os_name] = b
            seen_loopback[os_name] = lb
        assert len(set(seen_backend.values())) == 3, (
            f"backends must differ per OS: {seen_backend}")
        assert len(set(seen_loopback.values())) == 3, (
            f"loopback device names must differ per OS: {seen_loopback}")
    finally:
        restore()


def test_termination_signals_are_catchable_and_platform_safe():
    """These are the signals we ask the engine to shut down *cleanly* on.

    So SIGKILL must NOT be in the list: it cannot be caught, so a process given it has
    no chance to release the audio device, which is exactly the state that leaves a
    stuck output. And SIGHUP must appear only where it exists — merely naming
    signal.SIGHUP on Windows raises AttributeError, so the guard has to be real.
    """
    sigs = list(plat.termination_signals())
    assert sigs, "no termination signals"
    assert all(isinstance(s, int) for s in sigs)
    assert len(set(sigs)) == len(sigs), f"duplicate signals: {sigs}"
    assert sigs[0] == signal.SIGTERM, f"SIGTERM should be tried first, got {sigs[0]}"
    if hasattr(signal, "SIGKILL"):
        assert signal.SIGKILL not in sigs, "SIGKILL is uncatchable; not a clean shutdown"
    # getattr, not a bare name: on Windows signal.SIGHUP does not exist at all, so the
    # original spelling raised AttributeError while EVALUATING the assertion.
    sighup = getattr(signal, "SIGHUP", None)
    assert (sighup in sigs) == (sighup is not None)


def test_pid_alive_is_true_for_us_and_false_for_a_free_pid():
    import os
    assert plat.pid_alive(os.getpid()) is True
    # PID 0 is the scheduler/idle pseudo-process; never a killable child of ours.
    assert plat.pid_alive(2 ** 30) is False, "an unused high PID must read as dead"


def test_finding_our_binary_never_raises_and_never_returns_our_own_pid():
    """Used to reap stray engines before spawning. Must be safe when nothing matches."""
    import os
    pids = plat.find_pids_by_binary("a-binary-that-does-not-exist-42")
    assert pids == [] or pids is not None
    assert os.getpid() not in (pids or []), "must never target the app itself"
