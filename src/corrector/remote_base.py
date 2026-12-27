"""What every part of the service needs and nothing in it owns: the bus, the runtime, the jobs.

The bottom layer of the `remote.py` split (docs/agent-todo.md D4). It is small on purpose -- it
exists so the layers above it (`remote_play`, `remote_srcfmt`, `remote_measure`) can depend on the
same `LocalRuntime` and the same fan-out list without depending on each other. Two of the three
cycles that blocked the split were a single name each: `_local` and `_measuring`.

Nothing here may import from another `remote_*` module, or the layering it exists to create is
gone.
"""
from __future__ import annotations

import socket

from . import tee as _tee
from .swallowed import swallowed
from .service_engine import CAM
from .service_state import STATE

# ---- live telemetry ---------------------------------------------------------
#
# --- the engine group --------------------------------------------------------------------------
# ONE CamillaDSP per output CARD. A card is a clock domain: its own crystal, drifting tens of ppm
# against every other card's. ALSA `type multi` would bind several cards into one device with NO
# compensation, so they walk apart until one xruns (audible on a sub crossover within a session).
# Giving each card its own engine -- each capturing its own loopback-tee fanout and disciplining its
# own DAC with AsyncSinc + rate-adjust -- is what keeps them independent and stable.
#
# The FIRST card in the routing is the primary engine (CAM, port 1234); every additional card gets
# a secondary engine here on 1235, 1236, ... So a single card (including an 8-channel DAC driving a
# whole system) is exactly one engine, and only genuinely multi-card setups pay for more.
#: Loopback-tee fanouts, in device order. The tee is the single reader of the source and copies it
#: to these, so every engine gets its own clean, single-reader capture.
#:
#: DERIVED from `tee.FANOUT_ROLES`, which owns the cable map. It was a literal list here, and it
#: disagreed with the two other places that also named cables: it gave engine 2 the bus meter's
#: cable, and its last two entries named cables the tee is never told to write (agent-todo G3).
_FANOUTS = [_tee.fanout("engine", i) for i in range(len(_tee.FANOUT_ROLES["engine"]))]


#: Where the program normally arrives -- the loopback shairport writes. Free whenever AirPlay is idle;
#: if a stream is playing we say so rather than fight it for the device.
_PROD_SOURCE = "hw:Loopback,0,0"


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


#: In-flight measurement jobs on this host, id -> LocalRuntime job. Mutated in place and never
#: rebound, so unlike the fifteen values in `STATE` it survives being imported by name; the
#: `LocalRuntime` that owns these jobs is `STATE.rt`.
_JOBS: dict = {}


def _measuring() -> bool:
    """Is a measurement sweep in progress? It deliberately stops the engine to use the devices,
    so the watchdog must not fight it by resuming underneath the sweep."""
    for jid in list(_JOBS):
        try:
            if not _local().job(jid).done:
                return True
        except Exception as e:
            # Swallowing here means "assume this job is finished", which lets the watchdog resume
            # playback UNDERNEATH a running sweep -- the thing this function exists to prevent.
            swallowed(f"measuring? job {jid}", e)
    return False


def _local():
    """The server's own LocalRuntime, made once."""
    if STATE.rt is None:
        from .runtime import LocalRuntime
        STATE.rt = LocalRuntime(cam=CAM)
    return STATE.rt

