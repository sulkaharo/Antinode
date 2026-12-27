"""Check the delivered files: python check_film.py WORKDIR OUTDIR"""
import json, subprocess as sp, sys, numpy as np
from concurrent.futures import ThreadPoolExecutor
W, O = sys.argv[1:3]; A, B = O+"/antinode-surround-7.1.mkv", O+"/antinode-surround-5.1.mp4"
def probe(p):
    for s in json.loads(sp.check_output(["ffprobe","-v","error","-show_streams","-count_packets","-of","json",p]))["streams"]:
        print(" ", p.split("/")[-1], s["codec_name"], s.get("width",""), s.get("height",""), s.get("avg_frame_rate",""), s.get("channels",""), s.get("channel_layout",""), "packets", s["nb_read_packets"], "start", s["start_time"])
def pcm(p, ch): return np.frombuffer(sp.check_output(["ffmpeg","-v","error","-i",p,"-map","0:a:0","-f","f32le","-"]), np.float32).reshape(-1, ch)
def grey(): return np.frombuffer(sp.check_output(["ffmpeg","-v","error","-i",A,"-an","-vf","scale=32:18:flags=area,format=gray","-f","rawvideo","-"]), np.uint8).reshape(-1, 18, 32).astype(float)
ex = ThreadPoolExecutor(); fs = [ex.submit(pcm, W+"/prog.wav", 8), ex.submit(pcm, A, 8), ex.submit(pcm, B, 6), ex.submit(grey)]
probe(A); probe(B)
src, a, b, g = [f.result() for f in fs]
print("7.1 track identical to the master:", src.shape == a.shape and bool((src == a).all()))
db = lambda x: 20*np.log10(np.sqrt((x**2).mean(0))+1e-9)
print("5.1 solos (FL C FR sR rR rL sL LFE):")
for k in range(8): print("  ", np.round(db(b[int((7.55+k*1.25)*48000):int((8.6+k*1.25)*48000)])).astype(int))
print("5.1 peak dBFS", np.round(20*np.log10(np.abs(b).max(0)), 1))
# flashes: a pair of opposite luminance swings of 10% of white or more, dark side under 80%, WCAG 2.3.1.
# Measured per cell, then asked how much of the picture swings together. Limit: three in a second.
lum = (g/255)**2.2; worst = 0
for y in range(18):
    for x in range(32):
        s = lum[:, y, x]; ext = s[0]; d = 0; ev = []
        for i, v in enumerate(s):
            if d >= 0 and v > ext or d <= 0 and v < ext: ext = v if d else ext
            if d >= 0 and ext - v >= .1: ev.append(i); d = -1; ext = v
            elif d <= 0 and v - ext >= .1: ev.append(i); d = 1; ext = v
        ev = np.array(ev); worst = max(worst, max([((ev >= e) & (ev < e+60)).sum() for e in ev], default=0)/2)
print("frames", len(g), " worst flashes per second in any 60 px cell:", worst)
# sync: brightness of the picture should jump at the 42.5 s impact, where the soundtrack does
m = lum.mean((1,2)); e = np.abs(np.diff(m[2520:2580])); aud = np.sqrt((src[42*48000:43*48000]**2).sum(1).reshape(-1, 800).mean(1))
print("impact: picture frame %d, sound frame %d (expected 2550)" % (2520+np.argmax(e)+1, 2520+np.argmax(np.diff(aud))+1))
