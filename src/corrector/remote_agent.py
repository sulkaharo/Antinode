"""The endpoints an agent reads to find out what the appliance is actually doing.

Split out of `remote.py`. These exist because three separate investigations stalled reasoning from
the source: an out-of-process client builds its own `PlaybackService` with no engine attached, so
it reads `None` for everything, while these answer from INSIDE the running service.

`snapshot` is the widest of them and is deliberately assembled from the other modules rather than
re-deriving anything: the routing from the store, the engaged profile from `remote_profiles`, the
level from `remote_volume`, the servo and meters from `remote_telemetry`. A snapshot that computed
its own answer would be a second opinion, which is the class of bug it was built to expose.
"""
from __future__ import annotations

import json
import os
import socket
import time

from . import store
from .remote_base import _measuring
from .remote_play import _multi_device_ok, path_plan, path_problems, running_profile_view
from .remote_profiles import _load_engaged
from .remote_srcfmt import _programme_state
from .remote_telemetry import _chain_gain_db, _servo_state
from .remote_volume import _load_volume
from .service_engine import CAM, PLAY
from .service_state import STATE

def sources_view(decision, sources, engine_device: str, engine_rms) -> dict:
    """`/agent/sources`: what the LISTENER hears, and separately what the arbiter put on the bus.

    `playing` was the arbiter's winner, which is what the engine hears only when the engine
    captures the bus. In analog direct it captures the ADC, and the remote said "TOSLINK" while
    the room was playing the extractor -- right name, wrong fact, because the TV's optical copy is
    still live on the bus. Three clients read `playing` (this page, the desktop, the touch display)
    and all three mean "what am I hearing", so the meaning is corrected here rather than in each.

    `active` keeps its meaning: that source's writer is live and making sound. `heard` is new and
    marks the one the engine is on. `bus` is the arbiter's winner, for anyone who wants it.

    `engine_rms` is the ENGINE's capture RMS (dBFS per input). In analog direct that is the ADC,
    and its first pair is always in the mixer, so it answers "is the HDMI input making sound"
    without opening a device the engine holds.
    """
    from . import devices as _dev, direct
    kind = direct.input_kind(engine_device)
    bus = decision.name
    rows = [{"name": s.name, "kind": s.kind, "device": s.device, "active": bool(s.active),
             # In optical direct the engine is on the cable itself, so the TOSLINK row is heard
             # whether or not the arbiter's signal gate currently calls it live.
             "heard": (kind == "toslink" and s.kind == "toslink")
                      or (kind == "bus" and bool(s.active) and s.name == bus)}
            for s in sources]
    out = {"playing": bus, "device": decision.device, "why": decision.why,
           "bus": bus, "bus_why": decision.why, "input": kind, "sources": rows,
           "spectrum": "the programme on the bus"}
    if kind == "analog":
        vals = [float(v) for v in (engine_rms or [])[:6] if v is not None]
        live = bool(vals) and max(vals) > _dev.SILENCE_DBFS
        rows.append({"name": "HDMI", "kind": "analog", "device": engine_device,
                     "active": live, "heard": True})
        out.update(playing="HDMI", device=engine_device,
                   why=("analog direct: the engine captures the HDMI extractor on the ADC, so the "
                        "TV is not in the audio path" + ("" if live else "; the input is silent")))
        # The spectrum is drawn from the bus tap, and the engine holds the ADC exclusively, so it
        # cannot show what is heard. Say what it IS showing rather than let it pass for the room.
        out["spectrum"] = (
            "live ADC tap on the bus"
            if bus == "Analog (ADC)" else
            "the TV's optical copy on the bus, about 165 ms behind what you hear"
            if bus == "TOSLINK" else
            "not available: the engine holds the analog input, and the bus is idle"
        )
    return out


def hello() -> dict:
    """Identity, capabilities and live state. Small enough for one UDP datagram.

    `features` and `protocol` are what let a desktop talk to a Pi it did not ship with. The
    two are separate installs and will drift, so the client asks what this host can do rather
    than assuming, and a version mismatch becomes a clear message instead of a stray 500.
    """
    from . import __version__ as ver
    from .runtime import PROTOCOL
    return {"app": "antinode", "version": ver, "protocol": PROTOCOL, "port": STATE.port,
            "hostname": socket.gethostname(), "running": PLAY.running(),
            "profiles": len(store.list_profiles()), "capture": STATE.capture,
            "features": ["devices", "measure", "measure-jobs", "transport", "profiles",
                         "telemetry", "start", "config", "play-sweep",
                         "measure-through-engines", "mcp"]
            + (["multi-device"] if _multi_device_ok() else [])}


def agent_devices(host: str) -> list[dict]:
    import urllib.request
    with urllib.request.urlopen(f"http://{host}/agent/devices", timeout=6) as r:
        return json.load(r)["devices"]


def agent_test(host: str, device, n_channels: int, channel: int, fs: int = 48000) -> None:
    import urllib.request
    req = urllib.request.Request(f"http://{host}/agent/test",
                                 data=json.dumps({"device": device, "n_channels": n_channels,
                                                  "channel": channel, "fs": fs}).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).read()


def snapshot() -> dict:
    """Everything an investigation on this appliance starts from, in ONE call.

    Measured over this project's agent transcripts: 5508 shell calls, roughly 500 of them an ad-hoc
    `ssh antinode.local '...'` re-deriving the same ground truth with a slightly different inline
    script. Five to fifteen round trips at the start of every investigation, assembled by hand, in a
    different shape each time -- so no two investigations could be compared and "before and after"
    was a matter of remembering what you had looked at first.

    Three design rules, each of which is the point rather than a detail:

    * **It never raises.** Every section is guarded independently and a failure is recorded IN its
      section. The moment this is most needed is the moment something is broken, and a snapshot that
      refuses to answer because one subsystem is down is worthless exactly then.
    * **It is diffable.** No timestamps, no uptimes, stable key order. Take one before a change and
      one after, and `diff` is the report.
    * **Volatile readings live under `live`.** Levels and the resampler servo change on every read,
      so mixing them into the structural sections would drown a real difference in noise. Diff
      everything but `live` to compare structure; read `live` to answer "is sound leaving the box".

    What each section answers, since the numbers are only useful with the question attached:

    * `playing` -- what the appliance thinks it is doing, from ITS OWN state, not a client's.
    * `programme` -- which source owns the bus and why, and which layout is being driven as against
      the one the routing describes (`narrowed` means fewer SPEAKERS driven, not fewer inputs used).
    * `plan` -- the signal path the appliance intends, plus where the machine differs from it.
      `problems` being empty is the single most informative line here: a subwoofer once played an
      empty cable for a whole session while every component separately reported success.
    * `engines` -- one per output card, because a card is a clock domain. `conv_channels` is the
      load-bearing one: a channel missing from it is a speaker running UNCORRECTED, which is the
      failure that has shipped three times and is silent every time.
    * `cards` -- what the hardware says it is, so a channel count in the routing can be checked
      against the card rather than believed.

    Reading traps that have each cost a session here, and that the numbers do not carry:
    `avail_max` in /proc is a high-water mark and not a level; an empty `running` params block means
    IDLE, not broken; and a quiet `live.levels` proves nothing at all when nothing is being played.
    """
    import json as _json

    from . import export as _export, tee as _tee
    out: dict = {}

    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    out["host"] = {"app": "antinode", "hostname": host, "port": STATE.port}

    try:
        eng = _load_engaged()
        out["playing"] = {"mode": PLAY.running(), "engaged_profile": eng.get("profile", ""),
                          "engaged_mode": eng.get("mode", ""), "volume_db": _load_volume(),
                          "want_playback": bool(STATE.want_playback),
                          "measuring": bool(_measuring()), "error": PLAY.error(),
                          # An engine that will not start: how often it has been tried, the last
                          # error, and when the watchdog will try again. See `ResumeBackoff`.
                          "watchdog": STATE.resume.view(time.monotonic())}
        # What the engine RUNS beside what the rules CHOOSE. They disagreed for fifteen minutes on
        # 2026-09-27 under a log saying the right profile was engaged; `prove-chain` judges this.
        view = running_profile_view(eng.get("profile", ""))
        out["playing"].update({k: view[k] for k in
                               ("running_profile", "wanted_profile", "running_why")})
    except Exception as e:
        out["playing"] = {"error": str(e)}

    try:
        from . import feeder, hardware
        cfg = hardware.load()
        decision, _held = feeder.pick_now(cfg.capture_device)
        out["programme"] = {"source": decision.name, "device": decision.device,
                            "why": decision.why, **_programme_state()}
    except Exception as e:
        out["programme"] = {"error": str(e)}

    try:
        from . import hardware
        cfg = hardware.load()
        strips = []
        for st in sorted(cfg.strips, key=lambda x: x.out):
            dev, ch = cfg.resolved_output(st)
            strips.append({"out": int(st.out), "name": st.label(), "role": st.role,
                           "source": st.source, "device": dev, "device_channel": int(ch),
                           "muted": bool(st.mute),
                           "sends": [int(sd.input) for sd in st.sends]})
        out["routing"] = {"enabled": bool(getattr(cfg, "enabled", False)),
                          "inputs": int(cfg.inputs), "outputs": int(cfg.outputs),
                          "fs": int(cfg.fs), "capture_device": cfg.capture_device,
                          "playback_device": cfg.playback_device, "strips": strips}
    except Exception as e:
        out["routing"] = {"error": str(e)}

    try:
        p = path_plan()
        out["plan"] = {"fs": p.fs, "links": p.describe(),
                       "problems": path_problems(), "notes": list(p.notes)}
    except Exception as e:
        out["plan"] = {"error": str(e)}

    engines: dict = {}
    #: Each engine's running config, kept so the servo block below can read `target_level` out of it
    #: instead of asking the engine for a command it does not implement -- and so the config is
    #: fetched once per engine rather than twice.
    live_configs: dict = {}
    try:
        for dev, e in PLAY.engines():
            row: dict = {}
            try:
                row["running"] = bool(e.running())
            except Exception as err:
                row["running"] = f"unknown: {err}"
            try:
                live = _json.loads(e.ws._cmd("GetConfigJson"))
                live_configs[dev] = live
                d = live.get("devices", {}) or {}
                cap = d.get("capture") or {}
                row["capture"] = {"device": cap.get("device"),
                                  "format": cap.get("format"),
                                  "channels": cap.get("channels"),
                                  "rate": d.get("capture_samplerate") or d.get("samplerate"),
                                  # Whether anything is WRITING the cable this engine reads. An
                                  # engine reading a cable nobody writes looks perfect from every
                                  # other angle -- see tee.writer_open for the hour that proved it.
                                  "fed": _tee.writer_open(cap.get("device"))}
                row["playback"] = {"device": (d.get("playback") or {}).get("device"),
                                   "format": (d.get("playback") or {}).get("format"),
                                   "rate": d.get("samplerate")}
                row["resampler"] = (d.get("resampler") or {}).get("type")
                row["rate_adjust"] = d.get("enable_rate_adjust")
                # The one that matters most: a channel absent here is playing UNCORRECTED.
                row["conv_channels"] = sorted(_export._conv_channels(live))
                # INVERTED comes too. A send's polarity is not a detail: a matrix routing is
                # defined by it -- `SL = g*(Ls - Rs)` and `SL = g*(Ls + Rs)` have identical
                # channels and identical gains and are opposite designs, one a difference that
                # cancels correlated content and one a sum that doubles it. Reported without the
                # flag, the two were indistinguishable from outside the engine, so a matrix could
                # be checked only by listening. Third element, so existing readers of [ch, gain]
                # keep working.
                row["route"] = [{"out": m["dest"],
                                 "from": [[x["channel"], round(float(x["gain"]), 2),
                                           bool(x.get("inverted"))]
                                          for x in m["sources"]]}
                                for m in ((live.get("mixers", {}).get("route", {}) or {})
                                          .get("mapping", []) or [])]
                row["gain_db"] = {k: round(float(v), 2)
                                  for k, v in (_chain_gain_db(live) or {}).items()}
                row["problems"] = _export.config_problems(live)
            except Exception as err:
                row["config_error"] = str(err)
            engines[dev] = row
    except Exception as e:
        engines = {"error": str(e)}
    out["engines"] = engines

    try:
        from . import devices as _dev
        out["cards"] = _dev.list_cards()
    except Exception as e:
        out["cards"] = {"error": str(e)}

    live_out: dict = {}
    try:
        live_out["levels"] = PLAY.levels()
    except Exception as e:
        live_out["levels_error"] = str(e)
    try:
        live_out["servo"] = {dev: _servo_state(e, live_configs.get(dev))
                             for dev, e in PLAY.engines()}
    except Exception as e:
        live_out["servo_error"] = str(e)
    # Said in the payload, not only in this docstring, because the number is read by whoever asked
    # and the caveat has to travel with it.
    # A counter, so under `live`: it moves on every engine start and would drown a structural diff.
    live_out["profile_plays"] = int(STATE.profile_plays)
    live_out["note"] = ("volatile: re-read every call. Silence here is not a fault when nothing "
                        "is being played.")
    out["live"] = live_out
    return out

