"""Room acoustic model — 2D floor plan + heights + furniture/obstacles matched
against Antinode's impulse-response measurements to pinpoint the highest-impact
places for physical acoustic treatment.

Pure NumPy/SciPy module; never touches real-time audio or CamillaDSP.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from . import diagnose as _diag
from . import layouts as _lay
from . import psychoacoustics as _psy

C_SOUND = 343.0  # m/s

OBJECT_PRESETS: dict[str, dict[str, Any]] = {
    "sofa": {
        "label": "Sofa",
        "shape": "rect",
        "width_m": 2.20,
        "depth_m": 0.95,
        "height_m": 0.85,
        "floor_to_ceiling": False,
        "role": "absorptive",
    },
    "armchair": {
        "label": "Armchair",
        "shape": "rect",
        "width_m": 0.95,
        "depth_m": 0.90,
        "height_m": 0.85,
        "floor_to_ceiling": False,
        "role": "absorptive",
    },
    "rug": {
        "label": "Rug / Carpet",
        "shape": "rect",
        "width_m": 2.40,
        "depth_m": 1.70,
        "height_m": 0.02,
        "floor_to_ceiling": False,
        "role": "absorptive",
    },
    "table": {
        "label": "Coffee Table",
        "shape": "rect",
        "width_m": 1.20,
        "depth_m": 0.65,
        "height_m": 0.45,
        "floor_to_ceiling": False,
        "role": "reflective",
    },
    "console": {
        "label": "TV / Media Console",
        "shape": "rect",
        "width_m": 1.80,
        "depth_m": 0.45,
        "height_m": 0.55,
        "floor_to_ceiling": False,
        "role": "reflective",
    },
    "bookshelf": {
        "label": "Bookshelf",
        "shape": "rect",
        "width_m": 1.60,
        "depth_m": 0.35,
        "height_m": 2.00,
        "floor_to_ceiling": False,
        "role": "diffusive",
    },
    "dining_table": {
        "label": "Dining Table / Desk",
        "shape": "rect",
        "width_m": 1.80,
        "depth_m": 0.90,
        "height_m": 0.75,
        "floor_to_ceiling": False,
        "role": "reflective",
    },
    "fireplace": {
        "label": "Fireplace / Column",
        "shape": "circle",
        "width_m": 0.95,
        "depth_m": 0.95,
        "height_m": 2.60,
        "floor_to_ceiling": True,
        "role": "reflective",
    },
    "box": {
        "label": "Custom Box",
        "shape": "rect",
        "width_m": 1.00,
        "depth_m": 0.60,
        "height_m": 0.90,
        "floor_to_ceiling": False,
        "role": "reflective",
    },
    "cylinder": {
        "label": "Custom Cylinder",
        "shape": "circle",
        "width_m": 0.80,
        "depth_m": 0.80,
        "height_m": 1.20,
        "floor_to_ceiling": False,
        "role": "reflective",
    },
}


# ---- room schema & defaults -------------------------------------------------

def default_room(width_m: float = 4.50, depth_m: float = 5.40,
                 ceiling_m: float = 2.60) -> dict[str, Any]:
    """Sensible starting rectangular room so the user never faces a blank canvas."""
    w = max(1.5, float(width_m))
    d = max(1.5, float(depth_m))
    h = max(1.8, float(ceiling_m))
    return {
        "unit": "cm",
        "ceiling_m": round(h, 3),
        "ear_height_m": 0.95,
        "speaker_height_m": 0.95,
        "polygon": [
            [0.0, 0.0],
            [round(w, 3), 0.0],
            [round(w, 3), round(d, 3)],
            [0.0, round(d, 3)],
        ],
        "walls": [],
        "seat": {"x": round(w * 0.5, 3), "y": round(d * 0.62, 3), "height_m": 0.95},
        "speakers": {},
        "objects": [],
    }


def _poly_signed_area(poly: list[list[float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _poly_bounds(poly: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def normalize_room(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize a room dict into canonical metres."""
    base = default_room()
    if not isinstance(raw, dict):
        return base

    unit = str(raw.get("unit") or "cm").lower()
    if unit not in ("cm", "in"):
        unit = "cm"

    ceiling_m = float(raw.get("ceiling_m", base["ceiling_m"]) or base["ceiling_m"])
    ceiling_m = max(1.8, min(10.0, ceiling_m))
    ear_h = max(0.3, min(ceiling_m - 0.1, float(raw.get("ear_height_m", 0.95) or 0.95)))
    spk_h = max(0.1, min(ceiling_m - 0.1, float(raw.get("speaker_height_m", 0.95) or 0.95)))

    poly_raw = raw.get("polygon")
    poly: list[list[float]] = []
    if isinstance(poly_raw, list) and len(poly_raw) >= 3:
        for pt in poly_raw:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                poly.append([round(float(pt[0]), 4), round(float(pt[1]), 4)])
    if len(poly) < 3 or abs(_poly_signed_area(poly)) < 0.5:
        poly = base["polygon"]

    # Ensure consistent winding (positive signed area in SVG screen coords where +y is down
    # means clockwise visually; inward normal is (-dy, dx)/len).
    if _poly_signed_area(poly) < 0:
        poly = list(reversed(poly))

    n_edges = len(poly)
    walls_out: list[dict[str, Any]] = []
    walls_raw = raw.get("walls")
    if isinstance(walls_raw, list):
        by_edge: dict[int, dict[str, Any]] = {}
        for w in walls_raw:
            if not isinstance(w, dict):
                continue
            ei = int(w.get("edge", -1))
            if not (0 <= ei < n_edges):
                continue
            mat = str(w.get("material") or "hard").lower()
            if mat not in ("hard", "drywall", "window", "open", "absorptive"):
                mat = "hard"
            openings = []
            for op in (w.get("openings") or []):
                if not isinstance(op, dict):
                    continue
                otype = str(op.get("type") or "window").lower()
                if otype not in ("window", "door", "open"):
                    otype = "window"
                openings.append({
                    "id": str(op.get("id") or f"op_{ei}_{len(openings)}"),
                    "type": otype,
                    "offset_m": max(0.0, round(float(op.get("offset_m", 0.5) or 0.0), 4)),
                    "width_m": max(0.2, round(float(op.get("width_m", 1.2) or 1.0), 4)),
                })
            by_edge[ei] = {"edge": ei, "material": mat, "openings": openings}
        walls_out = [by_edge[k] for k in sorted(by_edge)]

    x0, y0, x1, y1 = _poly_bounds(poly)
    seat_raw = raw.get("seat") if isinstance(raw.get("seat"), dict) else {}
    seat = {
        "x": round(float(seat_raw.get("x", (x0 + x1) * 0.5)), 4),
        "y": round(float(seat_raw.get("y", y0 + (y1 - y0) * 0.62)), 4),
        "height_m": round(max(0.3, min(ceiling_m - 0.1, float(seat_raw.get("height_m", ear_h) or ear_h))), 3),
    }

    speakers_out: dict[str, dict[str, Any]] = {}
    spk_raw = raw.get("speakers")
    if isinstance(spk_raw, dict):
        for lbl, sp in spk_raw.items():
            if not isinstance(sp, dict):
                continue
            key = str(lbl).strip().upper()
            if not key:
                continue
            h_def = 0.35 if key in ("SUB", "LFE", "SUB1", "SUB2") else spk_h
            speakers_out[key] = {
                "x": round(float(sp.get("x", (x0 + x1) * 0.5)), 4),
                "y": round(float(sp.get("y", y0 + 0.6)), 4),
                "height_m": round(max(0.05, min(ceiling_m - 0.05, float(sp.get("height_m", h_def) or h_def))), 3),
            }

    objects_out: list[dict[str, Any]] = []
    obj_raw = raw.get("objects")
    if isinstance(obj_raw, list):
        for idx, ob in enumerate(obj_raw):
            if not isinstance(ob, dict):
                continue
            kind = str(ob.get("kind") or "box").lower()
            preset = OBJECT_PRESETS.get(kind, OBJECT_PRESETS["box"])
            shape = str(ob.get("shape") or preset["shape"]).lower()
            if shape not in ("rect", "circle"):
                shape = "rect"
            role = str(ob.get("role") or preset["role"]).lower()
            if role not in ("reflective", "absorptive", "diffusive"):
                role = "reflective"
            ftc = bool(ob.get("floor_to_ceiling", preset["floor_to_ceiling"]))
            w_m = max(0.10, round(float(ob.get("width_m", preset["width_m"]) or preset["width_m"]), 4))
            d_m = w_m if shape == "circle" else max(0.10, round(float(ob.get("depth_m", preset["depth_m"]) or preset["depth_m"]), 4))
            h_m = ceiling_m if ftc else max(0.01, min(ceiling_m, round(float(ob.get("height_m", preset["height_m"]) or preset["height_m"]), 4)))
            objects_out.append({
                "id": str(ob.get("id") or f"obj_{idx + 1}"),
                "kind": kind,
                "label": str(ob.get("label") or preset["label"]),
                "shape": shape,
                "x": round(float(ob.get("x", (x0 + x1) * 0.5)), 4),
                "y": round(float(ob.get("y", (y0 + y1) * 0.5)), 4),
                "width_m": w_m,
                "depth_m": d_m,
                "height_m": h_m,
                "floor_to_ceiling": ftc,
                "rotation_deg": round(float(ob.get("rotation_deg", 0.0) or 0.0) % 360.0, 1),
                "role": role,
            })

    return {
        "unit": unit,
        "ceiling_m": round(ceiling_m, 3),
        "ear_height_m": round(ear_h, 3),
        "speaker_height_m": round(spk_h, 3),
        "polygon": poly,
        "walls": walls_out,
        "seat": seat,
        "speakers": speakers_out,
        "objects": objects_out,
    }


# ---- speaker set resolution & default placement -----------------------------

def resolve_speaker_set(
    channels: list[int],
    hw_strips: list[dict[str, Any]] | None = None,
    layout_key: str | None = None,
) -> list[dict[str, Any]]:
    """Map channel indices to canonical speaker labels via layouts.resolve_channels."""
    return _lay.resolve_channels(channels, layout_key=layout_key, strips=hw_strips)


def default_speaker_position(
    label: str,
    role: str,
    poly: list[list[float]],
    seat: dict[str, Any],
    speaker_height_m: float = 0.95,
    measured_dist_m: float | None = None,
) -> dict[str, Any]:
    """Place an unplaced speaker sensibly inside the room, using measured distance if available."""
    x0, y0, x1, y1 = _poly_bounds(poly)
    w = max(1.0, x1 - x0)
    d = max(1.0, y1 - y0)
    sx = float(seat.get("x", x0 + w * 0.5))
    sy = float(seat.get("y", y0 + d * 0.62))

    # Angles in degrees from straight ahead (0 = toward front wall -y, + = right +x)
    angle_map = {
        "FL": -28.0, "L": -28.0,
        "FR": 28.0, "R": 28.0,
        "C": 0.0, "FC": 0.0,
        "SUB": -48.0, "LFE": -48.0,
        "RL": -115.0, "BL": -115.0, "SL": -95.0,
        "RR": 115.0, "BR": 115.0, "SR": 95.0,
    }
    lbl = label.upper()
    ang_deg = angle_map.get(lbl, 0.0)
    ang = math.radians(ang_deg)

    if measured_dist_m is not None and 0.4 <= measured_dist_m <= max(w, d) * 1.4:
        r = float(measured_dist_m)
    else:
        r = min(w, d) * (0.45 if role != "sub" else 0.55)

    px = sx + r * math.sin(ang)
    py = sy - r * math.cos(ang)
    margin = 0.35
    px = max(x0 + margin, min(x1 - margin, px))
    py = max(y0 + margin, min(y1 - margin, py))
    h = 0.35 if role == "sub" else speaker_height_m
    return {"x": round(px, 3), "y": round(py, 3), "height_m": round(h, 3)}


# ---- 2D geometry primitives -------------------------------------------------

def point_in_polygon(x: float, y: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) + 1e-15) + xi):
            inside = not inside
        j = i
    return inside


def _point_in_object_2d(x: float, y: float, obj: dict[str, Any]) -> bool:
    ox, oy = float(obj["x"]), float(obj["y"])
    if obj["shape"] == "circle":
        r = float(obj["width_m"]) * 0.5
        return (x - ox) ** 2 + (y - oy) ** 2 <= r * r
    # Rotated rectangle
    ang = -math.radians(float(obj.get("rotation_deg", 0.0)))
    dx, dy = x - ox, y - oy
    lx = dx * math.cos(ang) - dy * math.sin(ang)
    ly = dx * math.sin(ang) + dy * math.cos(ang)
    return abs(lx) <= float(obj["width_m"]) * 0.5 and abs(ly) <= float(obj["depth_m"]) * 0.5


def _edge_geom(poly: list[list[float]], i: int) -> tuple[np.ndarray, np.ndarray, float, np.ndarray, np.ndarray]:
    """Return (a, b, length, tangent, inward_normal) for edge i."""
    a = np.asarray(poly[i], dtype=float)
    b = np.asarray(poly[(i + 1) % len(poly)], dtype=float)
    v = b - a
    length = float(np.linalg.norm(v))
    if length < 1e-9:
        return a, b, 0.0, np.array([1.0, 0.0]), np.array([0.0, 1.0])
    t = v / length
    # With positive signed area in +y-down coordinates, (-ty, tx) points inward.
    n = np.array([-t[1], t[0]])
    return a, b, length, t, n


def _wall_name(poly: list[list[float]], edge_idx: int) -> str:
    """Human-readable wall name based on inward normal direction."""
    a, b, length, _t, n = _edge_geom(poly, edge_idx)
    nx, ny = float(n[0]), float(n[1])
    if abs(ny) >= abs(nx):
        return "Front wall" if ny > 0 else "Back wall"
    return "Left wall" if nx > 0 else "Right wall"


def _seg_intersect(p1: np.ndarray, p2: np.ndarray, q1: np.ndarray, q2: np.ndarray) -> tuple[float, float, np.ndarray] | None:
    """Intersection of segments p1->p2 and q1->q2. Returns (t_p, t_q, point) or None."""
    r = p2 - p1
    s = q2 - q1
    denom = r[0] * s[1] - r[1] * s[0]
    if abs(denom) < 1e-12:
        return None
    qp = q1 - p1
    t = (qp[0] * s[1] - qp[1] * s[0]) / denom
    u = (qp[0] * r[1] - qp[1] * r[0]) / denom
    if 1e-4 < t < 1.0 - 1e-4 and 0.0 <= u <= 1.0:
        return float(t), float(u), p1 + t * r
    return None


def _ray_hits_circle_obstacle(p1: np.ndarray, p2: np.ndarray, cx: float, cy: float, r: float) -> bool:
    """True if segment p1->p2 passes strictly through circle (cx, cy, r)."""
    d = p2 - p1
    L2 = float(np.dot(d, d))
    if L2 < 1e-12:
        return False
    t = float(np.dot(np.array([cx, cy]) - p1, d)) / L2
    if not (0.02 < t < 0.98):
        return False
    closest = p1 + t * d
    dist2 = float((closest[0] - cx) ** 2 + (closest[1] - cy) ** 2)
    return dist2 < (r * 0.95) ** 2


def _surface_state_at_wall_hit(
    wall_meta: dict[str, Any] | None,
    hit_dist_along_m: float,
    hit_xy: np.ndarray,
    objects: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return (surface_kind, note) at a wall hit point:
    surface_kind in ('hard', 'window', 'door', 'open', 'absorptive', 'diffusive')."""
    if wall_meta:
        mat = str(wall_meta.get("material") or "hard")
        if mat == "open":
            return "open", "Open wall (no reflection)"
        for op in (wall_meta.get("openings") or []):
            off = float(op.get("offset_m", 0.0))
            w = float(op.get("width_m", 0.0))
            if off <= hit_dist_along_m <= off + w:
                otype = str(op.get("type") or "window")
                if otype == "open":
                    return "open", "Open archway (sound passes through)"
                if otype == "window":
                    return "window", "Hits window — use heavy pleated curtain or freestanding panel"
                if otype == "door":
                    return "door", "Hits doorway — use movable absorber or treat opposing wall"
        if mat == "window":
            return "window", "Glass wall — use heavy pleated curtain or freestanding panel"
        if mat == "absorptive":
            return "absorptive", "Already treated/soft wall"

    # Check if a tall object sits directly against this hit point (within 30 cm)
    hx, hy = float(hit_xy[0]), float(hit_xy[1])
    for ob in objects:
        if float(ob.get("height_m", 0.0)) < 0.6:
            continue
        ox, oy = float(ob["x"]), float(ob["y"])
        rad = max(float(ob["width_m"]), float(ob["depth_m"])) * 0.5 + 0.25
        if math.hypot(hx - ox, hy - oy) <= rad:
            role = str(ob.get("role") or "reflective")
            if role == "diffusive":
                return "diffusive", f"Partially diffused by {ob.get('label', 'bookshelf')}"
            if role == "absorptive":
                return "absorptive", f"Partially damped by {ob.get('label', 'furniture')}"
    return "hard", ""


# ---- reflection tracing (walls, ceiling/floor, objects) ---------------------

def _cylinder_reflection_point(
    s_xy: np.ndarray, l_xy: np.ndarray, cx: float, cy: float, r: float
) -> tuple[np.ndarray, float] | None:
    """Find the specular reflection point on a circle (cx, cy, r) facing both S and L.
    Minimizes |S->P| + |P->L| on the circle perimeter and verifies outward normal faces S & L."""
    c = np.array([cx, cy], dtype=float)
    if np.linalg.norm(s_xy - c) <= r + 0.05 or np.linalg.norm(l_xy - c) <= r + 0.05:
        return None
    # Coarse search on 72 angles + local refinement
    angles = np.linspace(0.0, 2.0 * math.pi, 72, endpoint=False)
    best_ang = None
    best_len = 1e9
    for ang in angles:
        n = np.array([math.cos(ang), math.sin(ang)])
        p = c + r * n
        vs = s_xy - p
        vl = l_xy - p
        if np.dot(vs, n) <= 0.05 or np.dot(vl, n) <= 0.05:
            continue
        path = float(np.linalg.norm(vs) + np.linalg.norm(vl))
        if path < best_len:
            best_len = path
            best_ang = float(ang)
    if best_ang is None:
        return None
    # Fine refinement around best_ang
    lo = best_ang - 2.0 * math.pi / 72.0
    hi = best_ang + 2.0 * math.pi / 72.0
    for ang in np.linspace(lo, hi, 41):
        n = np.array([math.cos(ang), math.sin(ang)])
        p = c + r * n
        vs = s_xy - p
        vl = l_xy - p
        if np.dot(vs, n) <= 0.02 or np.dot(vl, n) <= 0.02:
            continue
        path = float(np.linalg.norm(vs) + np.linalg.norm(vl))
        if path < best_len:
            best_len = path
            best_ang = float(ang)
    n = np.array([math.cos(best_ang), math.sin(best_ang)])
    p = c + r * n
    # Verify rough specular equality (angle of incidence ~= angle of reflection)
    vs = s_xy - p
    vl = l_xy - p
    us = vs / (np.linalg.norm(vs) + 1e-12)
    ul = vl / (np.linalg.norm(vl) + 1e-12)
    if abs(float(np.dot(us, n)) - float(np.dot(ul, n))) > 0.25:
        return None
    return p, best_len


def trace_first_reflections(
    room: dict[str, Any],
    active_speakers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute 1st-order reflections for all active main speakers across walls,
    ceiling, floor, and hard/reflective objects (including round ovens and tables)."""
    poly = room["polygon"]
    ceiling_m = float(room["ceiling_m"])
    seat = room["seat"]
    l_xy = np.array([float(seat["x"]), float(seat["y"])], dtype=float)
    l_z = float(seat.get("height_m", room.get("ear_height_m", 0.95)))
    objects = room.get("objects") or []
    walls_by_edge = {int(w["edge"]): w for w in (room.get("walls") or []) if "edge" in w}

    tall_cyls = [
        ob for ob in objects
        if ob["shape"] == "circle" and ob["role"] == "reflective" and float(ob["height_m"]) >= min(l_z, 0.8)
    ]

    results: list[dict[str, Any]] = []
    for spk_info in active_speakers:
        if spk_info.get("role") == "sub":
            continue  # subwoofers are modal/SBIR, not high-freq specular reflections
        lbl = spk_info["label"]
        ch = int(spk_info["ch"])
        sp = room["speakers"].get(lbl)
        if not sp:
            continue
        s_xy = np.array([float(sp["x"]), float(sp["y"])], dtype=float)
        s_z = float(sp.get("height_m", room.get("speaker_height_m", 0.95)))
        direct_3d = float(math.hypot(np.linalg.norm(l_xy - s_xy), l_z - s_z))
        if direct_3d < 0.2:
            continue

        # 1. Wall image-source reflections
        for ei in range(len(poly)):
            a, b, length, t_hat, n_hat = _edge_geom(poly, ei)
            if length < 0.15:
                continue
            d_s = float(np.dot(s_xy - a, n_hat))
            d_l = float(np.dot(l_xy - a, n_hat))
            if d_s <= 0.02 or d_l <= 0.02:
                continue
            s_img = s_xy - 2.0 * d_s * n_hat
            hit = _seg_intersect(s_img, l_xy, a, b)
            if hit is None:
                continue
            _tp, u, hit_xy = hit
            # Check if a tall cylindrical obstacle blocks the bounce path
            blocked = any(
                _ray_hits_circle_obstacle(s_xy, hit_xy, float(c["x"]), float(c["y"]), float(c["width_m"]) * 0.5)
                or _ray_hits_circle_obstacle(hit_xy, l_xy, float(c["x"]), float(c["y"]), float(c["width_m"]) * 0.5)
                for c in tall_cyls
            )
            if blocked:
                continue
            dist_along = u * length
            surf_kind, note = _surface_state_at_wall_hit(walls_by_edge.get(ei), dist_along, hit_xy, objects)
            if surf_kind == "open":
                continue
            path_2d = float(np.linalg.norm(hit_xy - s_xy) + np.linalg.norm(l_xy - hit_xy))
            path_3d = float(math.hypot(path_2d, l_z - s_z))
            surplus = path_3d - direct_3d
            if surplus < 0.05:
                continue
            results.append({
                "kind": "wall",
                "ch": ch,
                "speaker": lbl,
                "edge": ei,
                "wall_name": _wall_name(poly, ei),
                "offset_m": round(dist_along, 3),
                "wall_len_m": round(length, 3),
                "hit": [round(float(hit_xy[0]), 3), round(float(hit_xy[1]), 3)],
                "surface": surf_kind,
                "note": note,
                "surplus_m": round(surplus, 3),
                "delay_ms": round(surplus / C_SOUND * 1e3, 2),
                "direct_m": round(direct_3d, 3),
            })

        # 2. Ceiling reflection
        d_s_c = ceiling_m - s_z
        d_l_c = ceiling_m - l_z
        if d_s_c > 0.1 and d_l_c > 0.1:
            t_c = d_s_c / (d_s_c + d_l_c)
            hit_c = s_xy + t_c * (l_xy - s_xy)
            path_c = float(math.hypot(np.linalg.norm(l_xy - s_xy), d_s_c + d_l_c))
            surplus_c = path_c - direct_3d
            results.append({
                "kind": "ceiling",
                "ch": ch,
                "speaker": lbl,
                "edge": -1,
                "wall_name": "Ceiling",
                "offset_m": 0.0,
                "wall_len_m": 0.0,
                "hit": [round(float(hit_c[0]), 3), round(float(hit_c[1]), 3)],
                "surface": "hard",
                "note": "",
                "surplus_m": round(surplus_c, 3),
                "delay_ms": round(surplus_c / C_SOUND * 1e3, 2),
                "direct_m": round(direct_3d, 3),
            })

        # 3. Floor / coffee-table reflection
        if s_z > 0.1 and l_z > 0.1:
            t_f = s_z / (s_z + l_z)
            hit_f = s_xy + t_f * (l_xy - s_xy)
            # Check if a coffee table sits at the bounce point
            table_hit = next(
                (ob for ob in objects
                 if ob["role"] == "reflective" and 0.15 <= float(ob["height_m"]) < min(s_z, l_z)
                 and _point_in_object_2d(float(hit_f[0]), float(hit_f[1]), ob)),
                None,
            )
            if table_hit is not None:
                tz = float(table_hit["height_m"])
                path_t = float(math.hypot(np.linalg.norm(l_xy - s_xy), (s_z - tz) + (l_z - tz)))
                surplus_t = path_t - direct_3d
                results.append({
                    "kind": "object",
                    "object_id": table_hit["id"],
                    "ch": ch,
                    "speaker": lbl,
                    "edge": -1,
                    "wall_name": table_hit["label"],
                    "offset_m": 0.0,
                    "wall_len_m": 0.0,
                    "hit": [round(float(hit_f[0]), 3), round(float(hit_f[1]), 3)],
                    "surface": "hard",
                    "note": f"Specular bounce off {table_hit['label']} top",
                    "surplus_m": round(surplus_t, 3),
                    "delay_ms": round(surplus_t / C_SOUND * 1e3, 2),
                    "direct_m": round(direct_3d, 3),
                })
            else:
                on_rug = any(
                    ob["role"] == "absorptive" and float(ob["height_m"]) <= 0.10
                    and _point_in_object_2d(float(hit_f[0]), float(hit_f[1]), ob)
                    for ob in objects
                )
                path_f = float(math.hypot(np.linalg.norm(l_xy - s_xy), s_z + l_z))
                surplus_f = path_f - direct_3d
                results.append({
                    "kind": "floor",
                    "ch": ch,
                    "speaker": lbl,
                    "edge": -1,
                    "wall_name": "Floor",
                    "offset_m": 0.0,
                    "wall_len_m": 0.0,
                    "hit": [round(float(hit_f[0]), 3), round(float(hit_f[1]), 3)],
                    "surface": "absorptive" if on_rug else "hard",
                    "note": "Damped by rug" if on_rug else "Bare floor bounce",
                    "surplus_m": round(surplus_f, 3),
                    "delay_ms": round(surplus_f / C_SOUND * 1e3, 2),
                    "direct_m": round(direct_3d, 3),
                })

        # 4. Tall cylindrical reflective objects (e.g., round masonry oven / column)
        for ob in tall_cyls:
            res = _cylinder_reflection_point(s_xy, l_xy, float(ob["x"]), float(ob["y"]), float(ob["width_m"]) * 0.5)
            if res is None:
                continue
            hit_o, path_2d = res
            path_3d = float(math.hypot(path_2d, l_z - s_z))
            surplus_o = path_3d - direct_3d
            if surplus_o < 0.05 or surplus_o > 8.0:
                continue
            results.append({
                "kind": "object",
                "object_id": ob["id"],
                "ch": ch,
                "speaker": lbl,
                "edge": -1,
                "wall_name": ob["label"],
                "offset_m": 0.0,
                "wall_len_m": 0.0,
                "hit": [round(float(hit_o[0]), 3), round(float(hit_o[1]), 3)],
                "surface": "hard",
                "note": f"Convex bounce off {ob['label']} (scatters more than a flat wall)",
                "surplus_m": round(surplus_o, 3),
                "delay_ms": round(surplus_o / C_SOUND * 1e3, 2),
                "direct_m": round(direct_3d, 3),
            })

    return results


# ---- 2D masked Helmholtz eigenmode solver -----------------------------------

def solve_room_modes_2d(
    room: dict[str, Any],
    max_freq_hz: float = 220.0,
    n_modes: int = 12,
) -> list[dict[str, Any]]:
    """Compute 2D horizontal acoustic eigenmodes of an arbitrary room polygon
    with Neumann (rigid) boundaries, excluding floor-to-ceiling reflective objects
    (like a round masonry oven or chimney column) from the air domain."""
    poly = room["polygon"]
    objects = room.get("objects") or []
    x0, y0, x1, y1 = _poly_bounds(poly)
    w = max(0.5, x1 - x0)
    d = max(0.5, y1 - y0)

    # Choose grid spacing so total active cells stay <= ~450 (fast: <25 ms)
    dx = max(0.16, math.sqrt((w * d) / 420.0))
    nx = max(4, min(32, int(round(w / dx))))
    ny = max(4, min(32, int(round(d / dx))))
    hx = w / nx
    hy = d / ny

    solids = [
        ob for ob in objects
        if ob.get("role") == "reflective"
        and (ob.get("floor_to_ceiling") or float(ob.get("height_m", 0.0)) >= float(room["ceiling_m"]) * 0.75)
    ]

    # Cell centers
    grid_idx = np.full((ny, nx), -1, dtype=int)
    active_cells: list[tuple[int, int]] = []
    for iy in range(ny):
        cy = y0 + (iy + 0.5) * hy
        for ix in range(nx):
            cx = x0 + (ix + 0.5) * hx
            if not point_in_polygon(cx, cy, poly):
                continue
            if any(_point_in_object_2d(cx, cy, ob) for ob in solids):
                continue
            grid_idx[iy, ix] = len(active_cells)
            active_cells.append((iy, ix))

    n_air = len(active_cells)
    if n_air < 9:
        return []

    # Map boundary faces to polygon edges for Robin impedance (wall stiffness):
    #   hard/concrete/window -> alpha = 0.0 (rigid Neumann, full pressure antinode)
    #   drywall/lightweight  -> alpha = 0.28 m^-1 (compliant partition, partial pressure relief)
    #   open wall / archway  -> alpha = 1.20 m^-1 (pressure relieves into adjacent room)
    walls_by_edge = {int(w["edge"]): w for w in (room.get("walls") or []) if "edge" in w}
    edge_geoms = [_edge_geom(poly, ei) for ei in range(len(poly))]

    def _boundary_alpha(fx: float, fy: float) -> float:
        best_ei = -1
        best_d = 1e9
        best_proj = 0.0
        for ei, (a, _b, length, t_hat, _n_hat) in enumerate(edge_geoms):
            if length < 1e-6:
                continue
            proj = max(0.0, min(length, float((fx - a[0]) * t_hat[0] + (fy - a[1]) * t_hat[1])))
            px = a[0] + proj * t_hat[0]
            py = a[1] + proj * t_hat[1]
            d2 = (fx - px) ** 2 + (fy - py) ** 2
            if d2 < best_d:
                best_d = d2
                best_ei = ei
                best_proj = proj
        if best_ei < 0:
            return 0.0
        wmeta = walls_by_edge.get(best_ei)
        if not wmeta:
            return 0.0
        mat = str(wmeta.get("material") or "hard")
        if mat == "open":
            return 1.20
        for op in (wmeta.get("openings") or []):
            if str(op.get("type") or "") == "open":
                off = float(op.get("offset_m", 0.0))
                ow = float(op.get("width_m", 0.0))
                if off <= best_proj <= off + ow:
                    return 1.20
        if mat == "drywall":
            return 0.28
        return 0.0

    # Build symmetric negative Laplacian (-∇² u = λ u) on active air cells with
    # Robin impedance boundaries (∂u/∂n + α u = 0) on room walls and rigid Neumann
    # boundaries on interior solid obstacles (columns/fireplaces).
    inv_hx2 = 1.0 / (hx * hx)
    inv_hy2 = 1.0 / (hy * hy)
    A = np.zeros((n_air, n_air), dtype=np.float64)
    for k, (iy, ix) in enumerate(active_cells):
        cx = x0 + (ix + 0.5) * hx
        cy = y0 + (iy + 0.5) * hy
        diag = 0.0
        for diy, dix, weight, step in (
            (-1, 0, inv_hy2, hy),
            (1, 0, inv_hy2, hy),
            (0, -1, inv_hx2, hx),
            (0, 1, inv_hx2, hx),
        ):
            jy, jx = iy + diy, ix + dix
            if 0 <= jy < ny and 0 <= jx < nx and grid_idx[jy, jx] >= 0:
                nb = grid_idx[jy, jx]
                A[k, nb] = -weight
                diag += weight
            else:
                # Neighbor is outside polygon or inside a solid obstacle.
                # Only apply wall admittance on outer room walls (not interior solids).
                nx_pt = cx + dix * step
                ny_pt = cy + diy * step
                if not point_in_polygon(nx_pt, ny_pt, poly):
                    fx = cx + 0.5 * dix * step
                    fy = cy + 0.5 * diy * step
                    alpha = _boundary_alpha(fx, fy)
                    if alpha > 0.0:
                        diag += alpha / step
        A[k, k] = diag

    # Dense symmetric eigh on <= ~450 cells is ~10-20 ms and 100% deterministic.
    evals, evecs = np.linalg.eigh(A)
    modes: list[dict[str, Any]] = []
    seat = room["seat"]
    s_ix = min(nx - 1, max(0, int((float(seat["x"]) - x0) / hx)))
    s_iy = min(ny - 1, max(0, int((float(seat["y"]) - y0) / hy)))
    seat_cell = grid_idx[s_iy, s_ix]

    for m_idx in range(1, min(len(evals), n_modes + 4)):
        lam = float(evals[m_idx])
        if lam <= 1e-6:
            continue
        freq = (C_SOUND / (2.0 * math.pi)) * math.sqrt(lam)
        if freq < 18.0 or freq > max_freq_hz:
            continue
        vec = np.abs(evecs[:, m_idx])
        vmax = float(np.max(vec)) or 1.0
        vec_norm = vec / vmax

        # Fill flat (ny * nx) array; -1 for outside/solid cells
        grid_vals = np.full(ny * nx, -1.0, dtype=np.float64)
        for k, (iy, ix) in enumerate(active_cells):
            grid_vals[iy * nx + ix] = round(float(vec_norm[k]), 3)

        seat_pressure = float(vec_norm[seat_cell]) if seat_cell >= 0 else 0.5
        modes.append({
            "freq_hz": round(freq, 1),
            "seat_pressure": round(seat_pressure, 2),
            "grid": {
                "nx": nx,
                "ny": ny,
                "x0": round(x0, 4),
                "y0": round(y0, 4),
                "hx": round(hx, 4),
                "hy": round(hy, 4),
                "values": grid_vals.tolist(),
            },
        })
        if len(modes) >= n_modes:
            break

    return modes


# ---- measurement clues extraction -------------------------------------------

def _extract_measurement_clues(
    positions: list,
    groups: list,
    arrivals: dict | None,
    fs: int,
    latency_s: float | None,
) -> dict[str, Any]:
    """Extract structured reflections, modal peaks, nulls, ringing, and distances
    from a loaded measurement using diagnose.py primitives."""
    geom = _diag.room_geometry(positions, groups, fs, arrivals=arrivals, latency_s=latency_s)
    diag = _diag.diagnose(positions, groups, fs)

    # Measured speaker distances
    measured_dists: dict[int, dict[str, Any]] = {}
    measured_refls: dict[int, list[dict[str, Any]]] = {}
    if geom:
        for sp in geom.get("speakers") or []:
            ch = int(sp["ch"])
            measured_dists[ch] = {
                "dist_m": round(float(sp["dist"]), 3),
                "rel_m": round(float(sp["rel"]), 3),
                "delay_ms": round(float(sp["delay_ms"]), 2),
                "absolute": bool(geom.get("absolute")),
            }
        for ch, rlist in (geom.get("reflections") or {}).items():
            enriched = []
            for r in rlist:
                d_ms = float(r["delay_ms"])
                lv = float(r["level"])
                verdict, margin = _psy.reflection_verdict(d_ms, lv)
                enriched.append({
                    "delay_ms": round(d_ms, 2),
                    "surplus_m": round(float(r["surplus"]), 3),
                    "level_db": round(lv, 1),
                    "verdict": verdict,
                    "margin_db": round(float(margin), 1),
                })
            measured_refls[int(ch)] = enriched

    # Extract bass modes, nulls, and ringing directly from single-channel IRs
    single = [(gi, g[0]) for gi, g in enumerate(groups) if len(g) == 1]
    peaks_hz: list[dict[str, Any]] = []
    nulls_hz: list[dict[str, Any]] = []
    ringing_hz: list[dict[str, Any]] = []

    if single and positions:
        from scipy.signal import find_peaks
        from .analyze import csd

        # Pool across channels for room-wide bass modes / nulls
        seen_peaks: dict[int, float] = {}
        seen_nulls: dict[int, float] = {}
        seen_ring: dict[int, float] = {}
        for gi, ch in single:
            irs = [p[gi] for p in positions if gi in p]
            if not irs:
                continue
            freqs, _broad, fine, _lvl = _diag._channel_response(irs, fs)
            m = (freqs >= 20) & (freqs <= 250)
            f, y = freqs[m], fine[m]
            trend = _diag._local_trend(y)
            excess = y - trend
            idx, _ = find_peaks(excess, prominence=2.0, distance=max(1, len(f) // 40))
            for i in idx:
                if excess[i] >= 3.0:
                    fb = int(round(float(f[i]) / 2.0) * 2)
                    seen_peaks[fb] = max(seen_peaks.get(fb, 0.0), float(excess[i]))

            depth = trend - y
            idx_n, _ = find_peaks(depth, prominence=3.0, distance=max(1, len(f) // 40))
            for i in idx_n:
                if depth[i] >= 6.0 and f[i] >= 35.0:
                    fb = int(round(float(f[i]) / 3.0) * 3)
                    seen_nulls[fb] = max(seen_nulls.get(fb, 0.0), float(depth[i]))

            # Ringing on reference seat IR
            rep_ir = irs[_diag._ref_seat(irs)]
            cf, slices, times = csd(rep_ir, fs, window_ms=220.0, n_slices=22)
            if len(slices) >= 4:
                arr = np.asarray(slices)
                times_a = np.asarray(times, dtype=float)
                band = np.where((cf >= 25) & (cf <= 200))[0]
                for bi in band:
                    col = arr[:, bi]
                    pk = int(np.argmax(col))
                    rel = col[pk:] - col[pk]
                    below = np.nonzero(rel <= -15.0)[0]
                    rt = float(times_a[pk + below[0]] - times_a[pk]) if len(below) else float(times_a[-1] - times_a[pk])
                    if rt >= 140.0:
                        fb = int(round(float(cf[bi]) / 4.0) * 4)
                        seen_ring[fb] = max(seen_ring.get(fb, 0.0), rt)

        peaks_hz = [{"freq_hz": float(k), "excess_db": round(v, 1)} for k, v in sorted(seen_peaks.items(), key=lambda kv: -kv[1])[:6]]
        nulls_hz = [{"freq_hz": float(k), "depth_db": round(v, 1)} for k, v in sorted(seen_nulls.items(), key=lambda kv: -kv[1])[:6]]
        ringing_hz = [{"freq_hz": float(k), "decay_ms": round(v, 0)} for k, v in sorted(seen_ring.items(), key=lambda kv: -kv[1])[:6]]

    dsp_handled: list[dict[str, Any]] = []
    for fnd in getattr(diag, "findings", []) or []:
        if fnd.key in ("tonal", "imbalance", "extension", "polarity", "quality"):
            dsp_handled.append({
                "key": fnd.key,
                "title": fnd.title,
                "severity": fnd.severity,
                "note": "Handled by Antinode DSP filter" if fnd.key in ("tonal", "imbalance") else fnd.fix,
            })

    return {
        "has_measurement": True,
        "n_seats": len(positions),
        "measured_dists": measured_dists,
        "measured_reflections": measured_refls,
        "peaks_hz": peaks_hz,
        "nulls_hz": nulls_hz,
        "ringing_hz": ringing_hz,
        "dsp_handled": dsp_handled,
        "summary": getattr(diag, "summary", ""),
    }


# ---- full room analysis & ranked treatment recommendations ------------------

def _build_ellipses(
    room: dict[str, Any],
    active_speakers: list[dict[str, Any]],
    measured_refls: dict[int, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Build 2D reflection ellipses for measured early reflections so the user can
    visually verify which wall or object a measured echo kisses."""
    seat = room["seat"]
    lx, ly = float(seat["x"]), float(seat["y"])
    out: list[dict[str, Any]] = []
    for spk in active_speakers:
        if spk.get("role") == "sub":
            continue
        ch = int(spk["ch"])
        lbl = spk["label"]
        sp = room["speakers"].get(lbl)
        if not sp:
            continue
        sx, sy = float(sp["x"]), float(sp["y"])
        direct = math.hypot(lx - sx, ly - sy)
        if direct < 0.2:
            continue
        cx = 0.5 * (sx + lx)
        cy = 0.5 * (sy + ly)
        c_half = 0.5 * direct
        angle_deg = math.degrees(math.atan2(ly - sy, lx - sx))
        for r in (measured_refls.get(ch) or [])[:3]:
            surplus = float(r["surplus_m"])
            a = 0.5 * (direct + surplus)
            if a <= c_half + 0.02:
                continue
            b = math.sqrt(max(1e-6, a * a - c_half * c_half))
            out.append({
                "ch": ch,
                "speaker": lbl,
                "cx": round(cx, 3),
                "cy": round(cy, 3),
                "rx": round(a, 3),
                "ry": round(b, 3),
                "angle_deg": round(angle_deg, 1),
                "surplus_m": r["surplus_m"],
                "delay_ms": r["delay_ms"],
                "level_db": r["level_db"],
            })
    return out


def _sbir_candidates(
    room: dict[str, Any],
    active_speakers: list[dict[str, Any]],
    measured_nulls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Predict quarter-wave SBIR null frequencies from speaker-to-wall distances
    and cross-reference against measured bass nulls."""
    poly = room["polygon"]
    walls_by_edge = {int(w["edge"]): w for w in (room.get("walls") or []) if "edge" in w}
    out: list[dict[str, Any]] = []
    for spk in active_speakers:
        lbl = spk["label"]
        sp = room["speakers"].get(lbl)
        if not sp:
            continue
        s_xy = np.array([float(sp["x"]), float(sp["y"])], dtype=float)
        for ei in range(len(poly)):
            wmeta = walls_by_edge.get(ei)
            if wmeta and wmeta.get("material") == "open":
                continue
            a, b, length, t_hat, n_hat = _edge_geom(poly, ei)
            if length < 0.2:
                continue
            proj = float(np.dot(s_xy - a, t_hat))
            if proj < -0.2 or proj > length + 0.2:
                continue
            dist = float(np.dot(s_xy - a, n_hat))
            if not (0.25 <= dist <= 2.0):
                continue
            f_null = C_SOUND / (4.0 * dist)
            if not (45.0 <= f_null <= 260.0):
                continue
            # Check for a measured null within ±18%
            matched = None
            for mn in measured_nulls:
                if abs(mn["freq_hz"] - f_null) / f_null <= 0.18:
                    matched = mn
                    break
            if matched is None and measured_nulls:
                continue
            hit = a + max(0.0, min(length, proj)) * t_hat
            out.append({
                "speaker": lbl,
                "edge": ei,
                "wall_name": _wall_name(poly, ei),
                "dist_m": round(dist, 3),
                "pred_freq_hz": round(f_null, 1),
                "hit": [round(float(hit[0]), 3), round(float(hit[1]), 3)],
                "matched_null": matched,
            })
    return out


def analyze_room(
    raw_room: dict[str, Any],
    active_speakers: list[dict[str, Any]],
    measurement: tuple | None = None,
    clues: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run full room-acoustic analysis and return recommendations, matched reflections,
    ellipses, bass mode heatmaps, and speaker distance checks.

    `measurement` is `(positions, groups, arrivals, fs, latency_s)` or None.
    `clues` optionally supplies pre-extracted measurement clues to skip re-running
    FFT/CSD analysis on every drag event.
    """
    room = normalize_room(raw_room)
    if clues is None:
        clues = {
            "has_measurement": False,
            "n_seats": 1,
            "measured_dists": {},
            "measured_reflections": {},
            "peaks_hz": [],
            "nulls_hz": [],
            "ringing_hz": [],
            "dsp_handled": [],
            "summary": "",
        }
        if measurement is not None:
            positions, groups, arrivals, fs, latency_s = measurement
            clues = _extract_measurement_clues(positions, groups, arrivals, fs, latency_s)

    # Ensure every active speaker has a position (using measured distance if new)
    for spk in active_speakers:
        lbl = spk["label"]
        if lbl not in room["speakers"]:
            md = clues["measured_dists"].get(int(spk["ch"]), {}).get("dist_m")
            room["speakers"][lbl] = default_speaker_position(
                lbl, spk["role"], room["polygon"], room["seat"],
                speaker_height_m=room["speaker_height_m"],
                measured_dist_m=md,
            )

    # Speaker distance comparison (drawn vs measured)
    seat = room["seat"]
    l_xy = np.array([float(seat["x"]), float(seat["y"])], dtype=float)
    l_z = float(seat.get("height_m", room["ear_height_m"]))
    speaker_checks: list[dict[str, Any]] = []
    drawn_dists = {}
    for spk in active_speakers:
        lbl = spk["label"]
        sp = room["speakers"][lbl]
        d3 = float(math.hypot(math.hypot(float(sp["x"]) - l_xy[0], float(sp["y"]) - l_xy[1]),
                              float(sp.get("height_m", room["speaker_height_m"])) - l_z))
        drawn_dists[lbl] = d3
    min_drawn = min(drawn_dists.values()) if drawn_dists else 0.0

    for spk in active_speakers:
        lbl = spk["label"]
        ch = int(spk["ch"])
        d3 = drawn_dists[lbl]
        m_info = clues["measured_dists"].get(ch)
        entry = {
            "ch": ch,
            "label": lbl,
            "role": spk["role"],
            "drawn_m": round(d3, 3),
            "drawn_rel_m": round(d3 - min_drawn, 3),
            "measured_m": m_info["dist_m"] if (m_info and m_info["absolute"]) else None,
            "measured_rel_m": m_info["rel_m"] if m_info else None,
            "absolute": bool(m_info["absolute"]) if m_info else False,
            "diff_m": None,
        }
        if m_info:
            if m_info["absolute"]:
                entry["diff_m"] = round(d3 - m_info["dist_m"], 3)
            else:
                entry["diff_m"] = round((d3 - min_drawn) - m_info["rel_m"], 3)
        speaker_checks.append(entry)

    # 1. First-order reflections + competitive matching to measured ETC peaks.
    # For each measured echo on a channel, only credit geometric surfaces within
    # +8 cm of the closest matching surface (so a 2 cm ceiling bullseye does not
    # falsely double-count a 25 cm loose wall match, while truly symmetric walls
    # within 8 cm of each other still both match).
    reflections = trace_first_reflections(room, active_speakers)
    matched_reflections: list[dict[str, Any]] = [
        {**r, "measured": None, "match_err_m": None} for r in reflections
    ]
    by_ch_idx: dict[int, list[int]] = {}
    for idx, r in enumerate(matched_reflections):
        by_ch_idx.setdefault(int(r["ch"]), []).append(idx)

    for ch, idxs in by_ch_idx.items():
        ch_refls = clues["measured_reflections"].get(ch) or []
        for mr in ch_refls:
            cands = []
            for idx in idxs:
                err = abs(float(mr["surplus_m"]) - float(matched_reflections[idx]["surplus_m"]))
                if err <= 0.28:
                    cands.append((err, idx))
            if not cands:
                continue
            cands.sort(key=lambda t: t[0])
            min_err = cands[0][0]
            cutoff = min_err + 0.08
            for err, idx in cands:
                if err > cutoff:
                    break
                cur = matched_reflections[idx]
                # Keep the tightest (or loudest if tied) measured echo for this surface
                if cur["measured"] is None or err < float(cur["match_err_m"]):
                    cur["measured"] = mr
                    cur["match_err_m"] = round(err, 3)

    # 2. Ellipses
    ellipses = _build_ellipses(room, active_speakers, clues["measured_reflections"])

    # 3. 2D bass modes (respecting floor-to-ceiling obstacles like a round oven)
    modes = solve_room_modes_2d(room, max_freq_hz=220.0, n_modes=12)
    for m in modes:
        mf = m["freq_hz"]
        # Attach matched measured peak or ringing
        m_peak = next((p for p in clues["peaks_hz"] if abs(p["freq_hz"] - mf) / mf <= 0.12), None)
        m_ring = next((rg for rg in clues["ringing_hz"] if abs(rg["freq_hz"] - mf) / mf <= 0.12), None)
        m["measured_peak"] = m_peak
        m["measured_ringing"] = m_ring

    # 4. SBIR nulls
    sbir = _sbir_candidates(room, active_speakers, clues["nulls_hz"])

    # 5. Ranked treatment recommendations
    recs: list[dict[str, Any]] = []

    # 5a. Early reflections (group nearby wall hits on the same edge within 0.75 m,
    # and group ceiling / floor / same-object hits into one card each)
    wall_groups: list[dict[str, Any]] = []
    for r in matched_reflections:
        if r["surface"] in ("absorptive", "open"):
            continue
        if r["kind"] == "wall":
            placed = False
            for grp in wall_groups:
                if grp["kind"] == "wall" and grp["edge"] == r["edge"] and abs(grp["offset_m"] - r["offset_m"]) <= 0.75:
                    grp["items"].append(r)
                    placed = True
                    break
            if not placed:
                wall_groups.append({"kind": "wall", "edge": r["edge"], "offset_m": r["offset_m"], "key": "", "items": [r]})
        elif r["kind"] in ("ceiling", "floor", "object"):
            gkey = f"obj:{r.get('object_id') or r['wall_name']}" if r["kind"] == "object" else r["kind"]
            existing = next((g for g in wall_groups if g["key"] == gkey), None)
            if existing is not None:
                existing["items"].append(r)
            else:
                wall_groups.append({"kind": r["kind"], "edge": -1, "offset_m": 0.0, "key": gkey, "items": [r]})

    for grp in wall_groups:
        items = grp["items"]
        # Pick strongest measured item if any, else earliest geometric reflection
        measured_items = [it for it in items if it["measured"] is not None]
        lead = (
            max(measured_items, key=lambda it: float(it["measured"]["margin_db"]))
            if measured_items else min(items, key=lambda it: float(it["surplus_m"]))
        )
        if clues["has_measurement"] and not measured_items:
            # Keep predicted reflections only if very early (<1.8 m) as lower priority
            if lead["surplus_m"] > 1.8 or lead["kind"] == "floor":
                continue

        # Score impact (reward tight geometric matches)
        if lead["measured"] is not None:
            margin = float(lead["measured"]["margin_db"])
            lv = float(lead["measured"]["level_db"])
            err_cm = int(round(float(lead.get("match_err_m") or 0.0) * 100))
            tight_bonus = max(0.0, 8.0 * (1.0 - err_cm / 25.0))
            score = 65.0 + max(-10.0, margin * 3.0) + max(0.0, (lv + 20.0) * 1.2) + tight_bonus
            proof = (f"{lead['speaker']} measured {lv:.0f} dB at {lead['measured']['delay_ms']:.1f} ms "
                     f"(+{lead['measured']['surplus_m']:.2f} m · {err_cm} cm fit)")
            sev = "severe" if margin >= 8 else "moderate" if margin >= 2 else "minor"
        else:
            score = 45.0 - float(lead["surplus_m"]) * 6.0
            proof = f"Predicted 1st reflection ({lead['speaker']} +{lead['surplus_m']:.2f} m / {lead['delay_ms']:.1f} ms)"
            sev = "moderate" if lead["surplus_m"] < 1.2 else "minor"

        if lead["surface"] == "diffusive":
            score *= 0.6

        # Build concrete actionable advice
        if lead["kind"] == "wall":
            title = f"{lead['wall_name']} · {lead['offset_m']:.2f} m from corner"
            if lead["surface"] == "window":
                treatment = "Heavy pleated acoustic curtain or freestanding absorber panel"
            elif lead["surface"] == "door":
                treatment = "Movable panel during listening, or treat the opposite wall"
            else:
                treatment = "Broadband absorber panel (≥10 cm thick, ~60×120 cm) at ear height"
            why_not_dsp = "Early specular reflections smear stereo imaging and comb-filter midrange — DSP EQ cannot remove them."
        elif lead["kind"] == "ceiling":
            title = "Ceiling cloud above listening area"
            treatment = "Suspended acoustic ceiling cloud (≥10 cm mineral wool with air gap)"
            why_not_dsp = "Overhead bounce blurs vocal clarity and tonal balance across seats."
        elif lead["kind"] == "floor":
            title = "Floor between speakers and seat"
            treatment = "Thick pile rug with dense felt underlay"
            why_not_dsp = "Bare floor bounce creates midrange comb filtering that varies with head height."
        else:
            title = f"{lead['wall_name']} bounce"
            treatment = (
                f"Move {lead['wall_name']} off the speaker-to-seat line, or add a soft throw/absorber"
                if "table" in lead["wall_name"].lower()
                else f"Toe speakers slightly away from {lead['wall_name']} or place a slim absorber nearby"
            )
            why_not_dsp = lead.get("note") or "Solid object in the early-reflection path colours the direct sound."

        recs.append({
            "id": f"refl_{lead['kind']}_{lead['edge']}_{int(lead['offset_m'] * 100)}",
            "category": "reflection",
            "severity": sev,
            "score": round(score, 1),
            "title": title,
            "proof": proof,
            "treatment": treatment,
            "why_not_dsp": why_not_dsp,
            "zone": {
                "kind": lead["kind"],
                "edge": lead["edge"],
                "hit": lead["hit"],
                "offset_m": lead["offset_m"],
                "object_id": lead.get("object_id"),
            },
            "speakers": sorted(set(it["speaker"] for it in items)),
            "reflection_indices": [i for i, mr in enumerate(matched_reflections) if mr in items],
        })

    # 5b. Bass trapping corners for worst measured ringing / modes
    poly = room["polygon"]
    corners = [[round(p[0], 3), round(p[1], 3)] for p in poly]
    # Filter out corners occupied by a floor-to-ceiling solid object (like a corner oven!)
    solids = [
        ob for ob in (room.get("objects") or [])
        if ob.get("role") == "reflective"
        and (ob.get("floor_to_ceiling") or float(ob.get("height_m", 0.0)) >= float(room["ceiling_m"]) * 0.75)
    ]
    free_corners = [
        c for c in corners
        if not any(math.hypot(c[0] - float(ob["x"]), c[1] - float(ob["y"])) <= float(ob["width_m"]) * 0.65 + 0.35 for ob in solids)
    ]
    target_corners = free_corners[:4] if free_corners else corners[:2]

    matched_modes = [m for m in modes if m.get("measured_ringing") or m.get("measured_peak")]
    lead_mode = None
    if matched_modes:
        lead_mode = max(
            matched_modes,
            key=lambda m: (
                (m["measured_ringing"]["decay_ms"] if m.get("measured_ringing") else 0.0)
                + (m["measured_peak"]["excess_db"] * 15.0 if m.get("measured_peak") else 0.0)
            ),
        )
    elif modes:
        lead_mode = modes[0]

    if lead_mode is not None and (clues["ringing_hz"] or clues["peaks_hz"] or not clues["has_measurement"]):
        ring = lead_mode.get("measured_ringing")
        peak = lead_mode.get("measured_peak")
        if ring:
            proof = f"Measured {int(ring['freq_hz'])} Hz rings ~{int(ring['decay_ms'])} ms" + (
                f" (+{peak['excess_db']:.0f} dB peak)" if peak else ""
            )
            score = 70.0 + min(30.0, (ring["decay_ms"] - 140.0) * 0.15)
            sev = "severe" if ring["decay_ms"] > 280 else "moderate"
        elif peak:
            proof = f"Measured +{peak['excess_db']:.0f} dB room mode near {int(peak['freq_hz'])} Hz"
            score = 55.0 + peak["excess_db"] * 2.0
            sev = "moderate" if peak["excess_db"] > 6 else "minor"
        else:
            proof = f"Primary room resonance predicted at {lead_mode['freq_hz']:.0f} Hz"
            score = 40.0
            sev = "minor"

        drywall_walls = [
            _wall_name(poly, int(w["edge"])).lower()
            for w in (room.get("walls") or [])
            if str(w.get("material") or "") == "drywall" and 0 <= int(w.get("edge", -1)) < len(poly)
        ]
        if drywall_walls:
            dw_lbl = " / ".join(sorted(set(drywall_walls)))
            bass_treat = (
                f"Build a deep flush-mount cavity bass trap into the lightweight {dw_lbl} "
                "(ideal spot without losing floor area) + floor-to-ceiling traps in rigid corners"
            )
        else:
            bass_treat = "Floor-to-ceiling corner bass traps (superchunks ≥40 cm deep, or tuned membrane traps)"

        recs.append({
            "id": f"bass_corners_{int(lead_mode['freq_hz'])}",
            "category": "bass",
            "severity": sev,
            "score": round(score, 1),
            "title": f"Room corners · {lead_mode['freq_hz']:.0f} Hz bass buildup",
            "proof": proof,
            "treatment": bass_treat,
            "why_not_dsp": "Antinode EQ pulls the peak level down, but only deep bass trapping shortens the lingering modal decay.",
            "zone": {
                "kind": "corners",
                "points": target_corners,
                "mode_freq_hz": lead_mode["freq_hz"],
            },
            "speakers": [],
            "mode_index": modes.index(lead_mode),
        })

    # 5c. SBIR wall nulls
    for sb in sbir[:2]:
        mn = sb["matched_null"]
        if mn is None and clues["has_measurement"]:
            continue
        score = (62.0 + mn["depth_db"] * 1.5) if mn else 35.0
        sev = "moderate" if (mn and mn["depth_db"] >= 10) else "minor"
        proof = (
            f"Measured -{mn['depth_db']:.0f} dB null at {int(mn['freq_hz'])} Hz "
            f"({sb['speaker']} is {sb['dist_m'] * 100:.0f} cm from {sb['wall_name'].lower()})"
            if mn else
            f"{sb['speaker']} is {sb['dist_m'] * 100:.0f} cm from {sb['wall_name'].lower()} (quarter-wave null ~{sb['pred_freq_hz']:.0f} Hz)"
        )
        recs.append({
            "id": f"sbir_{sb['speaker']}_{sb['edge']}",
            "category": "sbir",
            "severity": sev,
            "score": round(score, 1),
            "title": f"{sb['wall_name']} behind {sb['speaker']} · {int(sb['pred_freq_hz'])} Hz null",
            "proof": proof,
            "treatment": "Thick broadband absorber (≥15–20 cm) directly behind speaker, or move speaker closer/further from wall",
            "why_not_dsp": "Cancellation nulls cannot be filled with EQ without exhausting headroom and overdriving the speaker.",
            "zone": {
                "kind": "wall",
                "edge": sb["edge"],
                "hit": sb["hit"],
                "offset_m": 0.0,
            },
            "speakers": [sb["speaker"]],
        })

    # Keep a balanced top 6 so bass corner trapping & SBIR aren't crowded out
    # when 6+ early reflections are present.
    recs.sort(key=lambda r: -float(r["score"]))
    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    # Guarantee the top bass & top SBIR recommendation if present
    for cat in ("bass", "sbir"):
        top_cat = next((r for r in recs if r["category"] == cat), None)
        if top_cat is not None and top_cat["id"] not in seen_ids:
            selected.append(top_cat)
            seen_ids.add(top_cat["id"])
    for r in recs:
        if len(selected) >= 6:
            break
        if r["id"] not in seen_ids:
            selected.append(r)
            seen_ids.add(r["id"])
    selected.sort(key=lambda r: -float(r["score"]))
    for i, r in enumerate(selected):
        r["rank"] = i + 1

    return {
        "room": room,
        "active_speakers": active_speakers,
        "speaker_checks": speaker_checks,
        "reflections": matched_reflections,
        "ellipses": ellipses,
        "modes": modes,
        "sbir": sbir,
        "recommendations": selected,
        "dsp_handled": clues["dsp_handled"],
        "has_measurement": clues["has_measurement"],
        "n_seats": int(clues.get("n_seats") or 1),
        "measurement_summary": clues["summary"],
        "object_presets": OBJECT_PRESETS,
    }


# ---- before / after measurement comparison ----------------------------------

def _rec_match_key(rec: dict[str, Any]) -> tuple:
    """Stable geometric key so the same wall/ceiling/corner/object spot matches across revisions."""
    cat = rec.get("category", "")
    z = rec.get("zone") or {}
    if cat == "bass":
        return ("bass", "corners")
    if cat == "sbir":
        return ("sbir", z.get("edge", -1), tuple(rec.get("speakers") or ()))
    kind = z.get("kind", "")
    if kind == "wall":
        # Bucket offset to ~0.8 m so minor mic shift matches the same panel zone
        return ("refl", "wall", z.get("edge", -1), int(round(float(z.get("offset_m", 0.0)) / 0.8)))
    if kind == "object":
        return ("refl", "object", z.get("object_id") or rec.get("title", ""))
    return ("refl", kind)


def _worst_measured_level(analysis: dict[str, Any], rec: dict[str, Any]) -> float | None:
    refls = analysis.get("reflections") or []
    vals = []
    for idx in (rec.get("reflection_indices") or []):
        if 0 <= idx < len(refls) and refls[idx].get("measured"):
            vals.append(float(refls[idx]["measured"]["level_db"]))
    return max(vals) if vals else None


def _mode_ring_ms(analysis: dict[str, Any], rec: dict[str, Any]) -> float | None:
    modes = analysis.get("modes") or []
    mi = rec.get("mode_index")
    if isinstance(mi, int) and 0 <= mi < len(modes):
        rg = modes[mi].get("measured_ringing")
        if rg:
            return float(rg["decay_ms"])
    # Fallback: worst measured ringing across all modes
    rings = [float(m["measured_ringing"]["decay_ms"]) for m in modes if m.get("measured_ringing")]
    return max(rings) if rings else None


def compare_room_analyses(
    current: dict[str, Any],
    baseline: dict[str, Any],
    baseline_name: str = "",
) -> dict[str, Any]:
    """Compare a current room analysis against an earlier baseline measurement on the same room.

    Annotates current recommendations with a `delta` dict and surfaces `resolved` spots
    from the baseline that cleared up in the current measurement.
    """
    base_by_key = {_rec_match_key(r): r for r in (baseline.get("recommendations") or [])}
    cur_keys = set()

    improved = 0
    worse = 0
    refl_deltas: list[float] = []

    annotated_recs: list[dict[str, Any]] = []
    for rec in (current.get("recommendations") or []):
        r_out = dict(rec)
        key = _rec_match_key(rec)
        cur_keys.add(key)
        brec = base_by_key.get(key)
        if brec is not None:
            cat = rec.get("category")
            if cat == "reflection":
                b_lv = _worst_measured_level(baseline, brec)
                c_lv = _worst_measured_level(current, rec)
                if b_lv is not None and c_lv is not None:
                    d_db = round(c_lv - b_lv, 1)
                    refl_deltas.append(d_db)
                    status = "improved" if d_db <= -1.5 else "worse" if d_db >= 1.5 else "unchanged"
                    if status == "improved":
                        improved += 1
                    elif status == "worse":
                        worse += 1
                    r_out["delta"] = {
                        "status": status,
                        "metric": "dB",
                        "before": round(b_lv, 1),
                        "after": round(c_lv, 1),
                        "change": d_db,
                        "summary": f"{b_lv:.0f} → {c_lv:.0f} dB ({d_db:+.1f} dB)",
                    }
            elif cat == "bass":
                b_ms = _mode_ring_ms(baseline, brec)
                c_ms = _mode_ring_ms(current, rec)
                if b_ms is not None and c_ms is not None:
                    d_ms = round(c_ms - b_ms, 0)
                    status = "improved" if d_ms <= -15 else "worse" if d_ms >= 15 else "unchanged"
                    if status == "improved":
                        improved += 1
                    elif status == "worse":
                        worse += 1
                    r_out["delta"] = {
                        "status": status,
                        "metric": "ms",
                        "before": round(b_ms, 0),
                        "after": round(c_ms, 0),
                        "change": d_ms,
                        "summary": f"{b_ms:.0f} → {c_ms:.0f} ms ({d_ms:+.0f} ms)",
                    }
            elif cat == "sbir":
                # Compare score proxy (reflects depth_db)
                d_sc = round(float(rec.get("score", 0)) - float(brec.get("score", 0)), 1)
                status = "improved" if d_sc <= -3.0 else "worse" if d_sc >= 3.0 else "unchanged"
                if status == "improved":
                    improved += 1
                elif status == "worse":
                    worse += 1
                r_out["delta"] = {
                    "status": status,
                    "metric": "score",
                    "before": brec.get("score"),
                    "after": rec.get("score"),
                    "change": d_sc,
                    "summary": "Null shallower" if status == "improved" else "Null deeper" if status == "worse" else "Unchanged",
                }
        annotated_recs.append(r_out)

    # Spots present in baseline that disappeared from current recommendations = Resolved!
    resolved: list[dict[str, Any]] = []
    for key, brec in base_by_key.items():
        if key not in cur_keys:
            resolved.append({
                "id": f"resolved_{brec['id']}",
                "category": brec["category"],
                "title": brec["title"],
                "before_proof": brec["proof"],
                "zone": brec["zone"],
                "status": "resolved",
            })

    # Overall reflection & ringing summary across the whole room
    base_rings = [float(m["measured_ringing"]["decay_ms"]) for m in (baseline.get("modes") or []) if m.get("measured_ringing")]
    cur_rings = [float(m["measured_ringing"]["decay_ms"]) for m in (current.get("modes") or []) if m.get("measured_ringing")]
    worst_ring_before = round(max(base_rings), 0) if base_rings else None
    worst_ring_after = round(max(cur_rings), 0) if cur_rings else None
    ring_delta = (round(worst_ring_after - worst_ring_before, 0)
                  if (worst_ring_before is not None and worst_ring_after is not None) else None)
    avg_refl_delta = round(float(np.mean(refl_deltas)), 1) if refl_deltas else None

    parts = []
    if resolved:
        parts.append(f"{len(resolved)} resolved")
    if improved:
        parts.append(f"{improved} improved")
    if avg_refl_delta is not None and abs(avg_refl_delta) >= 0.5:
        parts.append(f"reflections {avg_refl_delta:+.1f} dB")
    if ring_delta is not None and abs(ring_delta) >= 10:
        parts.append(f"bass decay {ring_delta:+.0f} ms")
    headline = " · ".join(parts) if parts else "No major acoustic change detected vs baseline"

    out = dict(current)
    out["recommendations"] = annotated_recs
    out["comparison"] = {
        "baseline_name": baseline_name,
        "improved_count": improved,
        "resolved_count": len(resolved),
        "worse_count": worse,
        "avg_reflection_delta_db": avg_refl_delta,
        "worst_ring_before_ms": worst_ring_before,
        "worst_ring_after_ms": worst_ring_after,
        "ring_delta_ms": ring_delta,
        "resolved": resolved,
        "headline": headline,
    }
    return out
