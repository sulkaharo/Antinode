"""One place to report an exception a loop is about to ignore, without becoming the fault itself.

Why this exists, precisely. `remote.run`'s servo watchdog was a closure inside a 160-line loop whose
`except Exception: pass` swallowed everything. The watchdog shipped **unable to fire** -- it called
a helper with an argument that raised on every tick -- and for weeks that was indistinguishable
from a healthy servo, because a disabled background function and a quiet one produce identical
logs. The audit that found it counted 242 `except Exception` in this package, around 80% of them
bare `pass` or `return` in the service modules (docs/agent-todo.md G8).

The reason those handlers are bare is sound and is not being argued with here: a background loop
must not die because one tick failed, and a service must not stop serving because one request was
malformed. What is wrong is that the loop then says NOTHING, so a permanent fault and a transient
one look the same forever.

**And an instrument must not become the fault.** This runs on paths that can be reached while audio
is flowing, and `antinode-tee` was once 86% of every log line on this appliance. A handler inside a
5-second loop that fails every tick would be 12 lines a minute, indefinitely, on a machine whose
journal is in RAM and whose root filesystem is an SD card. So:

* the FIRST occurrence of a given (place, exception) is reported immediately -- that is the one that
  tells you a thing has broken;
* repeats are counted and reported at most once a minute, with the count, so a persistent fault
  reads as "still failing, 47 times" rather than 47 lines;
* nothing here touches the filesystem, and nothing raises. A reporting helper that can throw would
  turn a swallowed exception into a crashed loop, which is worse than the problem.
"""
from __future__ import annotations

import threading
import time

#: How long before the same fault in the same place may speak again, seconds.
QUIET_S = 60.0

_lock = threading.Lock()
#: (where, repr) -> [count since last report, monotonic time of last report]
_seen: dict = {}


def swallowed(where: str, exc: BaseException) -> None:
    """Report `exc`, which the caller is about to ignore. Never raises, never blocks on I/O.

    `where` should name the LOOP, not the module -- "watchdog", "arbiter poll", "knob reader" --
    because that is the thing that has stopped working, and it is what the reader needs in order
    to know what is now not happening.
    """
    try:
        key = (where, f"{type(exc).__name__}: {exc}")
        now = time.monotonic()
        say = None
        with _lock:
            rec = _seen.get(key)
            if rec is None:
                _seen[key] = [0, now]
                say = f"antinode: {where} swallowed {key[1]}"
            else:
                rec[0] += 1
                if now - rec[1] >= QUIET_S:
                    say = (f"antinode: {where} still failing -- {key[1]} "
                           f"({rec[0]} more in the last {int(now - rec[1])}s)")
                    rec[0], rec[1] = 0, now
        if say:
            print(say, flush=True)
    except Exception:
        pass          # a reporter that can throw turns a swallowed exception into a dead loop
