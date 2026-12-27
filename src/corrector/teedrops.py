"""What `antinode-tee` is losing, per fan-out and per CAUSE, over a stated window.

B8 has been measured by hand at least four times — two five-minute windows, a twelve-minute one,
and a five-day characterisation — and every one of them was a fresh inline `ssh ... journalctl |
awk` composed from scratch. `docs/agent-todo.md`'s own history says what that cost: the affinity
A/B was ranked backwards off a window too short for the variance, and an earlier trial re-counted
the same 332 frames three times because it asked for `--since "45 sec ago"` after a test that
itself took 25 s. Both are traps of the MEASUREMENT, not of the tee, and both are structural —
so they belong in an instrument rather than in a habit.

What this fixes by construction:

* **The window is stated, never relative.** A live measurement records a cursor, waits, and reads
  from the cursor; `--since` takes an absolute timestamp. `journalctl --since "N sec ago"` is not
  reachable from here, so overlapping trials cannot double-count (trap 1).
* **The window is reported with the rate**, so a number can never be quoted without the span it
  came from (trap 4). A rate over a window shorter than `SHORT_WINDOW_S` is printed with a
  warning, because one short window per arm is a coin toss on a quantity this variable (trap 7).
* **Frames per minute is over the WHOLE window**, not over the ticks that happened to report. The
  tee logs on a 10 s tick and only when a counter moved, so dividing by first-to-last line span
  silently drops every quiet minute and biases the rate upward.

The judgement lives here rather than in the script so it can be tested without a Pi, and so a
window captured during a fault can be re-judged afterwards — the same split, and the same reason,
as `provechain.py`.

**Two log formats.** The cause split (`0 absent 0 noslack 4 timeout 0 waiterr`) arrived with the
B8 instrumentation; older lines end at `consumer not ready)`. Both parse, and a summary says which
it saw, because "no cause recorded" and "cause recorded as zero" are different answers and only
the second one means anything.
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field

#: Below this, a rate is reported with an explicit warning rather than as a result. Drops here
#: ranged 2-13 per 45 s with no stimulus, and a 60 s window once measured 0 on a configuration
#: that a five-minute window then measured at 292/min.
SHORT_WINDOW_S = 300.0

#: How often the tee's housekeeping thread reports. Used only to explain a silent window.
REPORT_EVERY_S = 10

_DROP = re.compile(
    r"^(?P<ts>\S+)\s.*antinode-tee:\s+(?P<out>\S+)\s+dropped\s+(?P<frames>\d+)\s+frames\s+"
    r"\((?P<ms>[\d.]+)\s+ms,\s+consumer not ready(?P<causes>[^)]*(?:\)[^)]*)*)\)\s*$")
_CAUSE = re.compile(r"(\d+)\s+(absent|noslack|timeout|waiterr)")
_XRUN = re.compile(
    r"^(?P<ts>\S+)\s.*antinode-tee:\s+(?P<n>\d+)\s+capture xrun\(s\) recovered")
_HIGHWATER = re.compile(r"capture backlog high-water\s+(\d+)\s+of\s+(\d+),\s+bail at\s+(\d+)")


@dataclass
class Drop:
    """One reported tick for one fan-out: frames lost since that fan-out's previous tick."""
    ts: _dt.datetime | None
    out: str
    frames: int
    ms: float
    #: {"absent": n, ...}. EMPTY when the line predates the cause split — which is not the same
    #: as all-zero, and is reported as "unsplit" rather than folded into any cause.
    causes: dict = field(default_factory=dict)


@dataclass
class Summary:
    window_s: float
    outputs: dict = field(default_factory=dict)   # name -> per-output dict
    xruns: int = 0
    unsplit_lines: int = 0
    split_lines: int = 0
    highwater: tuple | None = None                # (seen, capture_buffer, bail_at)

    @property
    def short(self) -> bool:
        return self.window_s < SHORT_WINDOW_S


def _ts(text: str):
    """Parse journalctl's `-o short-iso` stamp. None rather than raising: a line whose stamp is
    unreadable still carries a frame count, and losing the count to a clock format would be the
    instrument becoming the fault."""
    try:
        return _dt.datetime.fromisoformat(text)
    except ValueError:
        return None


def parse(text: str) -> tuple:
    """(drops, xruns, highwater) from raw `journalctl -o short-iso` output."""
    drops, xruns, hw = [], 0, None
    for line in text.splitlines():
        m = _DROP.match(line.strip())
        if m:
            causes = {k: int(n) for n, k in _CAUSE.findall(m.group("causes") or "")}
            drops.append(Drop(_ts(m.group("ts")), m.group("out"),
                              int(m.group("frames")), float(m.group("ms")), causes))
            h = _HIGHWATER.search(line)
            if h:
                seen, buf, bail = (int(g) for g in h.groups())
                if hw is None or seen > hw[0]:
                    hw = (seen, buf, bail)
            continue
        x = _XRUN.match(line.strip())
        if x:
            xruns += int(x.group("n"))
    return drops, xruns, hw


def _pct(vals: list, q: float) -> float:
    """Nearest-rank percentile. No numpy: this runs on the Pi as readily as on the desktop."""
    if not vals:
        return 0.0
    s = sorted(vals)
    i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[i]


def summarize(text: str, window_s: float) -> Summary:
    """Aggregate a captured window. `window_s` is the SPAN THE CALLER MEASURED, not the span
    between the first and last line — see the module docstring."""
    drops, xruns, hw = parse(text)
    out = Summary(window_s=float(window_s), xruns=xruns, highwater=hw)
    for d in drops:
        row = out.outputs.setdefault(d.out, {"frames": 0, "ticks": 0, "ms": [],
                                             "causes": {}, "unsplit": 0})
        row["frames"] += d.frames
        row["ticks"] += 1
        row["ms"].append(d.ms)
        if d.causes:
            out.split_lines += 1
            for k, n in d.causes.items():
                row["causes"][k] = row["causes"].get(k, 0) + n
        else:
            out.unsplit_lines += 1
            row["unsplit"] += 1
    mins = max(out.window_s, 1e-9) / 60.0
    for row in out.outputs.values():
        row["per_min"] = row["frames"] / mins
        row["p50"] = _pct(row["ms"], 0.50)
        row["p90"] = _pct(row["ms"], 0.90)
        row["p99"] = _pct(row["ms"], 0.99)
        row["max"] = max(row["ms"]) if row["ms"] else 0.0
    return out


def dominant_cause(row: dict) -> str:
    """The cause carrying most of this fan-out's events, or "" when the lines are unsplit.

    Named rather than inferred at the call site because the whole point of the split is that
    "consumer not ready" is three faults with three different fixes.
    """
    if not row.get("causes"):
        return ""
    k, n = max(row["causes"].items(), key=lambda kv: kv[1])
    total = sum(row["causes"].values()) or 1
    return f"{k} ({100.0 * n / total:.0f}%)"


def render(s: Summary, title: str = "") -> str:
    lines = []
    if title:
        lines.append(title)
    lines.append(f"window {s.window_s:.0f} s ({s.window_s / 60.0:.1f} min)"
                 + ("   *** SHORTER THAN "
                    f"{SHORT_WINDOW_S:.0f} s: this is one sample of a high-variance quantity, "
                    "not a result ***" if s.short else ""))
    if not s.outputs:
        lines.append(f"  no drops reported (the tee reports on a {REPORT_EVERY_S}s tick, and only "
                     "when a counter moved)")
    for name in sorted(s.outputs):
        r = s.outputs[name]
        cause = dominant_cause(r)
        lines.append(
            f"  {name:<18} {r['per_min']:8.1f} frames/min  {r['frames']:>8} total  "
            f"{r['ticks']:>5} ticks  p50 {r['p50']:.1f} p90 {r['p90']:.1f} "
            f"p99 {r['p99']:.1f} max {r['max']:.1f} ms")
        if cause:
            detail = "  ".join(f"{k} {n}" for k, n in sorted(r["causes"].items()))
            lines.append(f"  {'':<18} cause: {cause}   [{detail}]")
        if r["unsplit"]:
            lines.append(f"  {'':<18} {r['unsplit']} line(s) predate the cause split "
                         "(no cause recorded, which is not the same as zero)")
    lines.append(f"  capture xruns: {s.xruns}"
                 + ("" if s.xruns else "   (nothing lost on the READ side)"))
    if s.highwater:
        seen, buf, bail = s.highwater
        lines.append(f"  capture backlog high-water {seen} of {buf}, bail at {bail}"
                     + ("   *** at or past the bail threshold ***" if seen >= bail else ""))
    return "\n".join(lines)


def journal_cmd(since: str) -> list:
    """The read-only command run on the appliance. One place, so every trial reads the same way."""
    return ["journalctl", "-u", "antinode-tee", "--since", since, "--no-pager", "-o", "short-iso"]


def main(argv=None) -> int:
    import argparse
    import subprocess
    import sys
    import time

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("host", nargs="?", default="antinode.local")
    ap.add_argument("--for", dest="secs", type=float, default=None,
                    help="record a cursor, wait this many seconds, then read that window")
    ap.add_argument("--since", default=None,
                    help="absolute start of the window, e.g. '2026-09-05 09:28:35'")
    ap.add_argument("--file", default=None,
                    help="judge a captured window instead of reading one (needs --window-s)")
    ap.add_argument("--window-s", type=float, default=None,
                    help="the span --file covers, in seconds")
    a = ap.parse_args(argv)

    if a.file:
        if not a.window_s:
            print("--file needs --window-s: a rate without its window is not a result",
                  file=sys.stderr)
            return 2
        with open(a.file, encoding="utf-8", errors="replace") as fh:
            print(render(summarize(fh.read(), a.window_s), f"{a.file}:"))
        return 0

    def _remote(cmd):
        return subprocess.run(["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", a.host]
                              + [" ".join(cmd)], capture_output=True, text=True, timeout=120)

    if a.secs:
        # The cursor comes from the APPLIANCE's clock, not this machine's: a few seconds of skew
        # between a laptop and a Pi is enough to include or exclude whole ticks.
        r = _remote(["date", "+%Y-%m-%d", "%H:%M:%S"])
        since = r.stdout.strip()
        if not since:
            print(f"could not read the appliance clock: {r.stderr.strip()}", file=sys.stderr)
            return 1
        time.sleep(a.secs)
        window = a.secs
    elif a.since:
        since, window = a.since, None
    else:
        print("give --for SECONDS or --since TIMESTAMP", file=sys.stderr)
        return 2

    r = _remote(journal_cmd(f"'{since}'"))
    if r.returncode != 0:
        print(f"journal read failed: {r.stderr.strip()}", file=sys.stderr)
        return 1
    if window is None:
        now = _remote(["date", "+%s"]).stdout.strip()
        start = _remote(["date", "-d", f"'{since}'", "+%s"]).stdout.strip()
        window = float(now) - float(start) if now and start else 0.0
    print(render(summarize(r.stdout, window), f"{a.host}  since {since}:"))
    return 0
