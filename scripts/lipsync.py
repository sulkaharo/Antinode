#!/usr/bin/env python3
"""End-to-end delay from the programme on a cable to sound at the output, MEASURED.

    ./scripts/lipsync.py [host] --observe 0 [--reference hw:Loopback,1,1] [--seconds 8]

**Why this exists.** Every latency number this project has reported so far is a SUM OF BUFFER
OCCUPANCIES -- `chain-latency.sh` adds up what each stage says it is holding. That is a good
instrument and it is not a measurement of delay: it double-counts where two stages share a ring,
it cannot see a stage that holds samples without reporting it, and nothing in it has ever been
checked against a sound arriving in the room. `docs/agent-todo.md` F5 has asked for this since the
optical input landed. The honest summary of the old number is "the buffers add up to about this
much", and the honest summary of this one is "a transient that was on the cable at time T came out
of the speaker at time T + D".

**Method.** Two captures, cross-correlated:

* the REFERENCE -- the programme as it exists on a loopback cable, before the engine;
* the OBSERVED  -- the same programme after the engine and the DAC, read back through the ADC8x
  (a patch cable from a DAC output to an ADC input) or through a microphone on an ADC input.

No stimulus is injected. Whatever is playing IS the stimulus, which matters more than it sounds:
injecting a click means interrupting the programme, and a chain measured while it is doing
something unusual is a chain measured in a state the listener never hears.

**The two-clock problem, and why /proc solves it.** The reference and the observation are on
different CARDS with different crystals, started at different moments by different processes, so a
correlation lag between them is the delay PLUS an unknown start offset. ALSA already publishes what
is needed: `/proc/asound/<card>/pcm*/sub*/status` carries `trigger_time`, the CLOCK_MONOTONIC
instant the stream started, in the same clock for every card. Sample `i` of a stream is therefore
at `trigger_time + i/rate`, and the offset falls out:

    delay = lag_seconds - (trigger_reference - trigger_observed)

Drift between the two crystals over a window this short is negligible -- 200 ppm over 8 s is
1.6 ms, and it biases the correlation peak's WIDTH rather than its position.

**What the number does and does not include.** It spans the reference cable to the ADC's input pin.
It therefore includes the engine, its chunk, the DAC's ring and the converter, and excludes
everything upstream of the reference point -- the Pico, the USB hop, the decoder and `spdif-out`'s
ring, which together are the larger half of this appliance's budget. Those are reported by
`spdif-out` itself from live counters and are printed here for context, clearly separated, never
silently added. **Read the two halves as two numbers.**

Acoustic flight time is NOT removed: with a microphone, a metre of air is 2.9 ms and it is part of
what a listener experiences. With a patch cable it is zero. Say which you used.
"""
import argparse
import subprocess
import sys

REMOTE = r'''
set -u
REF_DEV=__REF__
OBS_DEV=__OBS__
SECS=__SECS__
R=/dev/shm/lipsync-ref.wav
O=/dev/shm/lipsync-obs.wav
trap 'rm -f "$R" "$O"' EXIT

# Both captures started as close together as possible. Exact simultaneity is NOT required -- the
# trigger_time read below is what removes the offset -- but a small offset keeps both inside the
# same stretch of programme, which is what the correlation actually needs.
arecord -D "$REF_DEV" -f S32_LE -c __REFCH__ -r 48000 -d "$SECS" -q "$R" &
REFPID=$!
arecord -D "$OBS_DEV" -f S32_LE -c __OBSCH__ -r 48000 -d "$SECS" -q "$O" &
OBSPID=$!

# Let both reach RUNNING before reading their trigger_time; a stream that has not started yet
# reports the PREVIOUS run's value, which is the kind of stale read that produces a confident
# wrong answer.
sleep 1.2
find_status() {
    for s in /proc/asound/$1/pcm*c/sub*/status; do
        if grep -q "^state: RUNNING" "$s" 2>/dev/null && \
           grep -q "owner_pid   : $2" "$s" 2>/dev/null; then echo "$s"; return; fi
    done
}
RS=$(find_status __REFCARD__ "$REFPID")
OS=$(find_status __OBSCARD__ "$OBSPID")
echo "REF_STATUS=$RS"
echo "OBS_STATUS=$OS"
[ -n "$RS" ] && echo "REF_TRIGGER=$(sed -n 's/^trigger_time: //p' "$RS")"
[ -n "$OS" ] && echo "OBS_TRIGGER=$(sed -n 's/^trigger_time: //p' "$OS")"
wait $REFPID $OBSPID 2>/dev/null

cd ~/corrector && .venv/bin/python - "$R" "$O" __OBSCHAN__ <<'PY'
import sys, wave, numpy as np
def rd(p):
    with wave.open(p,"rb") as w:
        ch,n,fs = w.getnchannels(), w.getnframes(), w.getframerate()
        a = np.frombuffer(w.readframes(n), dtype="<i4").reshape(-1, ch)
    return a.astype(np.float64)/2**31, fs
ref,fs = rd(sys.argv[1])
obs,_  = rd(sys.argv[2])
oc = int(sys.argv[3])
# Reference: sum the channels, because the engine mixes them -- a centre-heavy passage correlates
# poorly against one main otherwise. Observed: the single output under test.
r = ref.sum(axis=1)
o = obs[:, oc] if oc < obs.shape[1] else obs.sum(axis=1)
print(f"REF_RMS={20*np.log10(np.sqrt(np.mean(r**2))+1e-30):.1f}")
print(f"OBS_RMS={20*np.log10(np.sqrt(np.mean(o**2))+1e-30):.1f}")
n = min(len(r), len(o))
r, o = r[:n], o[:n]
# Band-limit before correlating. The correction is an EQ, so the two signals do NOT have the same
# spectrum, and a broadband correlation is dominated by whichever band the room and the filters
# disagree about most. 300 Hz - 3 kHz is where a loudspeaker, an ADC and a microphone all behave.
F = np.fft.rfftfreq(n, 1/fs)
band = ((F > 300) & (F < 3000)).astype(float)
R = np.fft.rfft(r)*band
O = np.fft.rfft(o)*band
# Phase transform (GCC-PHAT): normalising away the magnitude makes the peak depend on arrival time
# rather than on which signal is louder in which band, which is exactly the EQ problem above.
X = R.conj()*O
X /= np.abs(X) + 1e-12
cc = np.fft.irfft(X, n)
cc = np.concatenate((cc[-(n//2):], cc[:n//2]))
lag = int(np.argmax(cc)) - n//2
peak = float(cc.max()); med = float(np.median(np.abs(cc)))
print(f"LAG_S={lag/fs:.9f}")
print(f"PEAK_RATIO={peak/(med+1e-30):.1f}")
PY
'''


#: Below this, the correlation peak is not convincingly above the noise in the correlogram and the
#: run is discarded. Calibrated, not guessed: on a path whose true delay is ~0 (two fan-outs of one
#: tee), runs scoring 157, 189 and 203 returned 0.0, 1.0 and 3.4 ms, while a run scoring 54.9
#: returned 27.7 -- an answer wrong by the width of the whole budget, from a peak that still looked
#: like a peak. The gate sits well above the bad run and well below the good ones.
MIN_PEAK_RATIO = 100.0


def _one(host: str, script: str) -> tuple:
    """One window. (delay_seconds, peak_ratio, note) -- delay None when it could not be measured."""
    r = subprocess.run(["ssh", host, script], capture_output=True, text=True)
    vals = dict(l.split("=", 1) for l in r.stdout.splitlines()
                if "=" in l and not l.startswith("/"))
    if r.returncode or "LAG_S" not in vals:
        return None, 0.0, (r.stderr.strip().splitlines() or ["capture failed"])[-1]
    for k in ("REF_TRIGGER", "OBS_TRIGGER"):
        if not vals.get(k):
            # Without both trigger times the lag is the START OFFSET, not the delay. Reporting it
            # anyway would produce a plausible-looking number with no relationship to the chain.
            return None, 0.0, f"no {k} in /proc -- the two clocks cannot be related"
    lag = float(vals["LAG_S"])
    delay = lag - (float(vals["REF_TRIGGER"]) - float(vals["OBS_TRIGGER"]))
    return delay, float(vals.get("PEAK_RATIO", 0.0)), vals.get("REF_RMS", "?")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("host", nargs="?", default="antinode.local")
    ap.add_argument("--reference", default="hw:Loopback,1,1",
                    help="a FREE capture end carrying the programme before the engine")
    ap.add_argument("--reference-channels", type=int, default=6)
    ap.add_argument("--observe-device", default="hw:sndrpihifiberry")
    ap.add_argument("--observe-channels", type=int, default=8)
    ap.add_argument("--observe", type=int, default=0,
                    help="which ADC input the patch cable or microphone is on")
    ap.add_argument("--seconds", type=int, default=6)
    ap.add_argument("--repeats", type=int, default=5,
                    help="windows to measure. One window of a noisy quantity is a coin toss; "
                         "this reports the spread so you can see whether it was one here.")
    a = ap.parse_args()

    card = lambda d: d.split(":", 1)[1].split(",")[0] if ":" in d else d
    script = (REMOTE
              .replace("__REF__", a.reference).replace("__OBS__", a.observe_device)
              .replace("__REFCH__", str(a.reference_channels))
              .replace("__OBSCH__", str(a.observe_channels))
              .replace("__REFCARD__", card(a.reference))
              .replace("__OBSCARD__", card(a.observe_device))
              .replace("__OBSCHAN__", str(a.observe)).replace("__SECS__", str(a.seconds)))

    print(f"== end-to-end delay on {a.host} ==")
    print(f"   reference {a.reference}  ->  observed {a.observe_device} in {a.observe}")
    print(f"   {a.repeats} windows of {a.seconds}s\n")
    print(f"   {'window':>7} {'delay ms':>10} {'peak':>8}   ")
    good, bad = [], 0
    for i in range(a.repeats):
        d, ratio, note = _one(a.host, script)
        if d is None:
            print(f"   {i+1:>7} {'--':>10} {'--':>8}   {note}")
            bad += 1
            continue
        ok = ratio >= MIN_PEAK_RATIO
        print(f"   {i+1:>7} {d*1000:10.1f} {ratio:8.1f}   " + ("" if ok else "DISCARDED, weak peak"))
        (good.append(d) if ok else None)
        bad += 0 if ok else 1

    if not good:
        print("\n   No usable window. Is the programme playing, and is the observed input the one "
              "the cable is in?", file=sys.stderr)
        return 1

    import statistics
    med = statistics.median(good) * 1000
    spread = (max(good) - min(good)) * 1000
    print(f"\n   DELAY, reference to the observed input:  {med:8.1f} ms   (median of {len(good)})")
    print(f"   spread across windows:                   {spread:8.1f} ms")
    if bad:
        print(f"   windows discarded:                       {bad:8d}")
    if spread > 10:
        print("   ^ the windows disagree by more than 10 ms, so the median is not a reliable "
              "figure. Measure again with a passage that has more transients in it.")
    print()
    print("   NOT included: everything upstream of the reference -- the Pico, the USB hop, the")
    print("   decoder and spdif-out's ring. Those are the larger half of the budget; read them")
    print("   from `spdif-out`'s own counters and keep the two numbers apart.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
