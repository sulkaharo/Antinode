"""How much of the picture flashes more than three times a second, and when: python check_flash.py VIDEO"""
import subprocess as sp, sys, numpy as np
g = np.frombuffer(sp.check_output(["ffmpeg","-v","error","-i",sys.argv[1],"-an","-vf","scale=32:18:flags=area,format=gray","-f","rawvideo","-"]), np.uint8).reshape(-1,18,32)
lum = (g/255.)**2.2; n = len(g); rate = np.zeros(g.shape)
for y in range(18):
    for x in range(32):
        s = lum[:,y,x]; ev = np.zeros(n); hi = lo = s[0]; d = 0
        for i, v in enumerate(s):
            hi, lo = max(hi, v), min(lo, v)
            if d >= 0 and hi - v >= .1: ev[i] = 1; d = -1; lo = v
            elif d <= 0 and v - lo >= .1: ev[i] = 1; d = 1; hi = v
        rate[:,y,x] = np.convolve(ev, np.ones(60))[:n]/2
over = rate > 3
cnt = over.sum((1,2)); print("most cells over the limit at once:", cnt.max(), "of 576  (WCAG small-area limit here is about 21)")
for t in np.unique(np.nonzero(cnt)[0]//60): 
    k = over[t*60:(t+1)*60].any(0); print(f"  {t}s cells (x,y):", [(int(b)*60, int(a)*60) for a, b in np.argwhere(k)][:10], "max", rate[t*60:(t+1)*60].max())
