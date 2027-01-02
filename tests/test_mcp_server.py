"""End-to-end tests for Antinode's read-only MCP server (src/corrector/mcp_server.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

from corrector import mcp_server, remote, remote_agent, store, web_app


def _seed_store(tmp_path: Path, monkeypatch) -> None:
    """Populate a clean temp CORRECTOR_HOME with a real measurement and profile."""
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    fs = 48000
    ir = np.zeros(4096, dtype=np.float64)
    ir[100] = 0.8
    ir[220] = -0.15
    positions = [{0: ir, 1: ir * 0.95}]
    groups = [[0], [1]]
    arrivals = {0: 100, 1: 100}
    store.save_measurement("living_room", positions, groups, arrivals, fs, cal_path="", layout="2.0")

    prof_dir = tmp_path / "profiles" / "studio_2_0"
    prof_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "name": "studio_2_0",
        "layout": "2.0",
        "target": "harman",
        "fs": fs,
        "source": "living_room",
        "loudness": False,
        "loudness_ref": -20.0,
        "channels": {"0": {"delay_ms": 0.0, "trim_db": 0.0}, "1": {"delay_ms": 0.12, "trim_db": -0.4}},
        "ba": {
            "f": [float(x) for x in np.geomspace(20.0, 20000.0, 120)],
            "before": [0.0] * 120,
            "after": [0.2] * 120,
            "target": [0.0] * 120,
        },
    }
    (prof_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _rpc(srv: mcp_server.McpServer, method: str, params: dict | None = None, req_id: int = 1):
    msg: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return srv.handle_message(msg)


def _call_tool(srv: mcp_server.McpServer, name: str, arguments: dict | None = None) -> tuple[bool, dict | str]:
    resp = _rpc(srv, "tools/call", {"name": name, "arguments": arguments or {}}, req_id=42)
    assert "result" in resp, resp
    res = resp["result"]
    text = res["content"][0]["text"]
    if res.get("isError"):
        return True, text
    return False, json.loads(text)


def test_mcp_protocol_lifecycle_and_errors(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch)
    srv = mcp_server.McpServer(web_app.AppBridge(initial_host=""))

    # Initialize negotiates supported version
    init = _rpc(srv, "initialize", {"protocolVersion": "2024-11-05", "clientInfo": {"name": "test"}})
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["serverInfo"]["name"] == "antinode"
    assert "tools" in init["result"]["capabilities"]
    assert "resources" in init["result"]["capabilities"]
    assert "prompts" in init["result"]["capabilities"]
    assert init["result"]["instructions"]

    # Unknown future version falls back to default
    init2 = _rpc(srv, "initialize", {"protocolVersion": "2099-01-01"})
    assert init2["result"]["protocolVersion"] == mcp_server.DEFAULT_PROTOCOL_VERSION

    # Notification returns None
    assert srv.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    # Ping succeeds
    assert _rpc(srv, "ping")["result"] == {}

    # Batch with one request and one notification returns only the request reply
    batch = srv.handle_message([
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 7, "method": "ping"},
    ])
    assert isinstance(batch, list) and len(batch) == 1 and batch[0]["id"] == 7

    # Error handling
    assert _rpc(srv, "no/such/method")["error"]["code"] == -32601
    assert srv.handle_message({"bad": "msg"})["error"]["code"] == -32600
    assert _rpc(srv, "tools/call", {"name": "does_not_exist"})["error"]["code"] == -32602


def test_all_mcp_tools_are_strictly_read_only(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch)
    srv = mcp_server.McpServer(web_app.AppBridge(initial_host=""))

    tools = _rpc(srv, "tools/list")["result"]["tools"]
    assert len(tools) == 14
    for tool in tools:
        ann = tool["annotations"]
        assert ann["readOnlyHint"] is True, f"{tool['name']} must be read-only"
        assert ann["destructiveHint"] is False, f"{tool['name']} must be non-destructive"
        assert tool["inputSchema"]["type"] == "object"


def test_mcp_tools_end_to_end_against_real_store(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch)
    bridge = web_app.AppBridge(initial_host="")
    srv = mcp_server.McpServer(bridge)

    err, status = _call_tool(srv, "get_status")
    assert not err
    assert status["connected"] is True
    assert status["profile_count"] == 1
    assert status["measurement_count"] == 1

    err, routing = _call_tool(srv, "get_routing")
    assert not err
    assert "config" in routing and "devices" in routing

    err, snap = _call_tool(srv, "get_snapshot")
    assert not err
    assert snap["scope"] == "local_studio"

    # Injected snapshot_fn (appliance mode) is used verbatim
    srv_app = mcp_server.McpServer(bridge, snapshot_fn=lambda: {"plan": {"problems": []}, "engines": {}})
    err, app_snap = _call_tool(srv_app, "get_snapshot")
    assert not err and app_snap["plan"]["problems"] == []

    err, profs = _call_tool(srv, "list_profiles")
    assert not err and profs["count"] == 1 and profs["profiles"][0]["name"] == "studio_2_0"

    # Compact profile summary omits raw arrays by default
    err, psum = _call_tool(srv, "get_profile_summary", {"name": "studio_2_0"})
    assert not err
    assert psum["name"] == "studio_2_0"
    assert "before_after" not in psum
    assert "before" in psum["band_summary"]

    # Opt-in include_curves includes curves
    err, psum_full = _call_tool(srv, "get_profile_summary", {"name": "studio_2_0", "include_curves": True})
    assert not err and "before_after" in psum_full

    # Missing profile returns MCP isError=True rather than crashing
    err, msg = _call_tool(srv, "get_profile_summary", {"name": "nope"})
    assert err and "not found" in msg

    err, meas = _call_tool(srv, "list_measurements")
    assert not err and meas["count"] == 1 and meas["measurements"][0]["name"] == "living_room"

    err, diag = _call_tool(srv, "get_measurement_diagnosis", {"name": "living_room"})
    assert not err
    assert diag["name"] == "living_room"
    assert diag["fs"] == 48000
    assert len(diag["channel_bands"]) == 2
    assert "curves" not in diag

    err, diag_full = _call_tool(srv, "get_measurement_diagnosis", {"name": "living_room", "include_curves": True})
    assert not err and len(diag_full["curves"]) == 2

    err, room = _call_tool(srv, "get_room_analysis", {"measurement": "living_room"})
    assert not err
    assert "room" in room

    err, live = _call_tool(srv, "get_live_telemetry")
    assert not err
    assert "spectrum" not in live

    err, src_local = _call_tool(srv, "get_sources")
    assert not err and src_local["scope"] == "local_studio"

    srv_src = mcp_server.McpServer(bridge, sources_fn=lambda: {"playing": "HDMI", "sources": []})
    err, src_app = _call_tool(srv_src, "get_sources")
    assert not err and src_app["playing"] == "HDMI"

    err, bt = _call_tool(srv, "get_bluetooth")
    assert not err and "available" in bt

    err, msetup = _call_tool(srv, "get_measure_setup")
    assert not err and isinstance(msetup, dict)

    err, target = _call_tool(srv, "get_target_curve", {"name": "Harman"})
    assert not err and target["name"] == "Harman" and "bands" in target and "f" not in target

    err, target_full = _call_tool(srv, "get_target_curve", {"name": "Harman", "include_curve": True})
    assert not err and len(target_full["f"]) > 10

    err, target_err = _call_tool(srv, "get_target_curve", {"name": "NonexistentTarget"})
    assert err and "not found" in target_err


def test_mcp_resources_and_prompts(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch)
    srv = mcp_server.McpServer(web_app.AppBridge(initial_host=""))

    resources = _rpc(srv, "resources/list")["result"]["resources"]
    uris = [r["uri"] for r in resources]
    assert "antinode://guide/overview" in uris
    assert "antinode://guide/calibration" in uris
    assert "antinode://guide/diagnostics" in uris
    assert "antinode://guide/targets-and-layouts" in uris

    for uri in uris:
        read = _rpc(srv, "resources/read", {"uri": uri})["result"]["contents"]
        assert len(read) == 1 and read[0]["text"]
    tl = json.loads(_rpc(srv, "resources/read", {"uri": "antinode://guide/targets-and-layouts"})["result"]["contents"][0]["text"])
    assert "Harman" in tl["targets"] and "2.0" in tl["layouts"]

    assert _rpc(srv, "resources/read", {"uri": "antinode://nope"})["error"]["code"] == -32602

    prompts = _rpc(srv, "prompts/list")["result"]["prompts"]
    pnames = {p["name"] for p in prompts}
    assert {"diagnose-system", "review-measurement", "guide-setup"} <= pnames

    pget = _rpc(srv, "prompts/get", {"name": "review-measurement", "arguments": {"name": "living_room"}})
    assert "living_room" in pget["result"]["messages"][0]["content"]["text"]
    assert _rpc(srv, "prompts/get", {"name": "unknown-prompt"})["error"]["code"] == -32602


def _http_post_json(url: str, payload: dict | bytes) -> tuple[int, bytes]:
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=raw, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_mcp_streamable_http_on_web_app_and_remote(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch)

    # 1. Studio web_app HTTP server
    bridge = web_app.AppBridge(initial_host="")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web_app._make_handler(bridge))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}/mcp"
        code, body = _http_post_json(base, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert code == 200
        assert json.loads(body)["result"]["serverInfo"]["name"] == "antinode"

        # Notification returns 202 Accepted with empty body
        code, body = _http_post_json(base, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert code == 202 and body == b""

        # Malformed JSON returns 400 with JSON-RPC -32700
        code, body = _http_post_json(base, b"{not json")
        assert code == 400 and json.loads(body)["error"]["code"] == -32700

        # GET /mcp and DELETE /mcp return 405
        for meth in ("GET", "DELETE"):
            req = urllib.request.Request(base, method=meth)
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req, timeout=5)
            assert exc.value.code == 405
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. Appliance remote.Handler HTTP server + hello feature flag
    assert "mcp" in remote_agent.hello()["features"]
    remote._WEB_BRIDGE_BOX[0] = None
    remote._MCP_SERVER_BOX[0] = None
    rsrv = ThreadingHTTPServer(("127.0.0.1", 0), remote.Handler)
    rport = rsrv.server_address[1]
    rt = threading.Thread(target=rsrv.serve_forever, daemon=True)
    rt.start()
    try:
        rbase = f"http://127.0.0.1:{rport}/mcp"
        code, body = _http_post_json(rbase, {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_snapshot", "arguments": {}},
        })
        assert code == 200
        parsed = json.loads(body)
        snap = json.loads(parsed["result"]["content"][0]["text"])
        assert "playing" in snap and "engines" in snap and "plan" in snap
    finally:
        rsrv.shutdown()
        rsrv.server_close()
        remote._WEB_BRIDGE_BOX[0] = None
        remote._MCP_SERVER_BOX[0] = None


def test_mcp_cli_stdio_transport_end_to_end(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch)
    env = dict(os.environ)
    env["CORRECTOR_HOME"] = str(tmp_path)

    requests = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_status", "arguments": {}}}),
    ]) + "\n"

    proc = subprocess.run(
        [sys.executable, "-m", "corrector.cli", "mcp"],
        input=requests,
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 2
    r1 = json.loads(lines[0])
    r2 = json.loads(lines[1])
    assert r1["id"] == 1 and r1["result"]["serverInfo"]["name"] == "antinode"
    status = json.loads(r2["result"]["content"][0]["text"])
    assert r2["id"] == 2 and status["profile_count"] == 1 and status["measurement_count"] == 1
