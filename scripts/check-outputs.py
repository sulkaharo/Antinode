#!/usr/bin/env python3
"""Play a burst out of every output in turn and report WHICH outputs actually sounded.

    ./scripts/check-outputs.py [host] [--dbfs -24] [--seconds 2.5]

Run this before a calibration. A measurement excites one output at a time and deconvolves what the
microphone hears against what was sent, so if the isolation leaks -- two speakers radiating during
one segment -- every impulse response is taken from a room that had two sources in it, and nothing
downstream can tell. The failure is silent by construction: the sweep completes, the numbers look
like numbers, and the correction is wrong.

So this asks the engine what it EMITTED, per hardware output, while each burst played. Two facts
come out of one pass:

* **isolation** -- exactly one output should be hot per segment;
* **the map** -- which physical speaker each logical strip drives, which is the thing that changes
  whenever a cable is moved and is otherwise established by ear.

It is deliberately the engine's own `playback_peak_by_out` rather than a microphone: this is a
question about the appliance, and putting a room and a mic in the path would answer a different one.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

#: Below this an output is silence rather than signal. The engine reports -1000 for "nothing".
HOT_DBFS = -80.0


def _post(host, path, body, timeout=60.0):
    req = urllib.request.Request(f"http://{host}:8080{path}",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _get(host, path, timeout=10.0):
    with urllib.request.urlopen(f"http://{host}:8080{path}", timeout=timeout) as r:
        return json.loads(r.read().decode())


def _peaks(host):
    lv = (_get(host, "/agent/snapshot").get("live") or {}).get("levels") or {}
    return {k: v for k, v in (lv.get("playback_peak_by_out") or {}).items()
            if isinstance(v, (int, float)) and v > HOT_DBFS}


def _watch(host, hot, stop):
    """Sample peaks WHILE the burst plays. One reading is a coin toss -- the burst is 2 s and the
    snapshot is a moment, so a single sample lands between segments as often as inside one."""
    while not stop.is_set():
        try:
            for ch, db in _peaks(host).items():
                hot[ch] = max(hot.get(ch, -1000.0), db)
        except Exception:
            pass
        time.sleep(0.25)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("host", nargs="?", default="antinode.local")
    ap.add_argument("--dbfs", type=float, default=-24.0)
    ap.add_argument("--seconds", type=float, default=2.5)
    a = ap.parse_args(argv)

    cfg = _get(a.host, "/agent/config")
    strips = cfg.get("strips") or []
    #: strip -> the DAC channel it actually drives. Not the identity map: on the reference
    #: appliance the subwoofer is strip 4 on channel 3, and the rears are strips 2 and 3 on
    #: channels 4 and 5.
    chan = {int(s.get("out", 0)): int(s.get("device_channel", -1)) for s in strips}
    rows = []
    print(f"==> {a.host}: {len(strips)} strip(s), burst {a.dbfs:g} dBFS for {a.seconds:g}s each")
    _post(a.host, "/agent/measure_prepare", {})
    try:
        for st in strips:
            out = int(st.get("out", 0))
            hot, stop = {}, threading.Event()
            th = threading.Thread(target=_watch, args=(a.host, hot, stop), daemon=True)
            th.start()
            try:
                r = _post(a.host, "/agent/play_noise",
                          {"output": out, "seconds": a.seconds, "dbfs": a.dbfs})
            finally:
                stop.set()
                th.join(timeout=2.0)
            err = r.get("error")
            lit = sorted(hot.items(), key=lambda kv: -kv[1])
            rows.append((out, st.get("role", "main"), r.get("band"), lit, err))
            # `playback_peak_by_out` is keyed by the STRIP, not by the DAC channel the strip
            # drives. Labelling those keys "hw" read as a hardware map and was wrong: on the
            # reference appliance strip 4 is the subwoofer on DAC channel 3, and this printed
            # "hw4", which is the rear left. The routing knows the real answer, so say it.
            where = ", ".join(
                f"strip{c}->hw{chan.get(int(c), '?')}@{db:.0f}" for c, db in lit) or "NOTHING"
            print(f"  strip {out} ({st.get('role','main'):<4}) -> {where}"
                  + (f"   ERROR: {err}" if err else ""))
            time.sleep(0.6)
    finally:
        _post(a.host, "/agent/measure_release", {})

    bad = [r for r in rows if r[4] or len(r[3]) != 1]
    print()
    if bad:
        for out, role, _band, lit, err in bad:
            if err:
                print(f"  FAIL strip {out}: {err}")
            elif not lit:
                print(f"  FAIL strip {out} ({role}) radiated nothing -- it cannot be measured")
            else:
                print(f"  FAIL strip {out} ({role}) lit {len(lit)} outputs: "
                      + ", ".join(f"strip{c}" for c, _ in lit)
                      + " -- the isolation leaks, so every IR would be of two sources")
        print("\nNOT READY TO CALIBRATE")
        return 1
    print("every strip drove exactly one output -- READY TO CALIBRATE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
