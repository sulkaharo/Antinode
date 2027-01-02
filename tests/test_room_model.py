"""Tests for the 2D room acoustic model, reflection matcher, masked 2D modal solver,
and /api/app/room endpoints."""
from __future__ import annotations

import math
import numpy as np
import pytest

from corrector import room_model as rm
from corrector import store as _store
from corrector import web_app as _web


def _synthetic_ir(fs: int, direct_ms: float, reflections: list[tuple[float, float]],
                  modal_hz: float | None = None) -> np.ndarray:
    """Create a clean impulse response with a direct peak, optional early reflections
    (delay_ms_after_direct, linear_amp), and an optional ringing bass mode."""
    n = int(fs * 0.5)
    ir = np.zeros(n, dtype=np.float64)
    d0 = int(round(direct_ms * 1e-3 * fs))
    ir[d0] = 1.0
    for dt_ms, amp in reflections:
        idx = d0 + int(round(dt_ms * 1e-3 * fs))
        if idx < n:
            ir[idx] += amp
    if modal_hz is not None:
        t = np.arange(n - d0) / fs
        ir[d0:] += 0.12 * np.exp(-t / 0.18) * np.sin(2.0 * math.pi * modal_hz * t)
    return ir


def test_resolve_speaker_set_automatic_layouts():
    sp21 = rm.resolve_speaker_set([0, 1, 2])
    assert [s["label"] for s in sp21] == ["FL", "FR", "SUB"]
    assert sp21[2]["role"] == "sub"

    sp51 = rm.resolve_speaker_set([0, 1, 2, 3, 4, 5])
    assert [s["label"] for s in sp51] == ["FL", "FR", "C", "LFE", "RL", "RR"]
    assert sp51[3]["role"] == "sub"

    # Mismatched 4.1 hardware strips must NEVER overwrite a 7-ch or 7.1 profile
    mismatched_41 = [
        {"out": 0, "name": "FL", "role": "main"},
        {"out": 1, "name": "FR", "role": "main"},
        {"out": 2, "name": "RL", "role": "main"},
        {"out": 3, "name": "RR", "role": "main"},
        {"out": 4, "name": "SUB", "role": "sub"},
    ]
    sp7 = rm.resolve_speaker_set(list(range(7)), hw_strips=mismatched_41)
    assert [s["label"] for s in sp7] == ["FL", "FR", "C", "RL", "RR", "SL", "SR"]

    sp71 = rm.resolve_speaker_set(list(range(8)), hw_strips=mismatched_41)
    assert [s["label"] for s in sp71] == ["FL", "FR", "C", "LFE", "RL", "RR", "SL", "SR"]
    assert sp71[3]["role"] == "sub"

    # Authoritative 8-strip hardware wiring (custom order: SUB on ch 4, C on ch 7)
    # must win for BOTH 8-ch and subset 7-ch profiles!
    custom_8ch = [
        {"out": 0, "name": "FL", "role": "main"},
        {"out": 1, "name": "FR", "role": "main"},
        {"out": 2, "name": "RL", "role": "main"},
        {"out": 3, "name": "RR", "role": "main"},
        {"out": 4, "name": "SUB", "role": "sub"},
        {"out": 5, "name": "SL", "role": "main"},
        {"out": 6, "name": "SR", "role": "main"},
        {"out": 7, "name": "C", "role": "main"},
    ]
    sp7_hw = rm.resolve_speaker_set(list(range(7)), hw_strips=custom_8ch)
    assert [s["label"] for s in sp7_hw] == ["FL", "FR", "RL", "RR", "SUB", "SL", "SR"]
    assert sp7_hw[4]["role"] == "sub"

    sp8_hw = rm.resolve_speaker_set(list(range(8)), hw_strips=custom_8ch)
    assert [s["label"] for s in sp8_hw] == ["FL", "FR", "RL", "RR", "SUB", "SL", "SR", "C"]
    assert sp8_hw[4]["role"] == "sub"


def test_first_reflection_wall_math_and_openings():
    room = rm.default_room(width_m=4.0, depth_m=5.0, ceiling_m=2.6)
    room["seat"] = {"x": 2.0, "y": 3.0, "height_m": 1.0}
    room["speakers"] = {"FL": {"x": 1.0, "y": 1.0, "height_m": 1.0}}
    speakers = [{"ch": 0, "label": "FL", "role": "main"}]

    refls = rm.trace_first_reflections(room, speakers)
    left_wall = [r for r in refls if r["kind"] == "wall" and r["wall_name"] == "Left wall"]
    assert len(left_wall) == 1
    # Mirror FL=(1,1) across x=0 -> (-1,1) to seat=(2,3): path = sqrt(3^2 + 2^2) = sqrt(13)
    # Direct = sqrt(1^2 + 2^2) = sqrt(5)
    expected_surplus = math.hypot(3.0, 2.0) - math.hypot(1.0, 2.0)
    assert abs(left_wall[0]["surplus_m"] - expected_surplus) < 0.01

    # Marking the left wall as open removes its reflection completely
    left_edge = left_wall[0]["edge"]
    room["walls"] = [{"edge": left_edge, "material": "open", "openings": []}]
    refls_open = rm.trace_first_reflections(room, speakers)
    assert not [r for r in refls_open if r["kind"] == "wall" and r["edge"] == left_edge]


def test_round_oven_convex_reflection_and_modal_cutout():
    room = rm.default_room(width_m=4.5, depth_m=5.5, ceiling_m=2.6)
    room["seat"] = {"x": 2.25, "y": 3.5, "height_m": 1.0}
    room["speakers"] = {"FL": {"x": 1.2, "y": 1.0, "height_m": 1.0}}
    # Place a large round masonry oven near the left side
    room["objects"] = [{
        "id": "oven1",
        "kind": "oven",
        "label": "Round Oven",
        "shape": "circle",
        "x": 0.9,
        "y": 2.3,
        "width_m": 1.0,
        "depth_m": 1.0,
        "height_m": 2.6,
        "floor_to_ceiling": True,
        "rotation_deg": 0.0,
        "role": "reflective",
    }]
    speakers = [{"ch": 0, "label": "FL", "role": "main"}]
    refls = rm.trace_first_reflections(room, speakers)
    oven_hits = [r for r in refls if r.get("object_id") == "oven1"]
    assert len(oven_hits) == 1
    assert oven_hits[0]["surplus_m"] > 0.05

    # 2D modal solver must cut out solid cells (-1.0) inside the floor-to-ceiling oven
    modes_empty = rm.solve_room_modes_2d(rm.default_room(4.5, 5.5, 2.6))
    modes_oven = rm.solve_room_modes_2d(room)
    assert len(modes_empty) >= 4
    assert len(modes_oven) >= 4
    # Fundamental axial mode of 5.5 m room is c/(2*5.5) ~= 31.2 Hz
    assert abs(modes_empty[0]["freq_hz"] - (rm.C_SOUND / (2.0 * 5.5))) < 2.5
    # Oven must produce cutout cells (-1.0) in the pressure grid
    assert any(v < 0 for v in modes_oven[0]["grid"]["values"])


def test_rug_damps_floor_reflection():
    room = rm.default_room(4.0, 5.0, 2.6)
    room["seat"] = {"x": 2.0, "y": 3.0, "height_m": 1.0}
    room["speakers"] = {"FL": {"x": 1.0, "y": 1.0, "height_m": 1.0}}
    speakers = [{"ch": 0, "label": "FL", "role": "main"}]

    bare = [r for r in rm.trace_first_reflections(room, speakers) if r["kind"] == "floor"]
    assert bare[0]["surface"] == "hard"

    # Put a rug covering the midpoint (1.5, 2.0)
    room["objects"] = [{
        "id": "rug1",
        "kind": "rug",
        "label": "Wool Rug",
        "shape": "rect",
        "x": 1.5,
        "y": 2.0,
        "width_m": 2.0,
        "depth_m": 2.0,
        "height_m": 0.02,
        "floor_to_ceiling": False,
        "rotation_deg": 0.0,
        "role": "absorptive",
    }]
    damped = [r for r in rm.trace_first_reflections(room, speakers) if r["kind"] == "floor"]
    assert damped[0]["surface"] == "absorptive"


def test_analyze_room_matches_measured_reflection_and_ranks_it():
    fs = 48000
    room = rm.default_room(4.0, 5.0, 2.6)
    room["seat"] = {"x": 2.0, "y": 3.0, "height_m": 1.0}
    room["speakers"] = {
        "FL": {"x": 1.0, "y": 1.0, "height_m": 1.0},
        "FR": {"x": 3.0, "y": 1.0, "height_m": 1.0},
    }
    speakers = [
        {"ch": 0, "label": "FL", "role": "main"},
        {"ch": 1, "label": "FR", "role": "main"},
    ]
    # Exact left-wall surplus for FL -> seat
    surplus_m = math.hypot(3.0, 2.0) - math.hypot(1.0, 2.0)
    delay_ms = surplus_m / rm.C_SOUND * 1e3

    ir_l = _synthetic_ir(fs, direct_ms=10.0, reflections=[(delay_ms, 0.45)], modal_hz=34.0)
    ir_r = _synthetic_ir(fs, direct_ms=10.0, reflections=[(delay_ms, 0.45)], modal_hz=34.0)
    positions = [{0: ir_l, 1: ir_r}]
    groups = [[0], [1]]
    arrivals = {0: int(0.010 * fs), 1: int(0.010 * fs)}

    res = rm.analyze_room(room, speakers, measurement=(positions, groups, arrivals, fs, None))
    assert res["has_measurement"] is True
    assert len(res["ellipses"]) >= 2
    matched_walls = [r for r in res["reflections"] if r["kind"] == "wall" and r["measured"] is not None]
    assert len(matched_walls) >= 1
    assert any(rec["category"] == "reflection" for rec in res["recommendations"])
    assert res["recommendations"][0]["rank"] == 1


def test_web_app_room_api_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    bridge = _web.AppBridge(initial_host="")

    # GET default room
    status, payload = _web.handle_api_get(bridge, "/api/app/room", {})
    assert status == 200
    assert "room" in payload
    assert len(payload["active_speakers"]) >= 2

    # POST updated room with a round oven & cm unit
    updated = dict(payload["room"])
    updated["ceiling_m"] = 2.75
    updated["objects"] = [{
        "id": "oven_test",
        "kind": "oven",
        "label": "Masonry Oven",
        "shape": "circle",
        "x": 0.85,
        "y": 2.2,
        "width_m": 0.95,
        "depth_m": 0.95,
        "height_m": 2.75,
        "floor_to_ceiling": True,
        "rotation_deg": 0.0,
        "role": "reflective",
    }]
    status2, payload2 = _web.handle_api_post(bridge, "/api/app/room", {"room": updated, "save": True})
    assert status2 == 200
    assert payload2["saved"] is True
    assert payload2["room"]["ceiling_m"] == 2.75
    assert len(payload2["room"]["objects"]) == 1

    # Verify persistence on disk
    persisted = _store.load_room()
    assert persisted is not None
    assert persisted["ceiling_m"] == 2.75
    assert persisted["objects"][0]["label"] == "Masonry Oven"


def test_measurement_revisions_and_before_after_comparison(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRECTOR_HOME", str(tmp_path))
    fs = 48000
    room = rm.default_room(4.0, 5.0, 2.6)
    room["seat"] = {"x": 2.0, "y": 3.0, "height_m": 1.0}
    room["speakers"] = {
        "FL": {"x": 1.0, "y": 1.0, "height_m": 1.0},
        "FR": {"x": 3.0, "y": 1.0, "height_m": 1.0},
    }
    _store.save_room(room)

    surplus_m = math.hypot(3.0, 2.0) - math.hypot(1.0, 2.0)
    delay_ms = surplus_m / rm.C_SOUND * 1e3
    groups = [[0], [1]]
    arrivals = {0: int(0.010 * fs), 1: int(0.010 * fs)}

    # v1 baseline: strong -6 dB reflection (amp 0.5) on left & right walls
    ir_v1 = _synthetic_ir(fs, direct_ms=10.0, reflections=[(delay_ms, 0.50)], modal_hz=34.0)
    _store.save_measurement("Living Room", [{0: ir_v1, 1: ir_v1}], groups, arrivals, fs)
    m1 = _store.measurement_meta("Living Room")
    assert m1["series"] == "Living Room"
    assert m1["version"] == 1

    # v2 after hanging panels: reflection drops to amp 0.16 (~-16 dB)
    sug_name, series, next_v = _store.next_revision_info("Living Room")
    assert (sug_name, series, next_v) == ("Living Room v2", "Living Room", 2)
    ir_v2 = _synthetic_ir(fs, direct_ms=10.0, reflections=[(delay_ms, 0.16)], modal_hz=34.0)
    _store.save_measurement(
        sug_name, [{0: ir_v2, 1: ir_v2}], groups, arrivals, fs,
        series=series, version=next_v, parent="Living Room", note="Added side panels",
    )

    revs = _store.series_revisions("Living Room v2")
    assert [r["version"] for r in revs] == [1, 2]
    assert revs[1]["parent"] == "Living Room"
    assert revs[1]["note"] == "Added side panels"

    # Compare v2 vs v1 through /api/app/room
    bridge = _web.AppBridge(initial_host="")
    status, payload = _web.handle_api_get(
        bridge,
        "/api/app/room",
        {"measurement": ["Living Room v2"], "compare": ["Living Room"]},
    )
    assert status == 200
    assert payload["compare_measurement"] == "Living Room"
    assert len(payload["revisions"]) == 2
    comp = payload["comparison"]
    assert comp["baseline_name"] == "Living Room"
    assert comp["improved_count"] >= 1 or comp["resolved_count"] >= 1
    assert comp["avg_reflection_delta_db"] is None or comp["avg_reflection_delta_db"] < 0


def test_drywall_and_open_walls_affect_bass_modes_and_advice():
    # Rigid concrete box vs. same room with right wall (edge 1) as lightweight drywall
    rigid = rm.default_room(4.5, 5.4, 2.6)
    modes_rigid = rm.solve_room_modes_2d(rigid)

    mixed = rm.default_room(4.5, 5.4, 2.6)
    mixed["walls"] = [{"edge": 1, "material": "drywall", "openings": []}]
    modes_mixed = rm.solve_room_modes_2d(mixed)

    assert len(modes_rigid) >= 3 and len(modes_mixed) >= 3
    # Robin impedance on the lightweight wall shifts modal frequencies and breaks L/R symmetry
    # Check that pressure on the rigid left wall (ix=0) exceeds pressure on the compliant right wall (ix=nx-1)
    # for the width mode (around ~38 Hz)
    g = modes_mixed[1]["grid"]
    arr = np.asarray(g["values"]).reshape(g["ny"], g["nx"])
    left_p = float(np.mean(arr[:, 0]))
    right_p = float(np.mean(arr[:, -1]))
    assert left_p > right_p

    # Recommendation should call out the lightweight partition wall for a flush-mount bass trap
    res = rm.analyze_room(mixed, [{"ch": 0, "label": "FL", "role": "main"}])
    bass_recs = [r for r in res["recommendations"] if r["category"] == "bass"]
    assert bass_recs and "lightweight" in bass_recs[0]["treatment"].lower()


