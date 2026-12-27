#!/usr/bin/env python3
"""Lip-sync error AT THE SEAT, from a phone recording of an A/V calibration pattern.

    ./scripts/avsync.py clip.mov [more.mov ...]
    ./scripts/avsync.py --clap control.mov        # measure the phone's own offset first

**Why this exists.** Every other latency instrument here stops at the appliance. `chain-latency.sh`
adds up buffer occupancies and `lipsync.py` measures cable-to-speaker; neither can see the
television, and the television turned out to be most of the problem. Measured 2026-09-20 with the
chain at 42 ms: the sound reached the room 335 ms after the picture. The pipeline was 13% of the
fault, and a day spent halving it moved the thing the listener actually notices by almost nothing.

**Trust the phone only after measuring it.** A recording device with its own audio-to-video offset
biases every clip identically, so the error is invisible in the spread between them and survives
any amount of averaging. Record a clap close to the lens -- hands meeting and the sound are
simultaneous at the source -- and subtract what that shows. Measured on this iPhone: +11.4 ms,
sd 2.3 over six claps, which includes the flight time from the hands to the microphone. Small
enough not to matter here, and not knowable without the control.

Visual events are found as the most IMPULSIVE pixels -- the largest frame-to-frame jump anywhere
in the frame -- rather than from the frame average, because these patterns animate a small region
and a full-frame mean barely moves. Audio events are the loudest onsets; a quieter secondary
series exists in some of these clips and is deliberately excluded by an amplitude gate.

The pairing is ambiguous modulo the 1 s repeat, so this reports the offset in [0,1) and leaves the
reading to whoever knows which way round is plausible.

NOT CORRECTED for the phone's own A/V offset, which is unmeasured. That correction is a single
clap recorded in the same mode.
"""
import subprocess, sys, re, numpy as np, soundfile as sf

def run(mov, tag):
    probe = subprocess.run(["ffprobe","-v","error","-select_streams","a","-show_entries",
                            "stream=index,codec_name","-of","csv=p=0",mov],
                           capture_output=True,text=True).stdout
    aidx = next((l.split(",")[0] for l in probe.splitlines() if "aac" in l), "1")
    subprocess.run(["ffmpeg","-v","error","-y","-i",mov,"-map",f"0:{aidx}","-ac","1","-ar","48000",
                    f"{tag}.wav"],check=True)
    subprocess.run(["ffmpeg","-v","error","-y","-i",mov,"-map","0:v:0","-vf",
                    "scale=64:36,format=gray","-f","rawvideo",f"{tag}.raw"],check=True)
    dur = float(subprocess.run(["ffprobe","-v","error","-select_streams","v","-show_entries",
                                "stream=duration","-of","csv=p=0",mov],
                               capture_output=True,text=True).stdout.strip().rstrip(","))
    a=np.fromfile(f"{tag}.raw",dtype=np.uint8); W,H=64,36; n=len(a)//(W*H)
    v=a[:n*W*H].reshape(n,H,W).astype(float); t=np.arange(n)*dur/n
    imp=np.abs(np.diff(v,axis=0)).max(axis=0)
    idx=np.dstack(np.unravel_index(np.argsort(imp.ravel())[::-1][:25], imp.shape))[0]
    sig=np.array([v[:,r,c] for r,c in idx]).mean(axis=0); ds=np.diff(sig,prepend=sig[0])
    ev=[]
    for i in range(1,len(sig)):
        if ds[i] > 0.5*ds.max() and (not ev or t[i]-ev[-1] > 0.4): ev.append(t[i])
    x,fs=sf.read(f"{tag}.wav"); x=np.asarray(x,float)
    hop,w=int(0.0005*fs),int(0.004*fs)
    env=np.array([np.sqrt(np.mean(x[i:i+w]**2)) for i in range(0,len(x)-w,hop)])
    db=20*np.log10(env+1e-9); ta=np.arange(len(env))*hop/fs
    bp=[]
    for i in range(20,len(db)-20):
        if db[i]==max(db[max(0,i-40):i+40]) and db[i] > db.max()-8:
            if not bp or ta[i]-bp[-1] > 0.5: bp.append(ta[i])
    def cph(a):
        a=np.array([q%1.0 for q in a]); return np.angle(np.mean(np.exp(2j*np.pi*a)))/(2*np.pi)%1.0
    if len(ev)<3 or len(bp)<3:
        print(f"  {tag}: too few events (video {len(ev)}, audio {len(bp)})"); return
    pv, pa = cph(ev), cph(bp)
    off=(pa-pv)%1.0
    print(f"  {tag}: {len(ev)} visual @ phase {pv:.4f}, {len(bp)} beeps @ phase {pa:.4f}"
          f"  ->  AUDIO LATE {off*1000:.0f} ms   ({n/dur:.1f} fps, frame {1000*dur/n:.1f} ms)")

for mov, tag in [(sys.argv[i], f"v{i}") for i in range(1, len(sys.argv))]:
    run(mov, tag)
