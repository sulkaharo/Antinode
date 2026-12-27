#!/usr/bin/env python3
"""A/B a kernel thread's real-time priority against the audio, under a REAL programme.

Why this exists as a command rather than a one-liner
----------------------------------------------------
Two rules of this repo meet here. CLAUDE.md: "if you find yourself composing that ssh script a
second time, it belongs in the repo as a command". And the scar from 2026-08-30, which is the
reason for every design decision below: four CPU-affinity configurations were measured on an IDLE
appliance, pinning looked like a 62% improvement (464 -> 178 frames a minute), it shipped, and
under a real programme the ranking INVERTED -- 484 frames a minute pinned against zero shipped. The
change made the stereo audibly worse while somebody was listening to it.

So:

* **It interleaves.** A, B, A, B, A, B -- never all of A then all of B, because anything that
  drifts over ten minutes (a quiet scene, a thermal ramp) would otherwise land entirely in one arm.
* **It takes several windows per arm.** Trap 7 in CLAUDE.md, collected the same afternoon as the
  inversion above: one 60 s window per arm measured 484 frames against 0, and a five-minute window
  on the same configuration then measured 292 a minute. One window per arm is a coin toss when the
  variance is this high, however careful the rest of the method is.
* **It needs no restart.** `chrt` on a live pid is worth far more than a cleaner-looking test that
  needs a service bounced, because it can run under the conditions you actually have rather than
  the ones you can arrange.
* **It always restores.** The `finally` runs on Ctrl-C and on an exception, because an appliance
  left in an experimental arm by a crashed test is how a temporary setting becomes permanent.

What it measures, and why those
-------------------------------
The fault counters (dropouts, unlocks, recentres, xruns) are the thing that matters, but on a
healthy appliance they are all zero and cannot go lower -- a floor. So the sensitive readings are
the SERVO's own: `spdif-out` reports the ratio span and the ring's fill extremes every ten seconds,
and both move long before anything is audible. Read the faults first; if they are zero in both
arms, the span is what is left to compare, and a difference there is a claim about headroom rather
than about audio anybody heard.

`kt_wait_us` is the control: the mean time the thread spent ON THE RUNQUEUE per wakeup, from
/proc/<tid>/schedstat field 2. It says whether the arm did what it was supposed to do at all. If it
does not move between arms, the rest of the table is measuring nothing.
"""
import argparse
import re
import subprocess
import sys
import time


def sh(*a):
    return subprocess.run(list(a), capture_output=True, text=True).stdout


def tids(pattern):
    """The kernel threads matching a comm pattern, e.g. 'ktimers'."""
    out = sh("ps", "-eo", "pid,comm")
    return [int(l.split()[0]) for l in out.splitlines()[1:]
            if re.match(pattern, l.split()[1] if len(l.split()) > 1 else "")]


def schedstat(tid):
    try:
        f = open("/proc/%d/schedstat" % tid).read().split()
        return int(f[0]), int(f[1]), int(f[2])          # ran_ns, waited_ns, timeslices
    except OSError:
        return 0, 0, 0


def set_prio(threads, prio):
    for t in threads:
        subprocess.run(["chrt", "-f", "-p", str(prio), str(t)],
                       capture_output=True, text=True)


def window(threads, secs):
    out = sh("journalctl", "-n0", "--show-cursor", "-o", "cat")
    m = re.search(r"cursor: (\S+)", out)
    cur = m.group(1) if m else ""
    before = {t: schedstat(t) for t in threads}
    time.sleep(secs)
    after = {t: schedstat(t) for t in threads}
    # Cursor, never a relative --since: trap 1, a relative window re-counts events across
    # overlapping trials and three consecutive runs returned EXACTLY the same number because of it.
    log = sh("journalctl", "--after-cursor=" + cur, "--no-pager", "-o", "cat")

    r = {k: sum(int(x) for x in re.findall(r"(\d+) " + k, log))
         for k in ("dropout", "unlock", "recentre", "xrun")}
    spans = [float(x) for x in re.findall(r"span ([\d.]+)", log)]
    r["span_mean"] = sum(spans) / len(spans) if spans else 0.0
    r["span_max"] = max(spans) if spans else 0.0
    fills = re.findall(r"fill \d+ \((\d+)\.\.(\d+)\)", log)
    r["fill_min"] = min(int(x) for x, _ in fills) if fills else -1
    r["fill_max"] = max(int(y) for _, y in fills) if fills else -1
    waited = sum(after[t][1] - before[t][1] for t in threads)
    woke = sum(after[t][2] - before[t][2] for t in threads)
    r["kt_wait_us"] = (waited / 1000.0 / woke) if woke else 0.0
    r["reports"] = len(spans)
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--threads", default="ktimers",
                    help="comm prefix of the kernel threads to re-prioritise (default: ktimers)")
    ap.add_argument("--arms", default="1,30",
                    help="comma-separated FIFO priorities to compare (default: 1,30)")
    ap.add_argument("--rounds", type=int, default=3, help="windows per arm (default: 3)")
    ap.add_argument("--window", type=int, default=60, help="seconds per window (default: 60)")
    ap.add_argument("--settle", type=int, default=10,
                    help="seconds to discard after changing arm (default: 10)")
    a = ap.parse_args()

    threads = tids(a.threads)
    if not threads:
        sys.exit("no kernel threads match %r" % a.threads)
    arms = [int(x) for x in a.arms.split(",")]
    baseline = arms[0]
    print("threads: %s (%d)" % (a.threads, len(threads)))
    print("arms: %s   %d x %ds each, interleaved\n" % (arms, a.rounds, a.window))
    print("%-9s %10s %6s %5s %4s %5s %11s %10s %14s"
          % ("arm", "ktwait_us", "drop", "unlk", "rec", "xrun", "span_mean", "span_max", "fill"))

    rows = []
    try:
        for _ in range(a.rounds):
            for prio in arms:
                set_prio(threads, prio)
                time.sleep(a.settle)
                r = window(threads, a.window)
                rows.append((prio, r))
                print("%-9s %10.1f %6d %5d %4d %5d %11.1f %10.1f %7d..%d"
                      % ("FIFO %d" % prio, r["kt_wait_us"], r["dropout"], r["unlock"],
                         r["recentre"], r["xrun"], r["span_mean"], r["span_max"],
                         r["fill_min"], r["fill_max"]))
    finally:
        set_prio(threads, baseline)
        print("\nrestored %s to FIFO %d" % (a.threads, baseline))

    print()
    for prio in arms:
        g = [r for p, r in rows if p == prio]
        if not g:
            continue
        faults = sum(r["dropout"] + r["unlock"] + r["recentre"] + r["xrun"] for r in g)
        print("FIFO %-3d  ktwait %6.1f us   faults %d   span_mean %6.1f   span_max %6.1f   "
              "fill %d..%d"
              % (prio, sum(r["kt_wait_us"] for r in g) / len(g), faults,
                 sum(r["span_mean"] for r in g) / len(g), max(r["span_max"] for r in g),
                 min(r["fill_min"] for r in g), max(r["fill_max"] for r in g)))
    print("\nRead the faults first. If both arms are zero the span is a claim about HEADROOM, not\n"
          "about audio anybody heard -- and nothing here is confirmed until it has been listened to.")


if __name__ == "__main__":
    main()
