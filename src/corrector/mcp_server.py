"""Read-only Model Context Protocol (MCP) server for Antinode.

Zero external dependencies: speaks JSON-RPC 2.0 (MCP 2025-03-26 / 2024-11-05) over
both Streamable HTTP (`POST /mcp`, mounted in `web_app.py` and `remote.py`) and
newline-delimited `stdio` (`corrector mcp`).

Architectural rules:
- One owner per fact: delegates all state, diagnostics, profiles, measurements,
  routing, and room analysis to `web_app.AppBridge`, `remote_agent.snapshot()`,
  `store`, `targets`, `layouts`, and `discover`. Never computes DSP or reads
  `/proc/asound` directly.
- Read-only by default: every tool is strictly read-only (`readOnlyHint: true`,
  `destructiveHint: false`). No tool can play loud sweeps, change routing,
  delete data, or move volume.
- Agent-sized payloads: summarizes dense frequency curves and room grids into
  compact acoustic band metrics unless `include_curves=True` is requested.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import numpy as np

from . import __version__ as _VERSION
from . import layouts as _lay
from . import store as _store
from . import targets as _targets

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

_SERVER_INSTRUCTIONS = (
    "Antinode is a mixed-phase room-correction system powered by CamillaDSP. "
    "All tools exposed by this MCP server are strictly read-only so you can safely "
    "inspect live playback, appliance diagnostics, hardware routing, measurements, "
    "correction profiles, and room analysis to help the user navigate and troubleshoot "
    "the software. Read the antinode://guide/* resources for UI navigation and "
    "diagnostic interpretation."
)

_READ_ONLY_LOCAL = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_READ_ONLY_LAN = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}

_BANDS = (
    ("sub_20_80hz", 20.0, 80.0),
    ("bass_80_250hz", 80.0, 250.0),
    ("mid_250_2000hz", 250.0, 2000.0),
    ("presence_2_6khz", 2000.0, 6000.0),
    ("treble_6_20khz", 6000.0, 20000.0),
)


def _summarize_curve(freqs: list[float] | None, dbs: list[float] | None) -> dict[str, Any]:
    """Compress a frequency response curve into compact acoustic band medians."""
    if not freqs or not dbs or len(freqs) != len(dbs):
        return {}
    f = np.asarray(freqs, dtype=float)
    y = np.asarray(dbs, dtype=float)
    valid = np.isfinite(f) & np.isfinite(y)
    if not np.any(valid):
        return {}
    f, y = f[valid], y[valid]
    out: dict[str, Any] = {
        "min_db": round(float(np.min(y)), 2),
        "max_db": round(float(np.max(y)), 2),
    }
    bands: dict[str, float] = {}
    for label, lo, hi in _BANDS:
        m = (f >= lo) & (f <= hi)
        if np.any(m):
            bands[label] = round(float(np.median(y[m])), 2)
    out["bands_db"] = bands
    return out


def _strip_dense_arrays(obj: Any, *, max_list_len: int = 40) -> Any:
    """Trim large numeric arrays from nested dicts so LLM context stays lean."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(v, list) and len(v) > max_list_len and v and isinstance(v[0], (int, float)):
                out[k] = f"<{len(v)} numeric samples omitted>"
            else:
                out[k] = _strip_dense_arrays(v, max_list_len=max_list_len)
        return out
    if isinstance(obj, list):
        if len(obj) > max_list_len and obj and isinstance(obj[0], (int, float)):
            return f"<{len(obj)} numeric samples omitted>"
        return [_strip_dense_arrays(x, max_list_len=max_list_len) for x in obj]
    return obj


def _normalize_host_url(host: str) -> str:
    h = host.strip().rstrip("/")
    if not h:
        return ""
    if "://" not in h:
        h = f"http://{h}"
    # Add default appliance port 8080 if none specified
    scheme, rest = h.split("://", 1)
    if ":" not in rest.split("/", 1)[0]:
        rest = f"{rest}:8080"
    return f"{scheme}://{rest}"


@dataclass(frozen=True)
class _ToolDef:
    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class _ResourceDef:
    uri: str
    name: str
    description: str
    mime_type: str
    reader: Callable[[], str]


@dataclass(frozen=True)
class _PromptDef:
    name: str
    description: str
    arguments: list[dict[str, Any]]
    builder: Callable[[dict[str, Any]], list[dict[str, Any]]]


class McpServer:
    """Transport-independent MCP JSON-RPC 2.0 server backed by an AppBridge."""

    def __init__(
        self,
        bridge: Any,
        *,
        snapshot_fn: Callable[[], dict[str, Any]] | None = None,
        sources_fn: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._bridge = bridge
        self._snapshot_fn = snapshot_fn
        self._sources_fn = sources_fn
        self._tools: dict[str, _ToolDef] = {}
        self._resources: dict[str, _ResourceDef] = {}
        self._prompts: dict[str, _PromptDef] = {}
        self._register_defaults()

    # ── Registration ────────────────────────────────────────────────────

    def _register_tool(self, tool: _ToolDef) -> None:
        self._tools[tool.name] = tool

    def _register_resource(self, res: _ResourceDef) -> None:
        self._resources[res.uri] = res

    def _register_prompt(self, prompt: _PromptDef) -> None:
        self._prompts[prompt.name] = prompt

    def _register_defaults(self) -> None:
        # ── Tools (all strictly read-only) ──
        self._register_tool(_ToolDef(
            name="get_status",
            description=(
                "Get live Antinode status: connected host, playback mode (corrected, "
                "passthrough, or stopped), active profile, volume, headroom, clipping, "
                "programme source, routing configuration state (including why_not_configured), "
                "loudness, surround steer, and counts of saved profiles and measurements."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "refresh": {
                        "type": "boolean",
                        "description": "Force a fresh profile sync check with the remote host.",
                        "default": False,
                    }
                },
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_status,
        ))

        self._register_tool(_ToolDef(
            name="get_snapshot",
            description=(
                "Get the deep diagnostic snapshot from the running Antinode appliance: "
                "playing state, programme arbiter source, routing strips, signal-path plan "
                "and path problems, per-card CamillaDSP engines (conv_channels, fed, route, "
                "config problems), hardware cards, and live levels/resampler servo."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_snapshot,
        ))

        self._register_tool(_ToolDef(
            name="get_routing",
            description=(
                "Get the current hardware routing configuration (inputs, outputs, sample rate, "
                "capture/playback devices, output strips with roles, sends, mutes, crossovers), "
                "available audio devices/cards, and any why_not_configured diagnostic."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_routing,
        ))

        self._register_tool(_ToolDef(
            name="list_profiles",
            description=(
                "List all saved room-correction profiles with their layout, target curve, "
                "crossover, loudness settings, source measurement, remote sync status, and "
                "whether they were built by older DSP code."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "refresh": {
                        "type": "boolean",
                        "description": "Refresh remote profile sync comparison.",
                        "default": False,
                    }
                },
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_list_profiles,
        ))

        self._register_tool(_ToolDef(
            name="get_profile_summary",
            description=(
                "Inspect a named correction profile: metadata, per-channel alignment trims "
                "and delays, verification results, and acoustic band averages (before/after/"
                "target). Set include_curves=true only if raw frequency points are needed."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Exact profile name from list_profiles.",
                    },
                    "include_curves": {
                        "type": "boolean",
                        "description": "Include downsampled frequency curve arrays.",
                        "default": False,
                    },
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_profile_summary,
        ))

        self._register_tool(_ToolDef(
            name="list_measurements",
            description=(
                "List all saved room measurements with their metadata (layout, sample rate, "
                "channel/position counts, timestamps, and series revisions)."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_list_measurements,
        ))

        self._register_tool(_ToolDef(
            name="get_measurement_diagnosis",
            description=(
                "Get the acoustic diagnosis for a named room measurement: overall summary, "
                "all diagnostic findings (severity, title, detail, fix, metric), sample rate, "
                "position count, and per-channel band response summaries. Set "
                "include_curves=true only if raw frequency points are needed."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Exact measurement name from list_measurements.",
                    },
                    "include_curves": {
                        "type": "boolean",
                        "description": "Include 220-point ERB-smoothed curves per channel.",
                        "default": False,
                    },
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_measurement_diagnosis,
        ))

        self._register_tool(_ToolDef(
            name="get_room_analysis",
            description=(
                "Get the room acoustic model analysis: room dimensions, speaker positions, "
                "predicted axial/tangential room modes, SBIR/placement findings, and acoustic "
                "clues from the selected measurement/profile."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "profile": {
                        "type": "string",
                        "description": "Optional profile name to resolve active speakers.",
                        "default": "",
                    },
                    "measurement": {
                        "type": "string",
                        "description": "Optional measurement name for empirical acoustic clues.",
                        "default": "",
                    },
                    "compare": {
                        "type": "string",
                        "description": "Optional baseline measurement name to compare against.",
                        "default": "",
                    },
                },
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_room_analysis,
        ))

        self._register_tool(_ToolDef(
            name="discover_hosts",
            description="Scan the local network (LAN) for Antinode playback hosts.",
            input_schema={
                "type": "object",
                "properties": {
                    "timeout": {
                        "type": "number",
                        "description": "Discovery timeout in seconds (0.5 to 5.0).",
                        "default": 2.0,
                    }
                },
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LAN,
            handler=self._tool_discover_hosts,
        ))

        self._register_tool(_ToolDef(
            name="get_live_telemetry",
            description=(
                "Get live real-time audio meters (capture RMS, playback peak, headroom, "
                "clipping) and compact live spectrum band medians. Set include_spectrum=true "
                "to include the full downsampled spectrum array."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "include_spectrum": {
                        "type": "boolean",
                        "description": "Include raw downsampled live spectrum points.",
                        "default": False,
                    }
                },
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_live_telemetry,
        ))

        self._register_tool(_ToolDef(
            name="get_sources",
            description=(
                "Inspect all programme input sources (AirPlay, Bluetooth, UPnP, TOSLINK, "
                "HDMI/ADC), which source is currently active, which one the listener is "
                "actually hearing, and why the arbiter chose it."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_sources,
        ))

        self._register_tool(_ToolDef(
            name="get_bluetooth",
            description=(
                "Get Bluetooth A2DP adapter status (available, discoverable) and the list "
                "of paired Bluetooth audio devices."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_bluetooth,
        ))

        self._register_tool(_ToolDef(
            name="get_measure_setup",
            description=(
                "Get calibration/measurement setup state for the Calibrate view: detected "
                "microphones, installed microphone calibration files (e.g. UMIK-1 .txt), "
                "active calibration selection, and channels ready to measure."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_measure_setup,
        ))

        self._register_tool(_ToolDef(
            name="get_target_curve",
            description=(
                "Inspect a named psychoacoustic target curve (e.g. 'Harman', 'Flat', 'B&K', "
                "'Gentle tilt') as acoustic band medians. Set include_curve=true for the "
                "full frequency/dB points."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Target curve name (see antinode://guide/targets-and-layouts).",
                    },
                    "include_curve": {
                        "type": "boolean",
                        "description": "Include full frequency/dB curve arrays.",
                        "default": False,
                    },
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            annotations=_READ_ONLY_LOCAL,
            handler=self._tool_get_target_curve,
        ))

        # ── Resources (navigation & domain guides) ──
        self._register_resource(_ResourceDef(
            uri="antinode://guide/overview",
            name="Antinode Overview & UI Navigation",
            description="Map of the Antinode Studio UI sections and end-to-end room correction workflow.",
            mime_type="text/markdown",
            reader=self._res_overview,
        ))
        self._register_resource(_ResourceDef(
            uri="antinode://guide/calibration",
            name="Calibration, Design & Verification Guide",
            description="Step-by-step guidance for measuring a room, designing FIR correction, and verifying results.",
            mime_type="text/markdown",
            reader=self._res_calibration,
        ))
        self._register_resource(_ResourceDef(
            uri="antinode://guide/diagnostics",
            name="Diagnostics & Reading Traps Guide",
            description="How to read get_snapshot, path_problems, conv_channels, and measurement findings accurately.",
            mime_type="text/markdown",
            reader=self._res_diagnostics,
        ))
        self._register_resource(_ResourceDef(
            uri="antinode://guide/targets-and-layouts",
            name="Available Target Curves & Speaker Layouts",
            description="Live list of target curves and speaker layouts supported by this Antinode instance.",
            mime_type="application/json",
            reader=self._res_targets_and_layouts,
        ))

        # ── Prompts (ready-made agent workflows) ──
        self._register_prompt(_PromptDef(
            name="diagnose-system",
            description="Inspect Antinode's live status, snapshot, and routing, and report any problems in plain English.",
            arguments=[],
            builder=lambda _args: [{
                "role": "user",
                "content": {
                    "type": "text",
                    "text": (
                        "Check Antinode's live health by calling get_status, get_snapshot, and "
                        "get_routing (and reading antinode://guide/diagnostics if helpful). "
                        "Summarize what is currently playing, whether all speakers are corrected, "
                        "and clearly explain any path_problems, engine issues, or misconfigurations "
                        "along with where in the Studio UI to fix them."
                    ),
                },
            }],
        ))
        self._register_prompt(_PromptDef(
            name="review-measurement",
            description="Review a saved room measurement and advise whether it is ready to design from.",
            arguments=[{
                "name": "name",
                "description": "Measurement name (leave empty to inspect the most recent one).",
                "required": False,
            }],
            builder=lambda args: [{
                "role": "user",
                "content": {
                    "type": "text",
                    "text": (
                        f"Review the Antinode room measurement "
                        f"{repr(args.get('name')) if args.get('name') else '(pick the latest from list_measurements)'}. "
                        "Call get_measurement_diagnosis (and list_measurements if needed), "
                        "explain the acoustic findings and band balance in plain language, and "
                        "tell the user whether it is ready to design a correction profile or "
                        "what to adjust before re-measuring."
                    ),
                },
            }],
        ))
        self._register_prompt(_PromptDef(
            name="guide-setup",
            description="Inspect current setup state and walk the user through their next step in Antinode.",
            arguments=[],
            builder=lambda _args: [{
                "role": "user",
                "content": {
                    "type": "text",
                    "text": (
                        "Read antinode://guide/overview and call get_status and get_routing. "
                        "Based on what is already configured (host connection, hardware routing, "
                        "saved measurements, saved profiles, active playback), tell the user "
                        "exactly which Studio UI section to open next and what to do there."
                    ),
                },
            }],
        ))

    # ── Tool Implementations ────────────────────────────────────────────

    def _tool_get_status(self, args: dict[str, Any]) -> dict[str, Any]:
        st = self._bridge.app_state(refresh_sync=bool(args.get("refresh", False)))
        return {
            "host": st.get("host", ""),
            "host_label": st.get("host_label", ""),
            "is_remote": bool(st.get("is_remote", False)),
            "connected": bool(st.get("connected", False)),
            "error": st.get("error", ""),
            "configured": bool(st.get("configured", False)),
            "why_not_configured": st.get("why_not_configured", ""),
            "transport": st.get("transport", {}),
            "output_devices": st.get("output_devices", []),
            "loudness": bool(st.get("loudness", False)),
            "loudness_ref": st.get("loudness_ref", -20.0),
            "surround_steer": bool(st.get("surround_steer", False)),
            "can_steer": bool(st.get("can_steer", False)),
            "profile_count": len(st.get("profiles") or []),
            "measurement_count": len(st.get("measurements") or []),
        }

    def _tool_get_snapshot(self, _args: dict[str, Any]) -> dict[str, Any]:
        if self._snapshot_fn is not None:
            return self._snapshot_fn()
        host = str(getattr(self._bridge, "host", "") or "").strip()
        if host:
            url = f"{_normalize_host_url(host)}/agent/snapshot"
            with urllib.request.urlopen(url, timeout=6) as resp:
                return json.loads(resp.read().decode("utf-8"))
        # Running inside local Studio without a remote appliance: return structured local view.
        st = self._bridge.app_state(refresh_sync=False)
        return {
            "scope": "local_studio",
            "note": (
                "Connected to local Studio runtime (not an appliance daemon). "
                "Appliance-only fields (engines/plan/servo) are available when targeting "
                "an Antinode appliance host (e.g. antinode.local:8080)."
            ),
            "host": st.get("host_label", "local"),
            "connected": st.get("connected", False),
            "configured": st.get("configured", False),
            "why_not_configured": st.get("why_not_configured", ""),
            "transport": st.get("transport", {}),
        }

    def _tool_get_routing(self, _args: dict[str, Any]) -> dict[str, Any]:
        return self._bridge.routing_get()

    def _tool_list_profiles(self, args: dict[str, Any]) -> dict[str, Any]:
        profiles = self._bridge.list_profiles(refresh_sync=bool(args.get("refresh", False)))
        return {"profiles": profiles, "count": len(profiles)}

    def _tool_get_profile_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("Missing required parameter 'name'.")
        existing = _store.list_profiles()
        if name not in existing:
            raise ValueError(f"Profile {name!r} not found. Available: {existing}")
        detail = self._bridge.profile_curves(name)
        meta = dict(detail.get("meta") or {})
        ba = detail.get("before_after") or {}
        ba_summary: dict[str, Any] = {}
        for k in ("before", "after", "target"):
            c = ba.get(k)
            if isinstance(c, dict) and c.get("f") and c.get("db"):
                ba_summary[k] = _summarize_curve(c["f"], c["db"])
        # Remove raw arrays from meta copy to keep payload compact
        meta.pop("ba", None)
        out: dict[str, Any] = {
            "name": name,
            "meta": _strip_dense_arrays(meta),
            "band_summary": ba_summary,
            "verified": _strip_dense_arrays(detail.get("verified")),
        }
        if bool(args.get("include_curves", False)):
            out["before_after"] = ba
            out["fir_curve"] = detail.get("fir_curve")
        return out

    def _tool_list_measurements(self, _args: dict[str, Any]) -> dict[str, Any]:
        items = _store.list_measurement_metas()
        return {"measurements": items, "count": len(items)}

    def _tool_get_measurement_diagnosis(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("Missing required parameter 'name'.")
        existing = _store.list_measurements()
        if name not in existing:
            raise ValueError(f"Measurement {name!r} not found. Available: {existing}")
        detail = self._bridge.measurement_detail(name)
        channel_summaries = [
            {
                "label": c.get("label", ""),
                **_summarize_curve(c.get("f"), c.get("db")),
            }
            for c in (detail.get("curves") or [])
        ]
        out: dict[str, Any] = {
            "name": detail.get("name", name),
            "fs": detail.get("fs", 0),
            "n_positions": detail.get("n_positions", 0),
            "groups": detail.get("groups", []),
            "meta": detail.get("meta", {}),
            "revisions": detail.get("revisions", []),
            "summary": detail.get("summary", ""),
            "findings": detail.get("findings", []),
            "channel_bands": channel_summaries,
        }
        if bool(args.get("include_curves", False)):
            out["curves"] = detail.get("curves", [])
        return out

    def _tool_get_room_analysis(self, args: dict[str, Any]) -> dict[str, Any]:
        analysis = self._bridge.room_get(
            profile=str(args.get("profile") or ""),
            measurement=str(args.get("measurement") or ""),
            compare=str(args.get("compare") or ""),
        )
        return _strip_dense_arrays(analysis)

    def _tool_discover_hosts(self, args: dict[str, Any]) -> dict[str, Any]:
        from . import discover as _disc
        timeout = float(args.get("timeout", 2.0))
        timeout = max(0.5, min(5.0, timeout))
        agents = _disc.find_agents(timeout=timeout) or []
        return {"agents": agents, "count": len(agents)}

    def _tool_get_live_telemetry(self, args: dict[str, Any]) -> dict[str, Any]:
        live = dict(self._bridge.live_telemetry() or {})
        spec = live.get("spectrum")
        if isinstance(spec, dict) and spec.get("f") and spec.get("db"):
            live["spectrum_bands"] = _summarize_curve(spec["f"], spec["db"])
        if not bool(args.get("include_spectrum", False)):
            live.pop("spectrum", None)
        return live

    def _tool_get_sources(self, _args: dict[str, Any]) -> dict[str, Any]:
        if self._sources_fn is not None:
            return self._sources_fn()
        host = str(getattr(self._bridge, "host", "") or "").strip()
        if host:
            url = f"{_normalize_host_url(host)}/agent/sources"
            with urllib.request.urlopen(url, timeout=6) as resp:
                return json.loads(resp.read().decode("utf-8"))
        st = self._bridge.app_state(refresh_sync=False)
        return {
            "scope": "local_studio",
            "programme": (st.get("transport") or {}).get("programme") or {},
            "note": (
                "Full multi-source arbiter details (AirPlay, Bluetooth, UPnP, TOSLINK, HDMI) "
                "are available when connected to an Antinode appliance host."
            ),
        }

    def _tool_get_bluetooth(self, _args: dict[str, Any]) -> dict[str, Any]:
        return self._bridge.bluetooth_state()

    def _tool_get_measure_setup(self, _args: dict[str, Any]) -> dict[str, Any]:
        return _strip_dense_arrays(self._bridge.measure_setup())

    def _tool_get_target_curve(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("Missing required parameter 'name'.")
        available = _targets.names()
        if name not in available:
            raise ValueError(f"Target curve {name!r} not found. Available: {available}")
        curve = dict(self._bridge.target_curve(name) or {})
        out: dict[str, Any] = {
            "name": curve.get("name", name),
            "bands": _summarize_curve(curve.get("f"), curve.get("db")),
        }
        if bool(args.get("include_curve", False)):
            out["f"] = curve.get("f", [])
            out["db"] = curve.get("db", [])
        return out

    # ── Resource Readers ────────────────────────────────────────────────

    def _res_overview(self) -> str:
        return (
            "# Antinode Overview & Studio UI Navigation\n\n"
            "Antinode is a DIY mixed-phase room-correction system that measures loudspeakers "
            "in-room, designs FIR correction filters (magnitude + bounded excess-phase + "
            "modal decay control), and plays audio live through CamillaDSP.\n\n"
            "## Studio UI Sections (Top Navigation Bar)\n"
            "1. **Playback** — Master volume, mode toggle (Corrected / Passthrough / Stop), "
            "active profile selector, loudness contour, surround steering, live spectrum, and "
            "input/output meters.\n"
            "2. **Calibrate** — End-to-end calibration workflow: select mic & calibration file, "
            "run level check, capture room sweeps (one or more listening positions), inspect "
            "measurement diagnostics, design a correction profile, push to appliance, and run "
            "post-correction verification.\n"
            "3. **Room** — Physical room dimensions, speaker placement map, predicted axial/"
            "tangential room modes, SBIR analysis, and measurement-backed acoustic clues.\n"
            "4. **Algorithm** — Interactive explanation and reference for Antinode's DSP stages "
            "(target curve, excess-phase correction, modal decay control, LF alignment).\n"
            "5. **Setup** (gear icon, top-right) — Target Audio Engine host switcher (local vs. "
            "LAN Raspberry Pi appliance), hardware input/output routing patchbay, channel "
            "layouts, bass management / crossover, phantom center, and test tones.\n\n"
            "## Typical Workflow\n"
            "Setup (pick host + configure routing) -> Calibrate (level check -> sweep capture -> "
            "review findings -> design profile) -> Playback (engage profile) -> Calibrate/Verify "
            "& Room (check before/after).\n"
        )

    def _res_calibration(self) -> str:
        return (
            "# Antinode Calibration, Design & Verification Guide\n\n"
            "1. **Hardware Setup first**: Ensure `get_status` reports `configured: true`. "
            "If not, check `why_not_configured` and fix the routing in **Setup**.\n"
            "2. **Microphone & Calibration**: Load the UMIK-1 (or measurement mic) `.txt` "
            "calibration file in **Calibrate**. On macOS, ensure Microphone permission is "
            "granted in System Settings -> Privacy & Security -> Microphone.\n"
            "3. **Level Check**: Run the level check before sweeps so the mic gets healthy "
            "SNR without clipping. Avoid cranking the amplifier to unsafe levels.\n"
            "4. **Sweep Capture**: Capture the main listening position first, then optional "
            "nearby positions for spatial averaging. Keep the room quiet during sweeps.\n"
            "5. **Review Findings**: Use `get_measurement_diagnosis` to check `findings` "
            "(SNR, clipping, polarity, sub integration, room modes) before designing.\n"
            "6. **Design Profile**: Choose a target curve (see `antinode://guide/targets-and-layouts`), "
            "crossover if using a subwoofer, and run Design. Deep narrow room nulls are "
            "acoustic cancellations and should not be boosted heavily.\n"
            "7. **Push & Verify**: Push the profile to the appliance, engage it in **Playback**, "
            "and optionally run Verification in **Calibrate** to measure the corrected result.\n"
        )

    def _res_diagnostics(self) -> str:
        return (
            "# Antinode Diagnostics & Reading Traps\n\n"
            "Use `get_snapshot` for ground truth from a running appliance:\n"
            "- **`plan.problems`**: Should be empty `[]`. Any entry here explains a broken "
            "or mismatched signal path.\n"
            "- **`engines.<dev>.conv_channels`**: Lists which output channels actually have "
            "FIR convolution active. A channel missing here is playing UNCORRECTED.\n"
            "- **`engines.<dev>.capture.fed`**: Must be `true` when playing; `false` means "
            "nothing is writing to the loopback cable this engine reads.\n"
            "- **`engines.<dev>.problems`**: Config invariant violations caught by `export.config_problems`.\n"
            "- **`playing.running_profile` vs `playing.wanted_profile`**: Should match when "
            "mode is `corrected`.\n\n"
            "## Known Reading Traps\n"
            "- **Quiet `live.levels` is NOT a fault when nothing is playing** (or during a "
            "quiet passage / dialogue scene for a subwoofer or surrounds).\n"
            "- **An empty `running` params block on an ALSA card means IDLE, not broken.**\n"
            "- **The appliance owns playback state**: when connected to a Pi, playback mode, "
            "active profile, volume, and routing live on the Pi and the desktop is a view of it.\n"
        )

    def _res_targets_and_layouts(self) -> str:
        return json.dumps({
            "targets": _targets.names(),
            "layouts": _lay.keys(),
        }, indent=2)

    # ── JSON-RPC 2.0 Dispatcher ─────────────────────────────────────────

    def handle_message(self, msg: Any) -> Any:
        """Process a single JSON-RPC 2.0 request/notification or a batch list.

        Returns a JSON-serializable response dict (or list of dicts for batches),
        or `None` when the message is a notification that requires no reply.
        """
        if isinstance(msg, list):
            if not msg:
                return self._error(None, -32600, "Invalid Request: empty batch")
            replies = [r for r in (self._handle_one(item) for item in msg) if r is not None]
            return replies or None
        return self._handle_one(msg)

    def _handle_one(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            req_id = msg.get("id") if isinstance(msg, dict) else None
            return self._error(req_id, -32600, "Invalid Request")

        method = msg["method"]
        has_id = "id" in msg
        req_id = msg.get("id")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(req_id, -32602, "Invalid params: expected object") if has_id else None

        # Notifications require no response.
        if not has_id or method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                return self._ok(req_id, self._rpc_initialize(params))
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, self._rpc_tools_list())
            if method == "tools/call":
                return self._ok(req_id, self._rpc_tools_call(params))
            if method == "resources/list":
                return self._ok(req_id, self._rpc_resources_list())
            if method == "resources/read":
                return self._ok(req_id, self._rpc_resources_read(params))
            if method == "prompts/list":
                return self._ok(req_id, self._rpc_prompts_list())
            if method == "prompts/get":
                return self._ok(req_id, self._rpc_prompts_get(params))
            return self._error(req_id, -32601, f"Method not found: {method}")
        except _RpcParamError as e:
            return self._error(req_id, -32602, str(e))
        except Exception as e:
            return self._error(req_id, -32603, f"Internal error: {e}")

    def _rpc_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = str(params.get("protocolVersion") or "")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
        return {
            "protocolVersion": version,
            "capabilities": {
                "tools": {},
                "resources": {},
                "prompts": {},
            },
            "serverInfo": {
                "name": "antinode",
                "version": _VERSION,
            },
            "instructions": _SERVER_INSTRUCTIONS,
        }

    def _rpc_tools_list(self) -> dict[str, Any]:
        return {
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "inputSchema": t.input_schema,
                    "annotations": t.annotations,
                }
                for t in self._tools.values()
            ]
        }

    def _rpc_tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _RpcParamError("Missing tool 'name'.")
        tool = self._tools.get(name)
        if tool is None:
            raise _RpcParamError(f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise _RpcParamError("Tool 'arguments' must be an object.")
        try:
            result = tool.handler(arguments)
            text = json.dumps(result, indent=2, default=str)
            return {
                "content": [{"type": "text", "text": text}],
                "isError": False,
            }
        except Exception as e:
            return {
                "content": [{"type": "text", "text": f"Error running {name}: {e}"}],
                "isError": True,
            }

    def _rpc_resources_list(self) -> dict[str, Any]:
        return {
            "resources": [
                {
                    "uri": r.uri,
                    "name": r.name,
                    "description": r.description,
                    "mimeType": r.mime_type,
                }
                for r in self._resources.values()
            ]
        }

    def _rpc_resources_read(self, params: dict[str, Any]) -> dict[str, Any]:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise _RpcParamError("Missing resource 'uri'.")
        res = self._resources.get(uri)
        if res is None:
            raise _RpcParamError(f"Unknown resource URI: {uri}")
        return {
            "contents": [{
                "uri": res.uri,
                "mimeType": res.mime_type,
                "text": res.reader(),
            }]
        }

    def _rpc_prompts_list(self) -> dict[str, Any]:
        return {
            "prompts": [
                {
                    "name": p.name,
                    "description": p.description,
                    "arguments": p.arguments,
                }
                for p in self._prompts.values()
            ]
        }

    def _rpc_prompts_get(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise _RpcParamError("Missing prompt 'name'.")
        prompt = self._prompts.get(name)
        if prompt is None:
            raise _RpcParamError(f"Unknown prompt: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise _RpcParamError("Prompt 'arguments' must be an object.")
        return {
            "description": prompt.description,
            "messages": prompt.builder(arguments),
        }

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    # ── Transports ──────────────────────────────────────────────────────

    def handle_http(
        self,
        method: str,
        body: bytes = b"",
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        """Streamable HTTP adapter for BaseHTTPRequestHandler (`/mcp`)."""
        m = method.upper()
        if m != "POST":
            return (
                405,
                json.dumps({"error": "Method Not Allowed: use POST /mcp with JSON-RPC 2.0"}).encode("utf-8"),
                {
                    "Content-Type": "application/json; charset=utf-8",
                    "Allow": "POST",
                    "Cache-Control": "no-store",
                },
            )
        if not body:
            err = self._error(None, -32700, "Parse error: empty body")
            return (
                400,
                json.dumps(err).encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
            )
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception as e:
            err = self._error(None, -32700, f"Parse error: {e}")
            return (
                400,
                json.dumps(err).encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"},
            )

        reply = self.handle_message(payload)
        if reply is None:
            return (202, b"", {"Cache-Control": "no-store"})
        return (
            200,
            json.dumps(reply).encode("utf-8"),
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
            },
        )

    def serve_stdio(self, stdin=None, stdout=None) -> None:
        """Serve newline-delimited JSON-RPC 2.0 over stdio."""
        inp = stdin if stdin is not None else sys.stdin
        out = stdout if stdout is not None else sys.stdout
        for raw_line in inp:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception as e:
                reply = self._error(None, -32700, f"Parse error: {e}")
            else:
                reply = self.handle_message(msg)
            if reply is not None:
                out.write(json.dumps(reply) + "\n")
                out.flush()


class _RpcParamError(ValueError):
    """Raised internally to map invalid parameters to JSON-RPC -32602."""


def serve_stdio(target: str | None = None) -> None:
    """CLI entry point: run Antinode's read-only MCP server over stdio."""
    from . import web_app

    bridge = web_app.AppBridge(initial_host=target)
    try:
        McpServer(bridge).serve_stdio()
    finally:
        bridge._stop_tap()
