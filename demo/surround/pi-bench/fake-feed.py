"""A stand-in for the appliance's telemetry, for looking at the panel with every speaker driven.
Runs on the Pi beside try-panel.sh; plays nothing and reads the real service only for its status.
    python3 fake-feed.py PORT SECS"""
import base64, json, math, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT, SECS = int(sys.argv[1]), float(sys.argv[2])
N = ["FL", "FR", "C", "SUB", "RL", "RR", "SL", "SR"]
A = [-30, 30, 0, None, -150, 150, -90, 90]
get = lambda p: urllib.request.urlopen("http://127.0.0.1:8080" + p).read()
STATE, SRC = get("/api/state"), get("/agent/sources")

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.end_headers()
        if not self.path.startswith("/agent/live"):
            return self.wfile.write(STATE if "state" in self.path else SRC)
        o = {"n": N, "a": A, "sub": [n == "SUB" for n in N], "on": [True] * 8, "w": [None if a is None else 1.41 if abs(a) > 60 else 1.0 for a in A]}
        p = {"n": ["FL", "FR", "C", "LFE", "RL", "RR", "SL", "SR"], "a": A, "k": [0, 0, 1, 2, 3, 3, 3, 3], "on": [True] * 8}
        i = 0
        while True:
            t = time.monotonic(); f = {"db": None, "st": None, "or": [], "op": []}
            if i == 0: f.update(o=o, p=p, f=base64.b64encode(b"\0" * 1920).decode())
            hz = bytearray()
            for c in range(8):
                ph = (t * 1.6 + c * 0.21) % 1.0
                turn = 0.5 + 0.5 * math.cos(math.radians((A[c] or 0) - t * 40))     # the energy walks round the room
                lv = -22 - 16 * ph - 14 * (1 - turn)
                f["or"].append(round(lv, 1)); f["op"].append(round(lv + 9, 1))
                hz += bytes(int(max(0, min(255, 120 + lv - 8 - 7 * abs(math.sin(b * 0.7 + c + t * 0.8)) - (30 * ((ph * 2) % 1) if b > 16 else 0) - (90 if c == 3 and b > 7 else 0)))) for b in range(24))
            f["hz"] = base64.b64encode(bytes(hz)).decode(); i += 1
            try: self.wfile.write((json.dumps(f) + "\n").encode()); self.wfile.flush()
            except OSError: return
            time.sleep(max(0, 1 / 15 - (time.monotonic() - t)))
s = ThreadingHTTPServer(("127.0.0.1", PORT), H); threading.Timer(SECS, lambda: s.shutdown()).start(); s.serve_forever()
