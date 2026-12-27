"""Local web GUI for measurement, correction, and playback control.

Runs a small stdlib HTTP server (no framework) that works on this Mac and, later,
on the headless Pi — just open the browser at the printed URL. Plots are rendered
server-side (matplotlib) so the page stays dependency-free.

    python -m corrector.cli gui --port 8765
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from .sweep import make_sweep
from . import plots


def group_label(chans: list[int]) -> str:
    names = {0: "L", 1: "R", 2: "Sub"}
    return "+".join(names.get(c, str(c)) for c in chans)


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.busy = ""                      # non-empty while an operation runs
        self.out_device = None          # measurement/test output (device index)
        self.in_device = None           # measurement input = UMIK (device index)
        self.play_capture = "BlackHole 2ch"   # CamillaDSP capture (device name)
        self.play_output = None               # CamillaDSP output (device name)
        self.n_channels = 2
        self.fs = 48_000
        self.duration = 12.0
        self.f1, self.f2 = 20.0, 20_000.0
        self.measure_mixed = True
        self.cal_path = None
        self.groups: list[list[int]] = []
        self.positions: list[dict[int, np.ndarray]] = []   # each: {group_idx: ir}
        self.arrivals: dict[int, int] = {}
        self.corrections: dict[int, object] = {}
        self.camilla: subprocess.Popen | None = None
        self.camilla_mode = ""

    def cal(self):
        if not self.cal_path:
            return None
        from .calibration import load_umik
        try:
            return load_umik(self.cal_path)
        except Exception:
            return None


S = State()
CAMILLA_BIN = os.path.abspath("camilladsp")


# --------------------------------------------------------------------------- ops

def do_measure() -> dict:
    from .measure import measure
    sweep = make_sweep(f1=S.f1, f2=S.f2, duration=S.duration, fs=S.fs)
    groups = [[c] for c in range(min(S.n_channels, 2))]
    if S.measure_mixed and S.n_channels >= 2:
        groups.append([0, 1])
    S.groups = groups
    if not S.positions:
        irs, arr = measure(sweep, S.out_device, S.in_device, S.n_channels, groups,
                           ir_seconds=0.5, return_arrivals=True)
        S.arrivals = {g[0]: arr[gi] for gi, g in enumerate(groups)
                      if len(g) == 1 and gi in arr}
    else:
        irs = measure(sweep, S.out_device, S.in_device, S.n_channels, groups,
                      ir_seconds=0.5)
    S.positions.append(irs)
    return {"positions": len(S.positions),
            "groups": [group_label(g) for g in groups]}


def do_design() -> dict:
    from .design import design_channel
    cal = S.cal()
    chans = sorted({g[0] for g in S.groups if len(g) == 1})
    info = {}
    for ch in chans:
        gi = next(i for i, g in enumerate(S.groups) if g == [ch])
        irs = [p[gi] for p in S.positions if gi in p]
        corr = design_channel(irs, S.fs, taps=16384, cal=cal)
        S.corrections[ch] = corr
        info[group_label([ch])] = {"taps": corr.taps,
                                   "latency_ms": round(corr.latency_samples / S.fs * 1e3, 1)}
    return info


def grouped_irs() -> dict[str, list[np.ndarray]]:
    out: dict[str, list[np.ndarray]] = {}
    for gi, chans in enumerate(S.groups):
        label = group_label(chans)
        out[label] = [p[gi] for p in S.positions if gi in p]
    return out


def start_camilla(mode: str) -> dict:
    from .export import (save_corrections, build_config, write_config,
                         inter_channel_align, headroom_volumes)
    stop_camilla()
    cap = S.play_capture or "BlackHole 2ch"
    out = S.play_output or _out_name()
    cvol, pvol, _ = headroom_volumes(S.corrections)
    if mode == "corrected":
        if not S.corrections:
            return {"error": "no correction designed yet"}
        files = save_corrections("filters", S.corrections)
        gains, delays = inter_channel_align(S.corrections, S.fs, S.arrivals or None)
        cfg = build_config(fs=S.fs, out_channels=S.n_channels, corr_files=files,
                           capture_device=cap, playback_device=out, volume_db=cvol,
                           channel_gains=gains, channel_delays=delays)
    else:
        cfg = build_config(fs=S.fs, out_channels=S.n_channels, corr_files={},
                           capture_device=cap, playback_device=out, volume_db=pvol)
    write_config("filters/live.yml", cfg)
    S.camilla = subprocess.Popen([CAMILLA_BIN, "filters/live.yml"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    S.camilla_mode = mode
    return {"running": mode}


def stop_camilla() -> dict:
    if S.camilla and S.camilla.poll() is None:
        S.camilla.terminate()
        try:
            S.camilla.wait(timeout=2)
        except Exception:
            S.camilla.kill()
    S.camilla, S.camilla_mode = None, ""
    return {"running": ""}


def _out_name() -> str:
    from .measure import query_devices
    if S.out_device is None:
        return "MacBook Pro Speakers"
    for d in query_devices():
        if d["index"] == S.out_device:
            return d["name"]
    return "MacBook Pro Speakers"


# ------------------------------------------------------------------------ server

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self._send(200, PAGE.encode(), "text/html")
        if path == "/api/devices":
            from .measure import query_devices
            return self._send(200, {"devices": query_devices(rescan=not S.busy),
                                    "out": S.out_device, "in": S.in_device})
        if path == "/api/status":
            return self._send(200, {"busy": S.busy, "positions": len(S.positions),
                                    "designed": sorted(group_label([c]) for c in S.corrections),
                                    "camilla": S.camilla_mode})
        if path.startswith("/api/plot/"):
            return self._plot(path)
        return self._send(404, {"error": "not found"})

    def _plot(self, path):
        try:
            if path.endswith("response.png"):
                png = plots.response_png(grouped_irs(), S.fs, cal=S.cal())
            elif path.endswith("correction.png"):
                ch = int(self.path.split("ch=")[1])
                png = plots.correction_png(S.corrections[ch], group_label([ch]))
            elif path.endswith("impulse.png"):
                ch = int(self.path.split("ch=")[1])
                gi = next(i for i, g in enumerate(S.groups) if g == [ch])
                png = plots.impulse_png(S.positions[-1][gi], S.fs, group_label([ch]))
            else:
                return self._send(404, {"error": "no plot"})
            return self._send(200, png, "image/png")
        except Exception as e:  # empty/missing data -> blank
            return self._send(400, {"error": str(e)})

    def do_POST(self):
        path = self.path.split("?")[0]
        b = self._body()
        if path == "/api/settings":
            for k in ("out_device", "in_device", "n_channels", "duration",
                      "measure_mixed", "cal_path", "play_capture", "play_output"):
                if k in b:
                    setattr(S, k, b[k])
            return self._send(200, {"ok": True})
        if path == "/api/test":
            return self._run("testing", lambda: self._test(b))
        if path == "/api/measure":
            return self._run("measuring", do_measure)
        if path == "/api/clear":
            S.positions.clear(); S.corrections.clear()
            return self._send(200, {"positions": 0})
        if path == "/api/design":
            return self._run("designing", do_design)
        if path == "/api/camilla":
            act = b.get("action")
            return self._send(200, stop_camilla() if act == "stop" else start_camilla(act))
        return self._send(404, {"error": "not found"})

    def _test(self, b):
        from .measure import play_channel
        play_channel(S.out_device, S.n_channels, int(b.get("channel", 0)), fs=S.fs)
        return {"ok": True}

    def _run(self, tag, fn):
        if S.busy:
            return self._send(409, {"error": f"busy: {S.busy}"})
        with S.lock:
            S.busy = tag
            try:
                return self._send(200, fn())
            except Exception as e:
                return self._send(500, {"error": str(e)})
            finally:
                S.busy = ""


def _serve(port: int) -> ThreadingHTTPServer:
    os.makedirs("filters", exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return srv


def run(port: int = 8765) -> None:
    """Serve the GUI over HTTP (headless / Pi — open the URL in a browser)."""
    srv = _serve(port)
    print(f"corrector GUI → http://127.0.0.1:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        stop_camilla()
        print("\nstopped")


def run_native(port: int = 8765) -> None:
    """Open the GUI in a native desktop window (WKWebView on macOS)."""
    import webview

    srv = _serve(port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    webview.create_window("corrector", f"http://127.0.0.1:{port}",
                          width=1060, height=940)
    webview.start()
    stop_camilla()


PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<title>corrector</title>
<style>
 body{font:14px system-ui,sans-serif;margin:0;background:#0f1115;color:#e6e6e6}
 header{padding:12px 18px;background:#161a22;font-weight:600;font-size:16px}
 main{max-width:980px;margin:0 auto;padding:18px}
 .card{background:#161a22;border:1px solid #232838;border-radius:10px;padding:14px 16px;margin:12px 0}
 h2{margin:0 0 10px;font-size:14px;color:#9fb3d1;text-transform:uppercase;letter-spacing:.5px}
 button{background:#2471a3;color:#fff;border:0;border-radius:7px;padding:8px 12px;margin:3px;cursor:pointer;font-size:13px}
 button.sec{background:#39404f} button:disabled{opacity:.4;cursor:default}
 select,input{background:#0f1115;color:#e6e6e6;border:1px solid #333b4d;border-radius:6px;padding:6px;margin:3px}
 img{width:100%;border-radius:8px;background:#fff;margin-top:8px}
 .row{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
 #status{color:#8fd19e} .err{color:#e77}
 .pill{background:#232838;border-radius:20px;padding:3px 10px;font-size:12px;margin-left:6px}
</style></head><body>
<header>corrector <span class="pill" id="cam">idle</span></header>
<main>
 <div class="card"><h2>Devices</h2>
  <div class="row">Output <select id="out"></select> Input <select id="in"></select>
   Channels <input id="nch" type="number" value="2" min="1" max="8" style="width:56px">
   <button class="sec" onclick="devices()">Refresh</button></div>
  <div class="row"><button onclick="test(0)">Test L</button><button onclick="test(1)">Test R</button>
   UMIK cal <input id="cal" placeholder="/path/umik.txt" style="width:220px"></div>
 </div>
 <div class="card"><h2>Measure</h2>
  <div class="row">Sweep <input id="dur" type="number" value="12" style="width:60px">s
   <label><input type="checkbox" id="mixed" checked> also measure L+R (bass sum)</label>
   <button onclick="measure()">Capture position</button>
   <button class="sec" onclick="clearM()">Clear</button>
   <span id="pos" class="pill">0 positions</span></div>
  <img id="resp" src="" alt="">
 </div>
 <div class="card"><h2>Correction</h2>
  <button onclick="design()">Design correction</button>
  <span id="des" class="pill"></span>
  <img id="corrL" src=""><img id="corrR" src=""><img id="impL" src="">
 </div>
 <div class="card"><h2>Playback (CamillaDSP)</h2>
  <div class="row">Capture <select id="pcap"></select> Output <select id="pout"></select></div>
  <div class="row">
   <button onclick="cam('passthrough')">Start passthrough</button>
   <button onclick="cam('corrected')">Start corrected</button>
   <button class="sec" onclick="cam('stop')">Stop</button></div>
  <div class="row"><span class="pill">set macOS system output to the Capture device (e.g. BlackHole 2ch), then play music</span></div>
 </div>
 <div id="status"></div>
</main>
<script>
const $=id=>document.getElementById(id);
async function j(u,m,b){const r=await fetch(u,{method:m||'GET',headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):null});return r.json()}
function say(t,e){$('status').innerHTML=e?'<span class=err>'+t+'</span>':t}
async function devices(){const d=await j('/api/devices');
 const fill=(el,kind)=>{el.innerHTML='';d.devices.filter(x=>x[kind]>0).forEach(x=>{const o=document.createElement('option');o.value=x.index;o.text='['+x.index+'] '+x.name;el.add(o)})};
 const fillN=(el,kind,prefer)=>{el.innerHTML='';d.devices.filter(x=>x[kind]>0).forEach(x=>{const o=document.createElement('option');o.value=x.name;o.text=x.name;el.add(o)});if(prefer)[...el.options].forEach((o,i)=>{if(o.value.includes(prefer))el.selectedIndex=i})};
 fill($('out'),'out');fill($('in'),'in');fillN($('pcap'),'in','BlackHole');fillN($('pout'),'out');}
async function settings(){await j('/api/settings','POST',{out_device:+$('out').value,in_device:+$('in').value,n_channels:+$('nch').value,duration:+$('dur').value,measure_mixed:$('mixed').checked,cal_path:$('cal').value||null})}
async function psettings(){await j('/api/settings','POST',{play_capture:$('pcap').value,play_output:$('pout').value,n_channels:+$('nch').value})}
async function test(c){await settings();say('playing test tone…');await j('/api/test','POST',{channel:c});say('done')}
async function measure(){await settings();say('measuring… (sweep playing)');const r=await j('/api/measure','POST',{});if(r.error){say(r.error,1);return}$('pos').textContent=r.positions+' positions';$('resp').src='/api/plot/response.png?t='+Date.now();say('captured position '+r.positions)}
async function clearM(){await j('/api/clear','POST',{});$('pos').textContent='0 positions';$('resp').src='';say('cleared')}
async function design(){say('designing…');const r=await j('/api/design','POST',{});if(r.error){say(r.error,1);return}$('des').textContent=Object.keys(r).join(', ');
 $('corrL').src='/api/plot/correction.png?ch=0&t='+Date.now();$('corrR').src='/api/plot/correction.png?ch=1&t='+Date.now();$('impL').src='/api/plot/impulse.png?ch=0&t='+Date.now();say('correction designed')}
async function cam(a){if(a!=='stop')await psettings();const r=await j('/api/camilla','POST',{action:a});$('cam').textContent=r.running||r.error||'idle';say(r.error?r.error:('camilla: '+(r.running||'stopped')),!!r.error)}
devices();
</script></body></html>"""
