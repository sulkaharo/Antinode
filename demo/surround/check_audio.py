"""Measure a finished soundtrack, from the file: python check_audio.py programme.wav speakers.wav"""
import sys, numpy as np
NM = ["FL","FR","C","LFE","RL","RR","SL","SR"]
def load(p):
    b = np.fromfile(p, np.uint8); i = bytes(b[:200]).index(b"data") + 8
    a = b[i:]; a = a[:len(a)//24*24].reshape(-1, 8, 3).astype(np.int32)
    v = a[...,0] | a[...,1] << 8 | a[...,2] << 16
    return np.where(v >= 1 << 23, v - (1 << 24), v) / 8388608.0
def db(x): return 20*np.log10(np.sqrt(np.mean(x**2, 0)) + 1e-9)
P, O = load(sys.argv[1]), load(sys.argv[2]); sr = 48000
seg = lambda X, a, b: X[int(a*sr):int(b*sr)]
row = lambda t, v: print(f"{t:26s}" + "".join(f"{x:8.1f}" if x > -150 else "       -" for x in v))
bad = []
print(" "*26 + "".join(f"{n:>8s}" for n in NM))
row("programme peak dBFS", 20*np.log10(np.abs(P).max(0))); row("speaker peak dBFS", 20*np.log10(np.abs(O).max(0)+1e-9))
for n, a, b in [("opening",0,7.5),("2.1",17.5,37.5),("open up",37.5,42.5),("orbit",42.5,52.5),("three",52.5,62.5),("matrix same",63.1,67.4),("matrix rain",68,75),("finale",75,90),("ring out",90,96)]:
    row(n, db(seg(P,a,b)))
for k, c in enumerate([0,2,1,7,5,4,6,3]):
    v = db(seg(P, 7.5+k*1.25, 8.75+k*1.25)); 
    others = max(v[i] for i in range(8) if i != c); row("solo "+NM[c], v)
    if v[c] < -45 or others > -150: bad.append(("solo", NM[c], v))
if db(seg(P,17.5,37.5))[2:].max() > -150: bad.append("2.1 leaks")
if db(seg(P,63.1,67.4))[4:6].max() > -100: bad.append("matrix: rears not silent on identical surrounds")
r = db(seg(P,68,75)); print("rain: rears relative to sides", r[4]-r[6], r[5]-r[7])
c = np.corrcoef(seg(P,68,75)[:,6], seg(P,68,75)[:,7])[0,1]; print("rain: side L/R correlation %.3f" % c)
print("sweep through speakers:  Hz    FL    SUB")
for f in (300,160,113,80,57,40,34):
    t = 27.8 + 6.7*np.log(320/f)/np.log(10); v = db(seg(O,t-.1,t+.1)); print(f"{f:26d}{v[0]:7.1f}{v[3]:7.1f}")
A = {0:-30,1:30,2:0,4:-150,5:150,6:-90,7:90}
print("orbit: where the treble points vs where the comet is drawn")
err = []
for t in np.arange(42.9, 52.4, 0.25):
    x = np.diff(np.diff(seg(P,t-.12,t+.12),axis=0),axis=0); e = (x**2).mean(0)
    v = sum(e[c]*np.exp(1j*np.radians(a)) for c, a in A.items()); w = 360*(t-42.5)/5
    err.append((np.degrees(np.angle(v))-w+180)%360-180)
print("   error deg: median |e| %.0f, worst %.0f" % (np.median(np.abs(err)), np.max(np.abs(err))))
if np.median(np.abs(err)) > 25: bad.append("orbit does not follow the drawn path")
print("PROBLEMS:", bad or "none")
