"""Mobile web remote — a phone-friendly control surface for playback.

Owns a CamillaDSP controller and serves a small single-page app: pick output,
pick a saved correction profile, Passthrough / Corrected / Stop, and a volume
slider (via the CamillaDSP WebSocket). Ideal on the headless Pi — run it as the
always-on control server and open its URL on your phone.

    python -m corrector.cli remote --port 8080
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import plat, store

#: `remote.py` is the SERVER: the HTTP handler, the routing and playback calls it dispatches to, and
#: the run loop. Three clusters that depended on nothing else here now live beside it -- the master
#: level and its knob, the saved profiles, and everything the appliance reports about itself while
#: it plays. They are re-exported because every caller and every test says `remote.X`, and a split
#: that made those call sites move would be a rename dressed up as a refactor.
#:
#: `CAM` and `PLAY` are in `service_engine` and the mutable service state is in `service_state` for
#: the reason recorded there: two modules holding two of either is two opinions about what the
#: appliance is doing, and nothing raises when they disagree.
from .swallowed import swallowed
from .service_engine import CAM, PLAY  # noqa: F401
from .service_state import STATE
from .remote_profiles import (  # noqa: F401
    _engaged_path, _load_engaged, _profile_bytes, _save_engaged, profile_list, push_profile)
from .remote_telemetry import (  # noqa: F401
    BUS_METER_DEVICE, _CHAIN_GAIN_SHARED, _LIVE_COST, _TAP_LOCK, _chain_gain_db,
    _conv_band_gain_db, _input_levels, _servo_state, _start_busmeter, _tap_acquire, _tap_release,
    live_frames)
from .remote_volume import (  # noqa: F401
    _VOL_COALESCE_S, _VOL_PERSIST_AFTER_S, _VOL_WAKE, _load_volume, _normalise_card_volumes,
    _load_makeup, _restore_volume, _save_volume, _seed_master_volume, _start_knob,
    _volume_path, _volume_worker)
from .remote_base import _FANOUTS, _JOBS, _PROD_SOURCE, _lan_ip, _local, _measuring  # noqa: F401
from .remote_play import (  # noqa: F401
    _correction_gaps, _group_reconcile, _multi_device_ok, _output, _output_trims, _outputs,
    _overlay_current_routing, _play, _remember_playback, _requested_output, _reroute_mixer_only,
    _follow_direct_mode, _resume_playback, _retrim_levels, _routing_output, _routing_ready,
    _set_output_trim, running_profile_view,
    passthrough_params, path_notes, path_plan, path_problems, rebind_engines)
from .remote_srcfmt import (  # noqa: F401
    _FORMAT_REASSERT_S, _follow_programme_format, _programme_state)
from .remote_measure import (  # noqa: F401
    MEAS_SETTLE_S, _agent_measure, _await_program, _focus, _hotswap_pipeline, _hotswap_play,
    _play_buffer_alsa, _write_rate, agent_measure, measure_cancel, measure_job, measure_prepare,
    measure_release, measure_start, play_noise, play_noise_multi, play_probe,
    play_probe_hotswap, play_sweep,
    play_sweep_hotswap)
from .remote_agent import agent_devices, agent_test, hello, snapshot  # noqa: F401

#: The one default that cannot live in `ServiceState` itself, because it is a platform question
#: and `service_state.py` deliberately imports nothing. `remote --capture` overrides it; see the
#: field comment there for why it is not a constant. Everything else this service mutates starts
#: at the default declared beside its documentation.
STATE.capture = plat.default_loopback_capture()






















































#: Loaded at import so the very first resume already carries the remembered level. The reason it
#: has to be remembered at all is in the `volume_db` field comment in `service_state.py`.
STATE.volume_db = _load_volume()
STATE.makeup_db = _load_makeup()






























# ---- measurement mode: excite the system THROUGH the engines ------------------------------------
#
# A measurement has to travel the same path the music does, or it measures the wrong system. Playing
# the sweep straight at the output card -- what this used to do -- skips every engine, so a
# crossover's group delay (several ms at 80 Hz) is absent from the measurement and present in the
# music. And with one engine per card it cannot even reach a second card.
#
# So the excitation is injected where the PROGRAM arrives: an N-channel buffer into a loopback, fanned
# to every engine by a tee, with each engine temporarily routing input k straight to its logical
# channel k while keeping that channel's crossover, trim, delay and polarity. One buffer, one start,
# so the relative timing between all outputs is exact across cards.
#
# SPARE subdevices are used for this (4 upward), so the production tee and its systemd unit are left
# completely alone -- no root, and nothing to restore if this crashes.
#: Measurement mode held open ACROSS calls: (source_device, entered_monotonic).
#: Entering takes seconds -- engines are stopped, a tee is spawned, and each engine is polled until
#: it reports Running -- and the recorder is on another machine. If the client had to record across
#: that setup its buffer would be full of silence before a single sample played, which is exactly
#: how the level check came back "nothing reached the microphone" on a healthy system. So the client
#: prepares first, opens its stream, THEN asks for the sound.
#: Auto-release after this long without a play, so a client that dies mid-measurement cannot leave
#: the appliance silent -- the watchdog cannot spot it, because in measurement mode the engines ARE
#: running, just fed from a loopback nothing is writing.



# ---- measurement by HOT-SWAP: never rebuild a cable ---------------------------------------------
#
# The root-cause fix. Bringing up an snd-aloop cable is a race (see docs/backlog.md): the reader opens
# its capture, then spends real time building filters and opening its playback card before draining a
# chunk, so a fresh cable can overflow, be recovered, and wedge -- both ends RUNNING, both pointers
# advancing, and digital silence delivered for the rest of the run. Production never sees it because
# its cables are started once at boot and then run for days.
#
# So measurement stops building cables. The engines keep their production capture, the production tee
# keeps feeding them, and measurement is a CONFIG hot-swap: the devices section is carried over
# byte-for-byte from the RUNNING config, so CamillaDSP swaps the pipeline without touching ALSA at
# all. The race cannot be entered because nothing is ever opened.
#
# Isolating one output at a time is then a mute pattern, swapped during the SILENT GAPS between
# segments -- which needs no sample accuracy, the gaps being over a second wide. Timing across cards
# survives regardless: every segment comes from ONE buffer played into ONE source, through engines
# that never stop streaming, so their latencies are constant for the whole measurement.

#: Each engine's own config as it was before measurement, so it can be put back exactly.
















#: How many times a wedged engine is restarted before the measurement is called off. Each start is an
#: independent roll of the same race, so two retries take a ~1-in-3 failure to well under 1 in 100.
#: Level of the verification burst, dBFS. Quiet: it only has to beat the engine's own noise floor,
#: and it plays out of the speakers.
















# ---- client (used by the GUI when a remote host is configured) --------------









def _keep_own_input(hw: dict):
    """A routing arriving with a PLAY request, with this machine's own input kept.

    Reported as "if I set the capture device to the TOSLINK and restart, the setting doesn't stick
    and switches back to the HiFiBerry when I restart the Mac app".

    `Playback.hw` carries the desktop's whole routing so that what the user is looking at is what
    gets played, and `/api/start` persists it -- deliberately, because a play from the desktop is a
    deliberate act and the alternative was the appliance's config drifting from what it played.

    But WHICH SOCKET THE PROGRAMME ARRIVES ON is a fact about this machine, not a view the client
    holds. The desktop cannot see the optical cable; it restores a capture device from its own
    settings at launch and sends it with the first play, and that silently undid a choice made on
    the appliance. Worse than losing a preference: on 2026-09-06 the capture device is what
    `tee.ensure` pins the bus from, so a stale one arriving with a play request re-pinned the bus
    and took the room down.

    So the design travels and the input does not. Choosing an input is still possible and still
    deliberate -- Routing's Apply posts `/agent/config`, which is a user action rather than a side
    effect of pressing play, and that path is untouched.
    """
    from .hardware import HardwareConfig
    from . import hardware as _hw
    try:
        mine = _hw.load()
    except Exception:
        return HardwareConfig.from_dict(hw)
    for key in ("capture_device", "capture_source"):
        cur = getattr(mine, key, "")
        if cur:
            hw[key] = cur
    return HardwareConfig.from_dict(hw)


_WEB_BRIDGE_BOX: list = [None]
_MCP_SERVER_BOX: list = [None]


def _sources_payload() -> dict:
    from . import feeder, hardware
    from .remote_agent import sources_view
    try:
        cap = hardware.load().capture_device
        decision, _held = feeder.pick_now(cap)
        return sources_view(
            decision, feeder.sources(cap), STATE.direct_capture or STATE.capture,
            (PLAY.levels() or {}).get("capture_rms"))
    except Exception as e:
        return {"error": str(e), "sources": []}


def _mcp_server():
    m = _MCP_SERVER_BOX[0]
    if m is None:
        from .mcp_server import McpServer
        m = McpServer(_web_bridge(), snapshot_fn=snapshot, sources_fn=_sources_payload)
        _MCP_SERVER_BOX[0] = m
    return m


def _web_bridge():
    b = _WEB_BRIDGE_BOX[0]
    if b is None:
        import socket as _sock
        from . import web_app

        def _overlay():
            return {
                "mode": PLAY.running() or "stopped",
                "profile": _load_engaged().get("profile", ""),
                "volume_db": STATE.volume_db,
                "headroom_db": float(getattr(CAM, "headroom", 0.0) or 0.0),
                "programme": _programme_state(),
            }

        def _live_snap():
            lv = PLAY.levels()
            cap_rms = _input_levels() or lv.get("capture_rms") or []
            pk = lv.get("playback_peak") or []
            spec_out = None
            tap = STATE.tap
            if tap is not None:
                try:
                    b_data = tap.bands()
                    if b_data is not None:
                        spec_out = web_app._downsample_xy(b_data[0], b_data[1], n=120)
                except Exception:
                    pass
            return {
                "capture_rms": list(cap_rms),
                "playback_peak": list(pk),
                "capture_db": float(max(cap_rms)) if cap_rms else -96.0,
                "peak_db": float(max(pk)) if pk else -96.0,
                "spectrum": spec_out,
            }

        b = web_app.AppBridge(
            initial_host="",
            local_rt=_local(),
            state_overlay=_overlay,
            host_label=_sock.gethostname() or "antinode",
            live_provider=_live_snap,
        )
        _WEB_BRIDGE_BOX[0] = b
    return b


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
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

    def _send_mcp(self, method: str, raw_body: bytes = b""):
        status, payload, hdrs = _mcp_server().handle_http(method, raw_body, self.headers)
        self.send_response(status)
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self):
        from urllib.parse import parse_qs, urlparse
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/mcp":
            return self._send_mcp("GET")
        if path == "/remote":
            return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path == "/" or path.startswith("/assets/"):
            from . import web_app
            asset = web_app.spa_asset(path)
            if asset is not None:
                return self._send(200, asset[0], asset[1])
            if path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        if path.startswith("/api/app/"):
            from . import web_app
            try:
                res = web_app.handle_api_get(_web_bridge(), path, parse_qs(parsed.query))
                if res is not None:
                    return self._send(res[0], res[1])
            except Exception as e:
                return self._send(500, {"error": str(e)})
        if path == "/agent/hello":
            return self._send(200, hello())
        if path == "/agent/live":
            return self._live()
        if path == "/agent/measure/job":
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            return self._send(200, measure_job((q.get("id") or [""])[0]))
        if path == "/agent/stacks":
            # Where the service's CPU is going, from inside it. An appliance that should be near
            # idle sitting at 12% of a core is a fault, and from outside the process all that is
            # visible is "python". sys._current_frames is built in, costs nothing until asked, and
            # names the thread AND the line -- which is what separates "the tap is decoding" from
            # "something is polling in a loop".
            import time as _time
            n = max(1, int(_LIVE_COST["frames"]))
            out_cost = {k: round(_LIVE_COST[k] / n * 1e6, 1)
                        for k in ("spectrum", "gonio", "outputs", "encode")}
            out_cost["frames"] = _LIVE_COST["frames"]
            out_cost["us_per_frame"] = round(sum(_LIVE_COST[k] for k in
                                                 ("spectrum", "gonio", "outputs", "encode")) / n * 1e6, 1)
            for k in ("spectrum", "gonio", "outputs", "encode"):
                _LIVE_COST[k] = 0.0
            _LIVE_COST["frames"] = 0
            import sys as _sys
            import threading as _th
            import traceback as _tb
            names = {t.ident: t.name for t in _th.enumerate()}
            out = {}
            for tid, frame in _sys._current_frames().items():
                stack = _tb.extract_stack(frame)[-6:]
                out[names.get(tid, str(tid))] = [
                    f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno} {f.name}" for f in stack]
            tap_cost = {}
            try:
                c = dict(getattr(STATE.tap, "cost", {}) or {})
                bn, dn = max(1, c.get("bands_n", 0)), max(1, c.get("decode_n", 0))
                tap_cost = {"bands_us_each": round(c.get("bands_us", 0.0) / bn, 1),
                            "bands_n": c.get("bands_n", 0),
                            "decode_us_each": round(c.get("decode_us", 0.0) / dn, 1),
                            "decode_n": c.get("decode_n", 0)}
                for k in ("bands_us", "bands_n", "decode_us", "decode_n"):
                    getattr(STATE.tap, "cost", {})[k] = 0 if k.endswith("_n") else 0.0
            except Exception as e:
                tap_cost = {"error": str(e)}
            return self._send(200, {"threads": out, "live_frame_us": out_cost,
                                    "tap_thread_us": tap_cost})
        if path == "/agent/engine":
            # What the engine is ACTUALLY running, from inside the service. Three separate
            # investigations stalled on this: an out-of-process client builds its own PLAY with no
            # engine attached, so `levels()` is None and `GetConfigJson` returns None, and every
            # question about whether a hot-swap landed became a guess. live.yml is not the answer
            # either -- a swap goes over the websocket and never rewrites the file.
            import json as _json
            out = {"format_active": sorted(STATE.format_active) if STATE.format_active else None,
                   "want_playback": bool(STATE.want_playback), "measuring": bool(_measuring()),
                   # Is the watchdog backing off an engine that will not start, and why not.
                   "watchdog": STATE.resume.view(time.monotonic())}
            try:
                out["primary_running"] = PLAY.primary.running()
                out["levels"] = (PLAY.primary.levels() or {}).get("capture_rms")
            except Exception as e:
                out["levels_error"] = str(e)
            try:
                for dev, eng in PLAY.engines():
                    live = _json.loads(eng.ws._cmd("GetConfigJson"))
                    out.setdefault("engines", {})[dev] = {
                        # INVERTED comes too, and this is the SECOND place that had to be told
                        # so: `/agent/engine` builds the route here and `/agent/snapshot` builds
                        # it in `remote_agent`. Two renderings of one fact, which is the shape
                        # this repo has a rule about -- the polarity flag was added to the other
                        # one first and this endpoint went on reporting a matrix routing as
                        # though every send were in phase.
                        #
                        # It matters because polarity IS the design here: `SL = g*(Ls - Rs)` and
                        # `SL = g*(Ls + Rs)` have identical channels and identical gains and are
                        # opposite -- one cancels correlated content, the other doubles it.
                        "route": [{"out": m["dest"],
                                   "from": [(x["channel"], x["gain"], bool(x.get("inverted")))
                                            for x in m["sources"]]}
                                  for m in (live.get("mixers", {}).get("route", {})
                                            .get("mapping", []))],
                        "resampler": live.get("devices", {}).get("resampler"),
                        "rate_adjust": live.get("devices", {}).get("enable_rate_adjust"),
                        # Is the servo ACTING? target_level is what it aims for and the buffer
                        # level is where it actually is; the adjusted capture rate says whether it
                        # has any authority to close the gap. Without these three together, "the
                        # ring keeps emptying" cannot be told from "the servo is not running".
                        "servo": _servo_state(eng, live),
                        # Per-channel chain and the parameters that set LEVEL and BAND. A mixer
                        # alone cannot answer "why is the sub loud and the fronts thin" -- the
                        # crossover frequencies and gains are where that lives.
                        "chain": [{"ch": st.get("channels"), "names": st.get("names")}
                                  for st in (live.get("pipeline") or [])
                                  if st.get("type") == "Filter"],
                        "params": {k: v.get("parameters")
                                   for k, v in (live.get("filters") or {}).items()
                                   if v.get("type") in ("Gain", "Delay", "BiquadCombo",
                                                        "Limiter", "Volume", "Conv")},
                        # How much LEVEL each output's chain applies, correction FIR included.
                        # A chain listing says which filters run and the Gain params say what the
                        # trims are, but the correction itself is a Conv whose broadband gain is
                        # invisible in both -- so "why is this speaker quieter than that one"
                        # could not be answered without pulling the WAVs by hand. It can now.
                        "gain_db": _chain_gain_db(live),
                        # Every filter's TYPE, so a chain can never be read wrong by assuming what
                        # a name means: `corr_N` is a Conv in the FIR realisation and a biquad set
                        # in the fixed-pole parallel one, and a gain sum that silently skipped the
                        # second would be a confident wrong answer.
                        "types": {k: v.get("type")
                                  for k, v in (live.get("filters") or {}).items()}}
            except Exception as e:
                out["engine_error"] = str(e)
            return self._send(200, out)
        if path == "/agent/snapshot":
            # One call for the whole starting position. See `snapshot` for why it exists and for
            # the reading traps that the numbers themselves do not carry.
            return self._send(200, snapshot())
        if path == "/agent/cards":
            from . import devices as _dev
            return self._send(200, {"multi_device": _multi_device_ok(),
                                    "cards": _dev.list_cards()})
        if path == "/agent/sources":
            # What is playing and why. The "why" is the point: a source change is audible, so
            # "the music switched" needs to be answerable without reading a log.
            return self._send(200, _sources_payload())
        if path == "/agent/bluetooth":
            from . import bluetooth as bt
            if not bt.available():
                return self._send(200, {"available": False, "devices": []})
            return self._send(200, {"available": True, "adapter": bt.adapter(),
                                    "devices": [{"mac": d.mac, "name": d.name,
                                                 "connected": d.connected,
                                                 "trusted": d.trusted} for d in bt.paired()]})
        if path == "/agent/config":
            from . import hardware
            return self._send(200, hardware.load().as_dict())
        if path == "/agent/profiles":
            return self._send(200, profile_list())
        if path == "/agent/profile":
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name") or [""])[0]
            if name not in store.list_profiles():
                return self._send(404, {"error": f"no such profile '{name}'"})
            try:
                return self._send(200, _profile_bytes(name), "application/zip")
            except Exception as e:
                return self._send(500, {"error": str(e)})
        if path == "/agent/devices":
            from .measure import query_devices
            # An explicit rescan is the one thing that must not be answered from a cache, and it
            # is also the moment the heartbeat's cached copy became stale. Drop it here rather
            # than letting the two disagree for the next ten seconds.
            from .remote_play import invalidate_outputs
            invalidate_outputs()
            return self._send(200, {"devices": query_devices(rescan=True)})
        if path == "/api/mode":
            from . import direct
            return self._send(200, direct.mode_view())
        if path == "/api/state":
            lv = PLAY.levels()
            return self._send(200, {
                "running": PLAY.running(), "error": PLAY.error(),
                "profiles": store.list_profiles(), "outputs": _outputs(),
                # What is ENGAGED, which is not the same as what is running: a stopped appliance
                # still has a correction selected, and the remote should show it as such.
                "profile": _load_engaged()["profile"],
                # ...and what is RUNNING, with the rule that chose it when that differs.
                **running_profile_view(_load_engaged()["profile"]),
                "clipped": lv.get("clipped", 0),
                "headroom": float(getattr(CAM, "headroom", 0.0) or 0.0),
                # The level this appliance is actually playing at, so a connecting desktop
                # reflects it instead of pushing whatever its own slider was left on.
                "makeup_db": float(STATE.makeup_db),
                # What the PROGRAMME is, as distinct from what the routing can do. The routing may
                # be 5.1 while a stereo album plays; the listener needs to see which one is in
                # force, or a silent rear reads as a broken speaker.
                "programme": _programme_state(),
                "playback_peak_by_out": {str(k): v for k, v in
                                         (lv.get("playback_peak_by_out") or {}).items()},
                "path_problems": path_problems(),
                "capture": max(lv.get("capture_rms") or [-100.0]),
                # The BUS, not the engine: an input the mixer is not currently using reads
                # exact zero from CamillaDSP, so the routing view's input meters went dark on
                # every channel the routing had narrowed away. See `_input_levels`.
                "capture_rms": _input_levels() or lv.get("capture_rms") or [],
                "trims": _output_trims(),
                "playback_peak": lv.get("playback_peak") or [],
                "volume": STATE.volume_db,           # the appliance's own level, for the desktop to reflect
                "level": max(lv.get("playback_peak") or [-100.0])})
        return self._send(404, {"error": "not found"})

    def _live(self):
        """Stream telemetry until the client goes away.

        No Content-Length: the body is open-ended, so the response is close-delimited, which
        BaseHTTPRequestHandler's HTTP/1.0 default does correctly. The client disconnecting is
        the normal way this ends, not an error -- hence the quiet BrokenPipeError.
        """
        tap = _tap_acquire()
        if tap is None:
            # Name the TAP's device, not the engine's. It said "hw:Loopback,1,1" while failing to
            # open hw:Loopback,1,3, which sent a diagnosis after the wrong device entirely.
            return self._send(503, {"error": f"could not open the capture device "
                                             f"'{STATE.tap_capture or STATE.capture}' for live telemetry"})
        # Disable Nagle on this stream: the frames are tiny (~2 kB) at 30 Hz, and Nagle coalesces
        # them into delayed bursts over wifi -- the client keeps only the newest per burst, so the
        # graphs updated 2-3x/s instead of 30 even though the server was producing 30. Send each
        # frame immediately.
        try:
            import socket as _sock
            self.connection.setsockopt(_sock.IPPROTO_TCP, _sock.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            # The tap's OWN rate (the loopback's native 44.1k for AirPlay), not a fixed 48k:
            # the grid and the FFT frequency axis must match what was actually captured, or
            # every plotted frequency is shifted by the rate ratio.
            from urllib.parse import parse_qs, urlparse
            haze = (parse_qs(urlparse(self.path).query).get("haze") or ["0"])[0] == "1"
            for chunk in live_frames(tap, getattr(tap, "fs", 48000), haze=haze):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                  # the viewer closed the panel; normal
        finally:
            _tap_release()

    def do_POST(self):
        # Reject cross-origin browser POSTs (CSRF guard on LAN/localhost without affecting
        # curl, Python clients, or the appliance's own web remote served from the same Host).
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            from urllib.parse import urlparse as _up
            ohost = (_up(origin).netloc or "").lower()
            hhost = (self.headers.get("Host") or "").strip().lower()
            if ohost and hhost and ohost != hhost:
                return self._send(403, {"error": "cross-origin POST refused"})
        path = self.path.split("?")[0]
        if path == "/mcp":
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n) if n > 0 else b""
            return self._send_mcp("POST", raw)
        # Profile upload carries raw zip bytes, not JSON — handle before _body().
        if path == "/api/upload_profile":
            try:
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                name = (q.get("name") or [""])[0].strip()
                if not name or "/" in name or "\\" in name or name.startswith("."):
                    return self._send(400, {"error": "bad or missing profile name"})
                n = int(self.headers.get("Content-Length", 0))
                if not n or n < 0:
                    return self._send(400, {"error": "empty upload"})
                if n > 32 * 1024 * 1024:
                    return self._send(413, {"error": "profile upload exceeds 32 MB limit"})
                import tempfile
                data = self.rfile.read(n)
                with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as fh:
                    fh.write(data)
                    tmp = fh.name
                try:
                    store.import_profile_zip(tmp, name)
                finally:
                    os.unlink(tmp)
                # engage it right away if asked (the usual "push and hear it" flow)
                if (q.get("play") or ["0"])[0] in ("1", "true", "yes"):
                    _play(name, _output())
                # The engine's error goes under its OWN key. It used to be reported as
                # "error", which callers reasonably read as "the upload failed" -- so once
                # any playback attempt had failed, every later upload reported that stale
                # message and looked broken while working perfectly. "error" here now means
                # only: this upload did not happen.
                return self._send(200, {"ok": True, "profile": name,
                                        "running": PLAY.running(),
                                        "engine_error": PLAY.error(),
                                        "profiles": store.list_profiles()})
            except Exception as e:
                return self._send(500, {"error": str(e)})
        b = self._body()
        try:
            if path.startswith("/api/app/"):
                if path == "/api/app/playback/mode":
                    mode = str(b.get("mode") or "corrected")
                    prof = str(b.get("profile") or "").strip()
                    if mode == "stop":
                        STATE.want_playback = False
                        PLAY.stop()
                        _save_engaged("")
                        return self._send(200, {"ok": True, "error": ""})
                    if mode == "passthrough":
                        why = _routing_ready()
                        if why:
                            return self._send(200, {"ok": False, "error": f"nothing to play through: {why}"})
                        STATE.want_playback = True
                        _out = _output("")
                        _fs, _oc, _ic = passthrough_params(_out)
                        PLAY.primary.start("passthrough", _fs, _oc, {}, STATE.capture, _out,
                                           in_channels=_ic)
                        _restore_volume()
                        _group_reconcile(bool(PLAY.primary.running()), STATE.volume_db)
                        _save_engaged("passthrough")
                        err = PLAY.error() or ""
                        return self._send(200, {"ok": not err, "error": err})
                    # corrected
                    want_prof = prof or _load_engaged().get("profile", "")
                    if not want_prof:
                        return self._send(200, {"ok": False, "error": "no profile selected"})
                    if PLAY.running() == "corrected" and want_prof == _load_engaged().get("profile", ""):
                        return self._send(200, {"ok": True, "error": ""})
                    STATE.want_playback = True
                    r = _play(want_prof, _output(""))
                    if r.get("running") and not r.get("error"):
                        _save_engaged("corrected", want_prof)
                    err = r.get("error") or ""
                    return self._send(200, {"ok": not err, "error": err})
                if path == "/api/app/playback/volume":
                    db = max(-80.0, min(0.0, float(b.get("volume_db", -20.0))))
                    STATE.volume_db = db
                    PLAY.set_volume(db)
                    _save_volume(db)
                    return self._send(200, {"ok": True, "error": ""})
                from . import web_app
                res = web_app.handle_api_post(_web_bridge(), path, b)
                if res is not None:
                    return self._send(res[0], res[1])
                return self._send(404, {"error": f"unknown endpoint {path}"})
            if path == "/agent/play_sweep":
                return self._send(200, play_sweep(b))
            if path == "/agent/play_noise_multi":
                return self._send(200, play_noise_multi(b))
            if path == "/agent/play_probe":
                return self._send(200, play_probe(b))
            if path == "/agent/play_noise":
                # The PLAYER half of a level check. Whoever holds the microphone listens; on this
                # appliance that is usually the laptop, exactly as /agent/play_sweep works.
                return self._send(200, play_noise(b))
            if path == "/agent/measure_prepare":
                return self._send(200, measure_prepare(b))
            if path == "/agent/measure_release":
                return self._send(200, measure_release(b))
            if path == "/agent/set_card_gain":
                from . import devices as _dev
                e = _dev.set_card_volume(b.get("device", ""), int(b.get("percent", 100)))
                return self._send(200, {"error": e} if e else {"ok": True})
            if path == "/agent/card_gains":
                from . import devices as _dev
                gains = {}
                for d in (b.get("devices") or []):
                    g = _dev.card_attenuation(d)
                    if g:
                        gains[d] = g
                return self._send(200, {"gains": gains})
            if path == "/agent/measure/start":
                return self._send(200, measure_start(b))
            if path == "/agent/measure/cancel":
                return self._send(200, measure_cancel(str(b.get("id", ""))))
            if path == "/agent/measure":
                # The original blocking form, kept so a newer Pi still serves an older
                # desktop. New clients use the job endpoints above.
                return self._send(200, _agent_measure(b))
            if path == "/agent/test":
                dev = str(b.get("device") or "")
                n_ch = int(b.get("n_channels") or 2)
                ch = int(b.get("channel") or 0)
                fs = int(b.get("fs") or 48000)
                if plat.IS_LINUX and dev:
                    import subprocess, tempfile, wave
                    import numpy as np
                    from .sweep import make_sweep
                    was_playing = bool(PLAY.primary.running())
                    if was_playing:
                        PLAY.stop()
                    try:
                        # Even channel count on shared-DAI cards (e.g. 8xOUT)
                        n_play = max(2, n_ch + (n_ch % 2), ch + 1 + ((ch + 1) % 2))
                        x = make_sweep(f1=40, f2=12_000, duration=0.9, fs=fs, amplitude=0.3).excitation
                        buf = np.zeros((len(x), n_play), dtype=np.float32)
                        buf[:, ch] = x
                        pcm = (np.clip(buf, -1.0, 1.0) * 32767).astype("<i2")
                        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as fh:
                            wpath = fh.name
                        try:
                            with wave.open(wpath, "wb") as w:
                                w.setnchannels(int(n_play))
                                w.setsampwidth(2)
                                w.setframerate(int(fs))
                                w.writeframes(pcm.tobytes())
                            aplay_dev = dev.replace("hw:", "plughw:", 1) if dev.startswith("hw:") else dev
                            r = subprocess.run(["aplay", "-q", "-D", aplay_dev, wpath],
                                               capture_output=True, text=True, timeout=10.0)
                            if r.returncode != 0:
                                err = (r.stderr or r.stdout).strip()[:300]
                                return self._send(200, {"ok": False, "error": f"aplay failed: {err}"})
                        finally:
                            try:
                                os.unlink(wpath)
                            except OSError:
                                pass
                    finally:
                        if was_playing:
                            _resume_playback()
                    return self._send(200, {"ok": True})
                from .measure import play_channel
                play_channel(dev, n_ch, ch, fs=fs)
                return self._send(200, {"ok": True})
            if path == "/api/play":
                if not b.get("profile"):
                    return self._send(400, {"error": "no profile selected"})
                STATE.want_playback = True
                r = _play(b["profile"], _output(b.get("output") or ""))
                if r.get("running") and not r.get("error"):
                    # WHAT is engaged, for the remote to show. The playback ITSELF is remembered
                    # by _play, which is the only place that has the filters -- and the secondary
                    # engines need those, not a name. See the note there.
                    _save_engaged("corrected", b["profile"])
                return self._send(200, r)
            if path == "/agent/shutdown":
                # Explicit only. The service outliving the UI is the point, so nothing but a
                # deliberate request ends it.
                import threading
                self._send(200, {"ok": True})
                threading.Thread(target=_shutdown, args=(self.server,), daemon=True).start()
                return
            if path == "/agent/profile/delete":
                name = str(b.get("name") or "").strip()
                if not name or "/" in name or "\\" in name or name.startswith("."):
                    return self._send(400, {"error": "bad or missing profile name"})
                if name not in store.list_profiles():
                    return self._send(200, {"ok": True, "note": "not here"})
                try:
                    store.delete_profile(name)
                    return self._send(200, {"ok": True})
                except Exception as e:
                    return self._send(500, {"error": str(e)})
            if path == "/agent/bluetooth/forget":
                from . import bluetooth as bt
                err = bt.forget(str(b.get("mac") or ""))
                return self._send(200, {"error": err} if err else {"ok": True})
            if path == "/agent/bluetooth/discoverable":
                from . import bluetooth as bt
                err = bt.set_discoverable(bool(b.get("on", True)))
                return self._send(200, {"error": err} if err else {"ok": True})
            if path == "/agent/capture_sources":
                # One ADC behind a selector: which socket is live is a property of the card and
                # is not derivable from the device string. Only this machine can answer it.
                from . import devices as _dev
                opts, cur = _dev.capture_sources(str(b.get("device") or ""))
                return self._send(200, {"options": list(opts), "current": cur})
            if path == "/agent/config":
                from .hardware import HardwareConfig
                cfg = HardwareConfig.from_dict(b)
                err = _local().put_config(cfg)
                return self._send(200, {"error": err} if err else {"ok": True})
            if path == "/api/start":
                # A fully-specified playback request, filters included as data. Lets a
                # desktop drive this host's engine with a design that exists only in its
                # memory -- which a profile upload cannot express, since profiles carry no
                # bass management or LF mode control.
                from .runtime import Playback
                STATE.want_playback = True
                # The routing in this request is a SETTING, not an argument. It used to be
                # applied for the duration of the call and forgotten, so the appliance's own
                # config and what it was actually playing drifted apart, and every play from
                # the desktop quietly re-imposed that desktop's view. Persist it, then play
                # from what is persisted -- so the Pi is the owner of its own routing and the
                # remote shows the same thing the engine is using.
                if b.get("hw"):
                    try:
                        from .hardware import HardwareConfig
                        _local().put_config(_keep_own_input(dict(b["hw"])))
                    except Exception:
                        pass          # an unusable config must not block playback
                # The makeup gain is a SETTING too, for exactly the reason above. Pressing play
                # from the desktop is a deliberate act, so the value it carries is persisted here
                # and then read back by the appliance's own play path -- which is what lets the
                # Mac be shut down without the level changing on the next Pi reboot. Rendering a
                # view sends no /api/start, so this cannot fire from drawing a frame.
                if "makeup_db" in b:
                    try:
                        STATE.makeup_db = float(b["makeup_db"])
                        _save_volume(STATE.volume_db, STATE.makeup_db)
                    except (TypeError, ValueError):
                        pass
                STATE.forget_format()   # a desktop start rebuilds the mixer from the routing
                _overlay_current_routing(b)
                gaps = _correction_gaps(b)
                if gaps:
                    # Refused rather than played. Overlaying this host's channel count onto
                    # another machine's filter set is what produced a five-output routing running
                    # a 2.1 correction, and nothing anywhere said so.
                    return self._send(200, {
                        "running": "", "error":
                        f"this correction has no filter for output(s) "
                        f"{', '.join(str(g + 1) for g in gaps)}, which this routing marks as "
                        f"corrected -- it was designed for a different speaker layout. Design or "
                        f"pick a profile that covers every corrected output."})
                t = _local().start(Playback.from_dict(b))
                _restore_volume()
                _group_reconcile(bool(t.running and not t.error), STATE.volume_db)
                if t.running and not t.error:
                    _save_engaged(str(b.get("mode") or "corrected"), b.get("profile"))
                    _remember_playback(b)     # so a reboot resumes it (appliance behaviour)
                return self._send(200, {"running": t.running, "error": t.error})
            if path == "/api/passthrough":
                why = _routing_ready()
                if why:
                    return self._send(200, {"running": "",
                                            "error": f"nothing to play through: {why}"})
                STATE.want_playback = True
                # Derived, not assumed -- see remote_play.passthrough_params. `48000, 2` here
                # was 48 kHz stereo written down as a constant on a machine whose bus is 44.1 kHz
                # whenever AirPlay is playing and eight channels wide.
                _out = _output(b.get("output") or "")
                _fs, _oc, _ic = passthrough_params(_out)
                PLAY.primary.start("passthrough", _fs, _oc, {}, STATE.capture, _out,
                                   in_channels=_ic)
                _restore_volume()
                _group_reconcile(bool(PLAY.primary.running()), STATE.volume_db)
                _save_engaged("passthrough")     # profile untouched: still the chosen one
                return self._send(200, {"running": PLAY.running(), "error": PLAY.error()})
            if path == "/api/stop":
                STATE.want_playback = False         # deliberate stop -> the watchdog leaves it alone
                PLAY.stop()
                _save_engaged("")                # stopped, but still remembers which correction
                return self._send(200, {"running": ""})
            if path == "/api/reset":
                # A clean-slate recovery the user can trigger when the appliance is in an odd
                # state: stop the engine, sweep up any orphan/duplicate CamillaDSP, clear a
                # stale shared-capture ring, then resume the remembered playback. One call
                # instead of an ssh + systemctl restart.
                STATE.want_playback = True
                try:
                    PLAY.stop()
                    PLAY.primary._reap_others()
                    from . import capshare
                    capshare.clear_stale_ring()
                except Exception:
                    pass
                why = _resume_playback()
                return self._send(200, {"running": PLAY.running(), "error": PLAY.error(),
                                        "note": why or "reset and resumed"})
            if path == "/api/trim":
                # Per-speaker level, set by EAR from the listening position. The pink-noise match
                # measures at one mic position, and for surrounds that is a poor judge -- rears
                # sit far closer to the seat than the fronts. Measured here: it attenuated them
                # 3.4 and 6.7 dB and the 3D effect of something moving to the back went with it.
                if "out" not in b or "gain_db" not in b:
                    return self._send(400, {"error": "need out and gain_db"})
                try:
                    r = _set_output_trim(int(b["out"]), float(b["gain_db"]))
                except Exception as e:
                    return self._send(500, {"error": str(e)})
                return self._send(400 if r.get("error") else 200, r)
            if path == "/api/mode":
                # The one write path for these modes, reached only from an edit event. The engine
                # follows on the arbiter's next tick: `_follow_direct_mode` sees the capture it
                # wants change, and clearing `format_active` makes the width rule re-ask.
                from . import direct
                try:
                    r = direct.apply_mode_edit(b)
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                if "width_profiles" in b:
                    STATE.format_active = None
                return self._send(200, r)
            if path == "/api/volume":
                import math
                raw_vol = float(b.get("db", STATE.volume_db))   # default to the CURRENT level, never -20
                if not math.isfinite(raw_vol):
                    return self._send(400, {"error": "volume must be finite"})
                STATE.volume_db = max(-120.0, min(6.0, raw_vol))
                PLAY.set_volume(STATE.volume_db)    # one master level across every card
                _save_volume(STATE.volume_db)                       # the appliance remembers its own level
                return self._send(200, {"ok": True, "volume": STATE.volume_db})
        except Exception as e:
            return self._send(500, {"error": str(e)})
        return self._send(404, {"error": "not found"})

    def do_DELETE(self):
        path = self.path.split("?")[0]
        if path == "/mcp":
            return self._send_mcp("DELETE")
        return self._send(404, {"error": "not found"})








































def _shutdown(srv) -> None:
    """Stop the engine, then the server.

    Off the handler thread: `shutdown()` blocks until the serve loop exits, and the serve
    loop is currently waiting for this very handler to return.
    """
    import time
    try:
        PLAY.stop()
    except Exception:
        pass
    time.sleep(0.1)
    srv.shutdown()


#: Lifted OUT of `run()` so it can be driven by a test.
#:
#: It was a closure, which is why its only guard asserted that the SOURCE contained the words
#: "target" and "level" -- there was no way to call it. That guard passed against a version that
#: could never fire (it read the target from no config, got a string back, and bailed on the type
#: check every five seconds forever). A closure in a 160-line `run()` is not a testability
#: inconvenience; it is the reason a dead guard shipped ticked.
#: How far off target the capture buffer may sit before the engine is judged unlocked, and
#: for how many consecutive 5 s cycles. Both deliberately loose: the servo hunts by design and
#: a healthy one wanders a few hundred frames either side of target.
_SERVO_SLACK, _SERVO_STRIKES = 3.0, 4
_servo_bad = [0]

def _servo_watchdog():
    """Restart a RUNNING engine whose rate servo has locked onto the wrong capture rate.

    Found by rebooting the appliance on 2026-08-30. The engine and the tee are not ordered
    against each other, so at boot they race -- and the engine losing is completely silent. It
    comes up, plays, and passes every check there is: right profile, right routing, right
    filters, `prove-chain.py` all PASS. What it does NOT do is drain its capture. Measured:
    `capture_rate` estimated at 47746 against a 48000 source, the buffer sitting at 7164
    against a target of 2048, and the tee dropping ~2400 frames per 10 s tick -- **about 5% of
    the stream, continuously, for as long as it stays up.** Restarting the engine alone fixed
    it and the buffer settled to 2044, which is what identified the race.

    `After=antinode-tee.service` in the unit makes the race much less likely; it cannot make it
    impossible, because systemd orders the tee's EXEC and not the moment it starts writing. So
    this is the half that does not depend on timing: the appliance notices and re-locks.

    Four consecutive strikes, not one. The servo is a servo -- it hunts, and a single deep
    reading during a source change is normal. What is not normal is staying there.
    """
    try:
        if _measuring():
            # A sweep stops the engine on purpose and its buffer means nothing meanwhile.
            _servo_bad[0] = 0
            return
        eng = PLAY.primary
        if not eng or not eng.running():
            _servo_bad[0] = 0
            return
        # The RUNNING config, because `target_level` is only in there.
        #
        # This read `_servo_state(eng, None)`, and with no config that function returns the
        # target as the STRING "unavailable: pass the running config to read it" -- so the
        # type gate below reset the counter and returned, every five seconds, forever. **The
        # watchdog could never fire.** Proven by driving it with B7's own numbers (level 7164,
        # rate 47746): the gate answered False. It shipped ticked, described in three
        # documents, with a test that asserted the SOURCE contained the word "target".
        #
        # Which is the failure this repository had diagnosed twice that same day in other
        # people's guards. A test that reads source text cannot tell a working guard from a
        # dead one; only running it can.
        import json as _json
        try:
            live = _json.loads(eng.ws._cmd("GetConfigJson"))
        except Exception:
            _servo_bad[0] = 0        # cannot read the config: say nothing rather than guess
            return
        st = _servo_state(eng, live) or {}
        level, target = st.get("level"), st.get("target")
        if not isinstance(level, (int, float)) or not isinstance(target, (int, float)) \
                or target <= 0:
            _servo_bad[0] = 0        # cannot tell: say nothing rather than guess
            return
        if level <= target * _SERVO_SLACK:
            _servo_bad[0] = 0
            return
        _servo_bad[0] += 1
        if _servo_bad[0] < _SERVO_STRIKES:
            return
        _servo_bad[0] = 0
        print(f"  watchdog: capture buffer stuck at {level} against a target of {target} "
              f"(rate {st.get('capture_rate')}) -- the servo has not locked; restarting the "
              f"engine", flush=True)
        PLAY.stop()
        # Module-level `time`, so a test can drive this without waiting 1.5 s per cycle. The
        # local `import time as _t` it used to do was unreachable from a test, which is a small
        # part of why this function shipped unable to fire at all.
        time.sleep(1.5)              # the fan-out must be released before it is reopened
        why = _resume_playback()
        print("  watchdog: " + (why or "engine re-locked"), flush=True)
    except Exception as e:
        # Said out loud, not swallowed. A persistent exception here disables the watchdog for the
        # life of the process, and a silent one is indistinguishable from "the servo is fine" --
        # which is the state this whole function exists to detect.
        _servo_bad[0] = 0
        print(f"  watchdog: could not read the servo ({e})", flush=True)


def _boot_resume() -> None:
    """Resume the last playback once, at service start. Off-thread, after a beat.

    **Not on a host where nobody chose the input.** A desktop's service is spawned by
    `service.start()` with no `--capture`, so `STATE.capture` is `plat.default_loopback_capture()`
    -- a guess -- and if the routing names no capture device either, resuming opens an input nobody
    picked. On 2026-09-27 that was a week of CamillaDSP spawns on the owner's Mac, each opening
    CoreAudio capture, so macOS showed the microphone in use until someone found the orphan. Here
    the boot resume stands down and clears `want_playback`, so the watchdog stays idle too until a
    client presses play. The appliance's unit always passes `--capture`, so it resumes as before.
    """
    time.sleep(2.0)
    if not STATE.capture_chosen:
        try:
            from . import hardware
            chosen = bool((hardware.load().capture_device or "").strip())
        except Exception:
            chosen = False
        if not chosen:
            STATE.want_playback = False
            print(f"  playback: not resumed -- no capture device was chosen (no --capture, none "
                  f"in the routing), and opening the default '{STATE.capture}' unasked is what "
                  f"lit the microphone indicator; press play to start", flush=True)
            return
    why = _resume_playback()
    print("  playback: " + (why or "resumed the previous config"), flush=True)


def _watchdog_tick(now: float) -> None:
    """One pass of the playback watchdog. `now` is `time.monotonic()`.

    Module level rather than a closure in `run()`, for the reason `_servo_watchdog` gives: a loop
    body nothing can call is a loop body nothing can test.
    """
    try:
        # Keep the sub matched to the mains every cycle: restart it if it died while the
        # mains play, stop it if the mains are down. The transport handlers do this
        # immediately; this is the safety net for a crash between them.
        _group_reconcile(STATE.want_playback and not _measuring() and bool(PLAY.primary.running()),
                         STATE.volume_db)
        if not STATE.want_playback or PLAY.primary.running():
            # The episode is over: the engine is up, or nobody wants it. Said once if it had failed.
            line = STATE.resume.clear(now)
            if line:
                print("  watchdog: " + line, flush=True)
        if (not STATE.want_playback or _measuring() or PLAY.primary.running()
                or not os.path.isfile(os.path.join(store.home(), "last_playback.json"))):
            _servo_watchdog()
            return
        # Backing off. It used to retry every tick with no memory: 17,280 CamillaDSP spawns and
        # log lines a day for an engine that could never start. See `ResumeBackoff`.
        if not STATE.resume.due(now):
            return
        line = STATE.resume.record(now, _resume_playback() or "")
        if line:
            print("  watchdog: " + line, flush=True)
    except Exception as e:
        # THE handler this whole item is about. The servo watchdog shipped unable to fire
        # and this `pass` is why nobody could tell -- a disabled watchdog and a healthy
        # servo produce identical logs.
        swallowed("playback watchdog", e)


def run(port: int = 8080, capture: str = "", playback: str = "",
        lan: bool = False, tap_capture: str = "", mqtt: str = "",
        mqtt_user: str = "", mqtt_pass: str = "") -> None:
    """Serve the control API and the phone remote.

    ⚠️ Binds **loopback only** unless `lan=True`. This API has no authentication: whatever
    can reach it can start playback, upload a profile and rewrite the routing. On the
    unconditional 0.0.0.0 bind this used to use, that was every device on the network.
    Loopback is the right default now that the desktop UI is itself a local client; putting
    it on the LAN is a deliberate choice for the phone remote and the split setup, and
    `--lan` is where the user makes it.

    Binding 0.0.0.0 is also what makes macOS raise its "accept incoming connections" dialog,
    which a purely local user had no reason to be asked.
    """
    STATE.port = port
    if capture:
        STATE.capture = capture
        STATE.capture_chosen = True
    if playback:
        STATE.playback = playback
    if tap_capture:
        STATE.tap_capture = tap_capture
    host = "0.0.0.0" if lan else "127.0.0.1"
    srv = ThreadingHTTPServer((host, port), Handler)
    # Discovery is best-effort: if the UDP port is taken the server still runs and is still
    # reachable by address, so a failure here is worth a line of output and nothing more.
    # Only when shared, though -- answering "here I am" on a host nobody else can reach is
    # noise that would also list a purely local service in someone's Find results.
    probing = False
    if lan:
        from .discover import serve_probes
        probing = serve_probes(hello, port) is not None
    # flush=True throughout: this is the headless Pi's only console output, and it is almost
    # always going into a pipe or a systemd journal, where Python's block buffering means the
    # startup banner never appears at all — including the capture device, which is the single
    # most common thing to have wrong.
    where = (f"http://{_lan_ip()}:{port}   (open on your phone)" if lan
             else f"http://127.0.0.1:{port}   (this machine only; --lan to share)")
    print(f"corrector remote → {where}", flush=True)
    print(f"  capture: {STATE.capture}" + (f"   playback: {STATE.playback}" if STATE.playback else "")
          + (f"   tap: {STATE.tap_capture}" if STATE.tap_capture else ""), flush=True)
    # The tee's source follows the routing. Applied here too, not only when a routing is saved, so a
    # routing stored by a build that did not know about this is honoured from the next start.
    if plat.IS_LINUX:
        try:
            from . import feeder, hardware, tee
            cap = hardware.load().capture_device
            devs = [d.as_dict() for d in _local().devices()]
            note = tee.ensure(cap, devs)
            print(f"  {note or 'tee bus: ' + (tee.read_source() or tee.DEFAULT_SOURCE)}", flush=True)
            print(f"  {feeder.ensure(cap) or 'program writes the bus directly (no feeder needed)'}",
                  flush=True)
            print(f"  {_start_knob() or 'volume knob: not on this platform'}", flush=True)
            _m = _start_busmeter()
            if _m:
                print(f"  {_m}", flush=True)
            for note in path_notes():
                print(f"  - {note}", flush=True)
            for note in path_problems():
                print(f"  ! {note}", flush=True)
        except Exception as e:
            print(f"  program path unchanged ({e})", flush=True)
    print("  discovery: "
          + (f"answering probes on udp/{port}" if probing
             else "off (loopback only)" if not lan else "unavailable"), flush=True)
    # Browser convenience: also serve the SAME handler on port 80 when shared, so typing just
    # "http://<host>" (no :8080) reaches the phone remote. 8080 stays the primary port -- it is
    # what discovery advertises and the desktop connects to -- so this is purely additive.
    # Best-effort: binding a low port needs CAP_NET_BIND_SERVICE (the systemd unit grants it);
    # without the privilege, or if 80 is already taken, skip it with a line and 8080 still works.
    alt = None
    if lan and port != 80:
        try:
            alt = ThreadingHTTPServer((host, 80), Handler)
            threading.Thread(target=alt.serve_forever, daemon=True).start()
            print(f"  also on http://{_lan_ip()}/   (port 80 -- no :{port} needed)", flush=True)
        except OSError as e:
            alt = None
            print(f"  port 80: not bound ({e.__class__.__name__}) -- use :{port} in the browser",
                  flush=True)
    # HTTPS mirror so browsers on the LAN get a Secure Context (required for Web Audio
    # getUserMedia / remote browser microphone calibration). Self-signed cert cached once
    # under ~/.corrector/tls/. Best-effort: never blocks HTTP startup if openssl fails.
    if lan:
        try:
            import ssl, subprocess
            tls_dir = os.path.join(store.home(), "tls")
            cert_p = os.path.join(tls_dir, "cert.pem")
            key_p = os.path.join(tls_dir, "key.pem")
            if not (os.path.isfile(cert_p) and os.path.isfile(key_p)):
                os.makedirs(tls_dir, exist_ok=True)
                hn = socket.gethostname().split(".")[0] or "antinode"
                ip = _lan_ip()
                sans = [f"DNS:{hn}.local", "DNS:antinode.local", "DNS:localhost", "IP:127.0.0.1"]
                if ip and ip != "127.0.0.1":
                    sans.append(f"IP:{ip}")
                subprocess.run([
                    "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", key_p, "-out", cert_p, "-days", "3650",
                    "-subj", f"/CN={hn}.local",
                    "-addext", "subjectAltName=" + ",".join(sans),
                ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.isfile(cert_p) and os.path.isfile(key_p):
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(certfile=cert_p, keyfile=key_p)
                for tls_port in (443, 8443):
                    try:
                        hsrv = ThreadingHTTPServer((host, tls_port), Handler)
                        hsrv.socket = ctx.wrap_socket(hsrv.socket, server_side=True)
                        threading.Thread(target=hsrv.serve_forever, daemon=True).start()
                        suf = "" if tls_port == 443 else f":{tls_port}"
                        print(f"  also on https://{_lan_ip()}{suf}/   (TLS for browser mic)",
                              flush=True)
                        break
                    except OSError:
                        # silent on purpose: 443 may be busy or unprivileged; fall back to 8443
                        continue
        except Exception as e:
            print(f"  https: not enabled ({e})", flush=True)
    # A card's own mixer sits AFTER everything here, so one left attenuated makes the whole
    # appliance quiet with no visible cause -- and alsa-restore reinstates it at every boot. Put the
    # routing's output cards at full scale on startup and let the AMPLIFIER set the level: correct
    # for noise, and it means a reboot cannot quietly undo it.
    _normalise_card_volumes()

    # Appliance behaviour: resume the last playback so the engine is correcting whatever
    # arrives (AirPlay, a loopback) without anyone pressing anything. Off-thread and after a
    # beat, so opening the audio devices does not delay the server accepting connections.
    _seed_master_volume()          # so the first spawn does not begin at unity
    threading.Thread(target=_boot_resume, daemon=True).start()

    # Health watchdog: systemd's Restart=always only recovers a process that EXITS. An engine
    # that fails to open its device leaves the process alive with playback stopped -- invisible
    # to systemd, and exactly the "the Pi went silent / to Stop" state seen in use. Resume it
    # whenever it should be playing but is not, unless a measurement is deliberately using the
    # devices. camilla.start already retries the snd-aloop capture race, so this recovers the
    # rarer case where the engine died or a transient open failed after boot.

    def _ha_command(kind: str, value) -> str:
        """The ONLY thing Home Assistant may do to this appliance. "" or why not.

        Deliberately a small, explicit surface rather than handing the bridge the HTTP handler:
        HA is a third client after the desktop and the phone remote, and what makes a third client
        safe is that it can only ask for the four things a person would ask for. Every one of these
        goes through the same path the web remote uses, so the appliance persists and re-reads its
        own state exactly as it does for everyone else.
        """
        if kind == "volume":
            STATE.volume_db = float(value)
            PLAY.set_volume(STATE.volume_db)
            _save_volume(STATE.volume_db, STATE.makeup_db)
            return ""
        if kind == "transport":
            if value:
                STATE.want_playback = True
                return _resume_playback()
            STATE.want_playback = False       # a deliberate stop; the watchdog leaves it alone
            PLAY.stop()
            return ""
        if kind == "mode":
            why = _routing_ready()
            if why:
                return f"nothing to play through: {why}"
            STATE.want_playback = True
            engaged = _load_engaged()
            if value == "passthrough":
                # The same three steps `/api/passthrough` takes, and `_save_engaged("passthrough")`
                # leaves the chosen PROFILE untouched -- switching to passthrough is a comparison,
                # not a decision to stop using the correction.
                _fs, _oc, _ic = passthrough_params()
                PLAY.primary.start("passthrough", _fs, _oc, {}, STATE.capture, _output(""),
                                   in_channels=_ic)
                _restore_volume()
                _group_reconcile(bool(PLAY.primary.running()), STATE.volume_db)
                _save_engaged("passthrough")     # profile untouched: still the chosen one
                return PLAY.error() or ""
            if not engaged.get("profile"):
                return "no correction profile is engaged, so there is nothing to correct with"
            return str(_play(engaged["profile"], _output("")).get("error") or "")
        if kind == "profile":
            if value not in store.list_profiles():
                return f"no profile called {value!r} on this appliance"
            STATE.want_playback = True
            r = _play(value, _output(""))
            # Exactly what `/api/play` does, in the same order: `_play` remembers the PLAYBACK
            # (the filters, which the secondary engines need), and this records what is ENGAGED
            # for the pickers to show. Only on success -- naming a correction that failed to
            # start is how the remote came to show one thing while another played.
            if r.get("running") and not r.get("error"):
                _save_engaged("corrected", value)
            return str(r.get("error") or "")
        return f"unknown command {kind!r}"

    def _ha_state() -> dict:
        """What the bridge publishes, assembled from the same answers `/api/state` gives.

        `source` is added because Home Assistant wants to show where the music is coming from and
        `/api/state` reports the programme's LAYOUT rather than its origin -- two different
        questions that both read like "source".
        """
        out = {"running": PLAY.running(), "error": PLAY.error(),
               "profiles": store.list_profiles(),
               "profile": _load_engaged()["profile"],
               "volume": STATE.volume_db,
               "programme": _programme_state(),
               "path_problems": path_problems()}
        try:
            from . import sources as _src
            active = [d["name"] for d in _src.program_sources() if d.get("active")]
            out["source"] = active[0] if active else ""
        except Exception:
            out["source"] = ""
        return out

    def _watchdog():
        while True:
            # Every 5 s, not 15. It is a no-op when healthy, and it is now the thing that recovers a
            # SOURCE CHANGE: when the tee renegotiates (an optical input relocking from 48 kHz music
            # to a 44.1 kHz stream) the fan-outs are reopened at the new rate, which starves the
            # engines until they are restarted against it. Fifteen seconds of that is a long silence
            # for something that resolves itself in one.
            time.sleep(5.0)
            _watchdog_tick(time.monotonic())
    threading.Thread(target=_watchdog, daemon=True).start()

    # Home Assistant, if there is a broker to talk to. Started AFTER the watchdog and everything
    # else, and its failure is a sentence rather than an exception: an appliance whose music stops
    # because a message broker went away would be a worse appliance than one with no home
    # automation at all. `--mqtt off` opts out entirely.
    if str(mqtt).strip().lower() not in ("off", "no", "none", "0"):
        from .homeassistant import Bridge
        host, _, p = str(mqtt or "").partition(":")
        STATE.ha = Bridge(socket.gethostname() or "antinode", _ha_state, _ha_command,
                          host=host.strip(), port=int(p or 1883),
                          username=mqtt_user or os.environ.get("ANTINODE_MQTT_USER", ""),
                          password=mqtt_pass or os.environ.get("ANTINODE_MQTT_PASS", ""))
        why = STATE.ha.start()
        print("  home assistant: " + (why or f"published to {STATE.ha.host}:{STATE.ha.port}"),
              flush=True)

    # The source arbiter. Separate from the watchdog and much faster, because this is what makes
    # "start AirPlay and it just plays" true: five seconds of the turntable after someone presses
    # play on their phone is long enough to think it has not worked. Reading whether a cable is
    # being written is a few /proc lines, so twice a second costs nothing.
    _fmt_tick = [False]              # every other 0.5 s pass -> ~1 s
    def _arbiter_loop():
        import time
        from . import feeder, hardware
        while True:
            time.sleep(0.5)
            try:
                note = feeder.tick(hardware.load().capture_device)
                if note:
                    print(f"  source: {note}", flush=True)
                # Straight after the source decision, on the same tick, because it is a
                # CONSEQUENCE of it: direct mode follows which source owns the bus, and asking a
                # tick later would leave the engine on the wrong device for half a second. A no-op
                # unless the mode is on and the answer actually changed.
                note = _follow_direct_mode()
                if note:
                    print(f"  {note}", flush=True)
                # Every OTHER pass, so ~1 s: the widening side of this is what the listener
                # notices -- a film's first surround effect plays out of nothing until the rears
                # are routed -- and 5 s on the watchdog made "immediate to widen" untrue by up to
                # five seconds. 1 s bounds it while keeping the level read to once a second.
                _fmt_tick[0] = not _fmt_tick[0]
                if _fmt_tick[0]:
                    note = _follow_programme_format()
                    if note:
                        print(f"  {note}", flush=True)
            except Exception as e:
                # The source arbiter. If this stops, inputs stop being switched between and the
                # programme format stops being followed -- silently, and forever.
                swallowed("source arbiter loop", e)
    if plat.IS_LINUX:
        threading.Thread(target=_arbiter_loop, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        PLAY.stop()
        if alt is not None:
            alt.shutdown()
        print("\nstopped", flush=True)


def _page() -> str:
    """The phone remote's page, read from `assets/remote.html`.

    It was a 13 kB string literal in the middle of the service. It is HTML, CSS and JavaScript;
    keeping it in `assets/` means an editor treats it as such, and a diff to the page stops being
    a diff to `remote.py`.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "remote.html")
    with open(path, encoding="utf-8") as fh:
        return fh.read()


#: Read once, at import, and held as a plain string.
#:
#: The first attempt made this a lazy proxy object with `encode`, `__str__` and `__len__`, to avoid
#: a disk read at import. That was the wrong trade twice over: this module already reads
#: `volume.json` at import, so the read is not novel -- and a proxy that implements *some* of `str`
#: breaks the first caller that uses a method nobody thought of, which is exactly what happened
#: (`test_the_live_spectrum_is_readable` went AttributeError). A thing that is almost a string is
#: worse than the string.
PAGE = _page()
