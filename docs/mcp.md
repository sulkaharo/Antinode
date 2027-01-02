# Antinode MCP Server (AI Agent Integration)

Antinode includes a built-in, zero-dependency **Model Context Protocol (MCP)** server so you can
point an AI assistant (Claude Desktop, Cursor, Antigravity, etc.) directly at your Studio app or
Raspberry Pi appliance. The agent can inspect live playback, diagnose signal-path problems, review
room measurements, compare target curves, and walk you through the Studio UI step by step.

---

## Connecting an Agent

### Option 1: Streamable HTTP (recommended)

Every running Antinode server mounts MCP at `/mcp` (JSON-RPC 2.0, MCP `2025-03-26` / `2024-11-05`):

- **Raspberry Pi appliance**: `http://antinode.local:8080/mcp`
- **Local Studio app**: `http://127.0.0.1:8765/mcp`

Example MCP client config:

```json
{
  "mcpServers": {
    "antinode": {
      "url": "http://antinode.local:8080/mcp"
    }
  }
}
```

### Option 2: Local `stdio` bridge

For MCP clients that launch a local command instead of connecting over HTTP:

```json
{
  "mcpServers": {
    "antinode": {
      "command": "corrector",
      "args": ["mcp", "--target", "antinode.local:8080"]
    }
  }
}
```

Omit `--target` to inspect the local machine's store and Studio runtime.

---

## Safety Model: Read-Only by Design

Antinode drives real amplifiers and loudspeakers, and the appliance HTTP API has no LAN
authentication. Every MCP tool is **strictly read-only** (`readOnlyHint: true`,
`destructiveHint: false`):

- **Exposed**: live status, appliance diagnostic snapshot, programme sources, live meters/spectrum,
  hardware routing, Bluetooth state, mic/calibration setup, measurements & acoustic findings,
  profiles & alignment metadata, target curves, room model analysis, and LAN host discovery.
- **Intentionally excluded**: playing sweeps or test tones, changing volume, switching playback
  mode, editing hardware routing, deleting measurements or profiles, and starting design/capture
  jobs. The agent inspects and explains; you click the audible or mutating action in the Studio UI.

---

## Tools (14)

| Tool | What it inspects |
|---|---|
| `get_status` | Connected host, playback mode, active profile, volume, headroom, clipping, programme source, `configured` / `why_not_configured`, loudness, surround steer, and library counts. |
| `get_snapshot` | Deep appliance diagnostic snapshot: `playing`, `programme`, `routing`, `plan` (`problems`), per-card `engines` (`conv_channels`, `fed`, `route`, `problems`), `cards`, and `live` levels/servo. |
| `get_sources` | All programme inputs (AirPlay, Bluetooth, UPnP, TOSLINK, HDMI/ADC), which are active, which one is actually heard, and why the arbiter selected it. |
| `get_live_telemetry` | Live input RMS, output peaks, headroom, clipping, and compact spectrum band medians (`include_spectrum: true` for raw points). |
| `get_routing` | Hardware routing config (inputs, outputs, sample rate, devices, strips/sends/crossovers), available devices/cards, and `why_not_configured`. |
| `get_bluetooth` | Bluetooth A2DP adapter availability, discoverable state, and paired devices. |
| `get_measure_setup` | Calibration setup for the **Calibrate** view: detected microphones, installed mic calibration files (e.g. UMIK-1 `.txt`), active selection, and channels. |
| `list_profiles` | Saved correction profiles with layout, target curve, crossover, loudness, source measurement, remote sync status, and code-freshness flag. |
| `get_profile_summary` | Profile metadata, alignment trims/delays, verification summary, and before/after/target band averages (`include_curves: true` for raw curves). |
| `get_target_curve` | Acoustic band summary for any named target curve (`Harman`, `Flat`, `B&K`, `Gentle tilt`, etc.; `include_curve: true` for raw points). |
| `list_measurements` | Saved room measurements with layout, sample rate, dates, and series revisions. |
| `get_measurement_diagnosis` | Diagnostic summary, all `findings` (`severity`, `title`, `detail`, `fix`, `metric`), and per-channel band response summaries (`include_curves: true` for 220-point ERB curves). |
| `get_room_analysis` | Room dimensions, speaker placements, acoustic clues, predicted room modes, and SBIR/placement findings. |
| `discover_hosts` | Scan the local network for Antinode playback hosts. |

---

## Resources & Prompts

**Resources** teach the agent how Antinode's UI and diagnostics work:
- `antinode://guide/overview` — Studio UI map (**Playback**, **Calibrate**, **Room**, **Algorithm**, **Setup**) and end-to-end workflow.
- `antinode://guide/calibration` — Mic setup, level check, sweep capture, design, and verification guidance.
- `antinode://guide/diagnostics` — How to interpret `get_snapshot`, `path_problems`, `conv_channels`, `fed`, and known reading traps.
- `antinode://guide/targets-and-layouts` — Live list of supported target curves and speaker layouts.

**Prompts** provide one-click workflows in MCP clients:
- `diagnose-system` — Check live status, snapshot, and routing, and report any issues in plain English.
- `review-measurement` — Inspect a saved measurement's findings and advise whether it is ready to design from.
- `guide-setup` — Check current setup state and walk you through the next step in the Studio UI.
