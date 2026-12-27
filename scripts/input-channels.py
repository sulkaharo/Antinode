#!/usr/bin/env python3
"""Per-channel peak and RMS of a capture device on the appliance, read straight off the cable.

    ./scripts/input-channels.py [host] [--device hw:Loopback,1,1] [--seconds 6] [--channels 6]

**Why this exists rather than `/agent/engine`'s `levels`.** That array is CamillaDSP's own view of
its capture, and it is the right instrument for most questions -- but not when the question is
whether a channel is arriving at all, because the engine is then both the subject and the witness.
It reports only on channels its pipeline consumes, so a channel the mixer narrowed away reads exact
digital zero however loud it really is; the same property that once stranded this appliance in 2.1
with a 5.1 film playing (`remote_srcfmt._follow_programme_format`). Reading the cable with nothing
but ALSA in the way gives an answer that does not depend on the engine's configuration being right.

It also separates two answers the engine conflates. `-1000` in `levels` is a SENTINEL -- "no
measurement" -- and it looks in a table exactly like a very quiet channel. Here, digital silence
reports as `-inf` from a real measurement over real samples, and a channel that could not be read
at all is an error. Those are different faults and they had to stop looking alike: an LFE channel
sitting at `-1000` for a hundred seconds is what prompted this script, and from the engine alone
there was no way to tell "the decoder emits zeros" from "the mixer is not consuming it".

The recording lands in `/dev/shm` (RAM) and is deleted. `/tmp` is tmpfs on the reference appliance
too, but only by luck of configuration, and a measurement that writes to the SD card is a
measurement that can cause the fault it is looking for (CLAUDE.md, the storage rules).

Note what this is NOT: a timing instrument. Standing an `arecord` on a cable gives it a
non-real-time reader with its own period, so gaps and fills measured this way are the stand-in's,
not production's. Energy per channel does not care.
"""
import argparse
import subprocess
import sys

REMOTE = r'''
set -e
F=/dev/shm/input-channels.$$.wav
trap 'rm -f "$F"' EXIT
arecord -D __DEV__ -f S32_LE -c __CH__ -r 48000 -d __SEC__ -q "$F" 2>/dev/null
cd ~/corrector && .venv/bin/python - "$F" <<'PY'
import sys, wave, numpy as np
with wave.open(sys.argv[1], "rb") as w:
    ch, n = w.getnchannels(), w.getnframes()
    a = np.frombuffer(w.readframes(n), dtype="<i4").reshape(-1, ch).astype(np.float64) / 2**31
full = 0.0
print(f"frames {a.shape[0]}  channels {ch}")
for c in range(ch):
    x = a[:, c]
    pk = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(x * x)))
    # A channel that is EXACTLY zero is a different fact from one that is merely quiet, and the
    # whole point of this script is to tell them apart -- so it is named, not rounded to -inf.
    exact = "  EXACT DIGITAL ZERO" if pk == 0.0 else ""
    f = lambda v: "-inf  " if v <= 0 else f"{20*np.log10(v):6.1f}"
    print(f"  ch {c}   peak {f(pk)}   rms {f(rms)}{exact}")
PY
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("host", nargs="?", default="antinode.local")
    ap.add_argument("--device", default="hw:Loopback,1,1",
                    help="a FREE capture end. In direct mode the engine is off the fan-out, so "
                         "hw:Loopback,1,1 is available; otherwise pick a spare one.")
    ap.add_argument("--seconds", type=int, default=6)
    ap.add_argument("--channels", type=int, default=6)
    a = ap.parse_args()
    script = (REMOTE.replace("__DEV__", a.device).replace("__CH__", str(a.channels))
                    .replace("__SEC__", str(a.seconds)))
    print(f"== {a.device} on {a.host}, {a.seconds}s ==")
    r = subprocess.run(["ssh", a.host, script])
    if r.returncode:
        print("  could not record -- is the device free? a hw: capture admits one reader.",
              file=sys.stderr)
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
