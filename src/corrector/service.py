"""Find or start the local audio service, so the UI is always a client.

The app used to talk to its engine two different ways: in-process when everything was on one
machine, over HTTP when the engine was on a Pi. That is two designs again, one tier up — and
the remote one, being the one nobody runs daily, is the one that rots. `tests/test_runtime.py`
exists to catch that drift; running the same path always makes the drift impossible instead.

So the UI is a client even at home. The service is `remote.py` in its own process, and it is
`LocalRuntime` plus HTTP — the in-process implementation does not disappear, it moves inside
the service, where the conformance suite still tests it directly.

What this buys beyond tidiness:

* **The engine outlives the UI.** The GUI owned the CamillaDSP child and stopped it at exit,
  so a crashed or force-quit window silenced the music. The service keeps playing.
* **Several controllers at once.** The desktop UI, the phone remote and the CLI address one
  engine instead of each spawning their own — which is the structural form of the two-Camilla
  bug the Runtime boundary fixed by hand.
* **A laptop behaves like the Pi.** Same process, same API, same failure modes, so the
  appliance case stops being a special one.

The honest costs, since they are real:

* One more thing that can fail, on a machine with no network problems. Hence the fallback:
  if the service will not start, the UI uses `LocalRuntime` directly and says so, because
  not playing music is a worse outcome than an inconsistent architecture.
* Tracebacks land in two places. The service's go to its own log.
* A listening socket. Which is why the default bind is loopback — see `remote.run`.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

DEFAULT_PORT = 8080

#: Where a spawned service's output goes. Its tracebacks are no longer on the UI's stderr,
#: so they need somewhere findable rather than /dev/null.
def log_path() -> str:
    from .store import home
    return os.path.join(home(), "service.log")


def probe(port: int = DEFAULT_PORT, timeout: float = 1.5) -> dict | None:
    """Is one of ours already listening here? Its `hello`, or None."""
    from .discover import describe
    return describe("127.0.0.1", port, timeout)


def _spawn_argv(port: int, lan: bool) -> list[str]:
    """How to start the service, from a source install or a frozen build.

    A frozen build's `sys.executable` is the app itself, not a Python — and its entry script
    forwards argv to the CLI, so the same subcommand works either way.
    """
    args = ["remote", "--port", str(port)] + (["--lan"] if lan else [])
    if getattr(sys, "frozen", False):
        return [sys.executable] + args
    return [sys.executable, "-m", "corrector.cli"] + args


def start(port: int = DEFAULT_PORT, lan: bool = False, wait: float = 12.0) -> tuple[str, str]:
    """Start a service and wait for it to answer. ("127.0.0.1:port", "") or ("", why not).

    Detached on purpose: it must survive this process exiting, which is the whole point.
    """
    try:
        os.makedirs(os.path.dirname(log_path()), exist_ok=True)
        fh = open(log_path(), "a", buffering=1, encoding="utf-8")
    except OSError:
        fh = subprocess.DEVNULL
    from . import plat
    kwargs = plat.popen_kwargs()
    if not plat.IS_WIN:
        # Its own session, so a Ctrl-C in the terminal that launched the UI does not also
        # kill the audio service.
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(_spawn_argv(port, lan), stdout=fh, stderr=fh,
                         stdin=subprocess.DEVNULL, **kwargs)
    except OSError as e:
        return "", f"could not start the audio service: {e}"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if probe(port, timeout=1.0):
            return f"127.0.0.1:{port}", ""
        time.sleep(0.25)
    return "", (f"the audio service did not answer on port {port} within {wait:.0f}s "
                f"(log: {log_path()})")


def ensure(port: int = DEFAULT_PORT, lan: bool = False, spawn: bool = True) -> tuple[str, str]:
    """The address of a running local service, starting one if needed.

    Returns ("127.0.0.1:port", note). An empty address means the caller should fall back to
    an in-process runtime; `note` says why, and is written to be shown to a person.
    """
    hi = probe(port)
    if hi:
        return f"127.0.0.1:{port}", ""
    if not spawn:
        return "", "no local audio service is running"
    return start(port, lan)


def stop(port: int = DEFAULT_PORT) -> str:
    """Ask a local service to shut down. "" or why not.

    Deliberately NOT called when the UI exits — the service outliving the window is the
    feature, not an oversight. This is for a user who explicitly wants the engine gone.
    """
    import json
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:{port}/agent/shutdown",
                                 data=json.dumps({}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=5.0).read()
    except urllib.error.URLError as e:
        return f"could not stop the audio service: {e}"
    except OSError as e:
        return str(e)
    return ""
