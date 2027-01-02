"""On-disk project store: named measurement sets and correction profiles.

    ~/.corrector/
      settings.json               # devices, cal path, fs, last profile
      measurements/<name>.npz     # per-position IRs + groups + arrivals + cal
      captures/<ns>_p<slot>.npz   # append-only archive of every raw take (never overwritten)
      profiles/<name>/            # fir_ch*.wav + meta.json (target, params, align, loudness)

Profiles are finished corrections that can be loaded and hot-swapped during
playback. Measurements can be reloaded to re-design with a different target.
Override the root with the CORRECTOR_HOME environment variable.
"""

from __future__ import annotations

import json
import os
import time

import numpy as np
import soundfile as sf

from .design import Correction


def home() -> str:
    return os.environ.get("CORRECTOR_HOME", os.path.expanduser("~/.corrector"))


def _dir(*parts) -> str:
    p = os.path.join(home(), *parts)
    os.makedirs(p, exist_ok=True)
    return p


# ---- settings ---------------------------------------------------------------

def load_settings() -> dict:
    p = os.path.join(home(), "settings.json")
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_settings(settings: dict) -> None:
    os.makedirs(home(), exist_ok=True)
    with open(os.path.join(home(), "settings.json"), "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2)


# ---- measurements -----------------------------------------------------------

def list_measurements() -> list[str]:
    d = _dir("measurements")
    return sorted(n[:-4] for n in os.listdir(d) if n.endswith(".npz"))


def measurements_newest_first() -> list[str]:
    """Measurement names, most recently captured first.

    `list_measurements()` sorts alphabetically, which is right for a browsable list and
    wrong as a default: when you rebuild a profile the capture you almost certainly mean is
    the latest one. Ordered by file mtime, so a re-measure moves its set to the front.
    """
    d = _dir("measurements")
    names = [n[:-4] for n in os.listdir(d) if n.endswith(".npz")]
    return sorted(names, key=lambda n: os.path.getmtime(os.path.join(d, n + ".npz")),
                  reverse=True)


def room_temp_c():
    """Room temperature in degrees C, or None when nothing can say.

    ANTINODE_ROOM_TEMP_C is the honest interface for now: this appliance has no room sensor, and
    the Pi's own CPU thermal zone is not one -- it reads its heatsink, which is 20-30 degC above
    the room and moves with load rather than with the air the sound travels through. Reporting
    that as room temperature would be worse than reporting nothing, because it would look like
    data.
    """
    import os as _os
    raw = (_os.environ.get("ANTINODE_ROOM_TEMP_C") or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if -40.0 <= v <= 60.0 else None


def save_measurement(name: str, positions: list[dict], groups: list[list[int]],
                     arrivals: dict, fs: int, cal_path: str | None = None,
                     latency_s: float | None = None, layout: str = "",
                     series: str = "", version: int | None = None,
                     parent: str = "", note: str = "") -> None:
    """positions: list of {group_index: ir}; arrivals: {group_index: sample}.
    latency_s: measured buffering delay (for absolute-distance reconstruction).
    layout: the speaker layout these channels BELONG to.

    `groups` records which channel indices were measured, which is not the same as knowing what
    they are. Without the layout, a channel is labelled from whatever layout the UI happens to be
    showing when the graph is drawn -- so a 2.1 measurement reopened under a restored stereo layout
    had its subwoofer come back as "2", the out-of-range fallback in `Layout.label`. Reported as
    "Measured frequency response graph again labels the SUB channel with 2 ... the label was correct
    in the session where the measurement was made but switched to 2 when I restarted Antinode".
    A measurement carries its own identity for the same reason it carries its own sample rate.
    """
    payload = {"fs": fs, "groups": json.dumps(groups), "date": time.strftime("%Y-%m-%d")}
    # Room temperature, when anything knows it. Not a curiosity: the speed of sound moves about
    # 0.17 %/degC, so a 3 degC swing shifts a 36 Hz mode by ~0.2 Hz -- which is 10-20 % of that
    # mode's bandwidth at Q 30, and pole-zero decay shaping is sensitive to exactly that. A
    # correction designed on a cold morning and judged on a warm evening is not being judged on
    # the same room, and without this recorded there is no way to tell afterwards.
    t_c = room_temp_c()
    if t_c is not None:
        payload["room_temp_c"] = np.array(float(t_c))
    if layout:
        payload["layout"] = np.array(str(layout))
    if series:
        payload["series"] = np.array(str(series))
    if version is not None:
        payload["version"] = np.array(int(version))
    if parent:
        payload["parent"] = np.array(str(parent))
    if note:
        payload["note"] = np.array(str(note))
    if latency_s is not None:
        payload["latency_s"] = np.array(float(latency_s))
    for gi, chans in enumerate(groups):
        if len(chans) == 1 and gi in arrivals:
            payload[f"arrival_c{chans[0]}"] = np.array(arrivals[gi])
    for pos, gd in enumerate(positions):
        for gi, ir in gd.items():
            payload[f"ir_g{gi}_p{pos}"] = ir
    if cal_path:
        payload["cal_path"] = np.array(cal_path)
    np.savez(os.path.join(_dir("measurements"), name + ".npz"), **payload)


def load_measurement(name: str):
    """Return (positions, groups, arrivals, fs, cal_path, latency_s)."""
    data = np.load(os.path.join(_dir("measurements"), name + ".npz"), allow_pickle=False)
    fs = int(data["fs"])
    groups = json.loads(str(data["groups"]))
    n_pos = 1 + max((int(k.split("_p")[1]) for k in data.files if k.startswith("ir_g")),
                    default=-1)
    positions = []
    for p in range(n_pos):
        positions.append({gi: data[f"ir_g{gi}_p{p}"] for gi in range(len(groups))
                          if f"ir_g{gi}_p{p}" in data.files})
    arrivals = {gi: int(data[f"arrival_c{chans[0]}"]) for gi, chans in enumerate(groups)
                if len(chans) == 1 and f"arrival_c{chans[0]}" in data.files}
    cal_path = str(data["cal_path"]) if "cal_path" in data.files else None
    latency_s = float(data["latency_s"]) if "latency_s" in data.files else None
    return positions, groups, arrivals, fs, cal_path, latency_s


def measurement_layout(name: str) -> str:
    """The speaker layout a measurement was taken with, or "" for one saved before this was kept.

    A separate accessor rather than a seventh element in `load_measurement`'s tuple: the layout is
    about how to PRESENT the data, and the callers that only want the impulse responses should not
    have to grow a field to ignore.
    """
    p = os.path.join(_dir("measurements"), name + ".npz")
    if not os.path.exists(p):
        return ""
    try:
        data = np.load(p, allow_pickle=False)
        return str(data["layout"]) if "layout" in data.files else ""
    except Exception:
        return ""


def measurement_meta(name: str) -> dict:
    """Lightweight revision & context metadata for a saved measurement (no IR payloads).

    Pre-versioning `.npz` files cleanly default to `series=name, version=1, parent=""`.
    """
    p = os.path.join(_dir("measurements"), name + ".npz")
    out = {
        "name": name,
        "series": name,
        "version": 1,
        "parent": "",
        "note": "",
        "date": "",
        "layout": "",
        "room_temp_c": None,
    }
    if not os.path.exists(p):
        return out
    try:
        data = np.load(p, allow_pickle=False)
        if "series" in data.files and str(data["series"]).strip():
            out["series"] = str(data["series"]).strip()
        if "version" in data.files:
            out["version"] = max(1, int(data["version"]))
        if "parent" in data.files:
            out["parent"] = str(data["parent"]).strip()
        if "note" in data.files:
            out["note"] = str(data["note"]).strip()
        if "date" in data.files:
            out["date"] = str(data["date"]).strip()
        if "layout" in data.files:
            out["layout"] = str(data["layout"]).strip()
        if "room_temp_c" in data.files:
            out["room_temp_c"] = round(float(data["room_temp_c"]), 1)
    except Exception:
        pass
    return out


def list_measurement_metas() -> list[dict]:
    """Metadata for every saved measurement, sorted by series then version."""
    metas = [measurement_meta(n) for n in list_measurements()]
    metas.sort(key=lambda m: (m["series"].lower(), int(m["version"]), m["name"].lower()))
    return metas


def series_revisions(name: str) -> list[dict]:
    """All measurement revisions sharing the same series as `name`, ordered by version."""
    if not name:
        return []
    target = measurement_meta(name)
    series = target["series"]
    revs = [m for m in list_measurement_metas() if m["series"] == series]
    revs.sort(key=lambda m: (int(m["version"]), m["date"], m["name"]))
    return revs


def next_revision_info(parent_name: str) -> tuple[str, str, int]:
    """Return `(suggested_name, series, next_version)` for a new revision of `parent_name`."""
    pmeta = measurement_meta(parent_name)
    series = pmeta["series"]
    existing = series_revisions(parent_name)
    next_v = max([int(m["version"]) for m in existing] + [1]) + 1
    existing_names = set(list_measurements())
    candidate = f"{series} v{next_v}"
    while candidate in existing_names:
        next_v += 1
        candidate = f"{series} v{next_v}"
    return candidate, series, next_v


def measurement_fingerprint(name: str) -> str:
    """Short hash of a measurement's impulse responses, or "" if it is not there.

    Stored with a profile so a rebuild can confirm the measurement it is about to design
    from is still the SAME data. The hidden session slot is overwritten by the next
    capture, and silently rebuilding a profile from whatever happens to be in that slot
    now would be worse than refusing to rebuild at all.
    """
    import hashlib
    p = os.path.join(_dir("measurements"), name + ".npz")
    if not os.path.exists(p):
        return ""
    try:
        data = np.load(p, allow_pickle=False)
        h = hashlib.blake2s(digest_size=8)
        for k in sorted(k for k in data.files if k.startswith("ir_")):
            a = np.ascontiguousarray(data[k], dtype=np.float64)
            h.update(k.encode())
            h.update(a.tobytes())
        return h.hexdigest()
    except (OSError, ValueError, KeyError):
        return ""


def delete_measurement(name: str) -> None:
    p = os.path.join(_dir("measurements"), name + ".npz")
    if os.path.exists(p):
        os.remove(p)


# ---- raw capture archive ----------------------------------------------------
# Append-only log of *every* sweep capture and recapture, so no take is ever lost
# to an overwrite. Each file is one capture: the per-channel IRs plus context
# (position slot, groups, arrivals, QA metrics). Named with a nanosecond stamp so
# rapid recaptures never collide and the natural sort is chronological.

def archive_capture(irs: dict, groups: list[list[int]], arrivals: dict, fs: int,
                    slot: int, meta: dict | None = None) -> str:
    """Persist one raw capture (never overwrites a prior take). Returns its id."""
    ts = time.time_ns()
    cid = f"{ts:019d}_p{slot}"
    payload = {"fs": fs, "slot": slot, "ns": ts, "date": time.strftime("%Y-%m-%d %H:%M:%S"),
               "groups": json.dumps(groups), "meta": json.dumps(meta or {})}
    for gi, ir in irs.items():
        payload[f"ir_g{gi}"] = np.asarray(ir, dtype=np.float32)
    for gi, chans in enumerate(groups):
        if len(chans) == 1 and gi in arrivals:
            payload[f"arrival_c{chans[0]}"] = np.array(arrivals[gi])
    np.savez(os.path.join(_dir("captures"), cid + ".npz"), **payload)
    return cid


def list_captures() -> list[dict]:
    """Chronological metadata for every archived capture (no IR payloads)."""
    d = _dir("captures")
    out = []
    for n in sorted(f for f in os.listdir(d) if f.endswith(".npz")):
        try:
            data = np.load(os.path.join(d, n), allow_pickle=False)
            out.append({"id": n[:-4], "slot": int(data["slot"]), "fs": int(data["fs"]),
                        "ns": int(data["ns"]), "date": str(data["date"]),
                        "groups": json.loads(str(data["groups"])),
                        "meta": json.loads(str(data["meta"]))})
        except (OSError, ValueError, KeyError):
            continue
    return out


def load_capture(cid: str):
    """Return (irs, groups, arrivals, fs, meta) for one archived capture."""
    data = np.load(os.path.join(_dir("captures"), cid + ".npz"), allow_pickle=False)
    groups = json.loads(str(data["groups"]))
    irs = {int(k[4:]): data[k] for k in data.files if k.startswith("ir_g")}
    arrivals = {gi: int(data[f"arrival_c{chans[0]}"]) for gi, chans in enumerate(groups)
                if len(chans) == 1 and f"arrival_c{chans[0]}" in data.files}
    return irs, groups, arrivals, int(data["fs"]), json.loads(str(data["meta"]))


# ---- profiles ---------------------------------------------------------------

def list_profiles() -> list[str]:
    d = _dir("profiles")
    return sorted(n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n)))


def safe_name(name: str) -> str:
    """A profile name usable as a single directory: separators would otherwise create
    nested directories and the profile would vanish from the listing."""
    out = "".join("-" if c in "/\\" else c for c in str(name)).strip()
    return out or "profile"


def save_profile(name: str, corrections: dict[int, Correction], meta: dict,
                 lf_modes: dict | None = None) -> None:
    d = _dir("profiles", safe_name(name))
    chans = {}
    for ch, c in corrections.items():
        sf.write(os.path.join(d, f"fir_ch{ch}.wav"), c.fir.astype(np.float32), c.fs,
                 subtype="FLOAT")
        chans[str(ch)] = {"fs": c.fs, "taps": c.taps,
                          "budget_taps": int(getattr(c, "budget_taps", 0) or 0),
                          "latency_samples": c.latency_samples, "level_db": c.level_db}
    meta = {**meta, "channels": chans, "date": time.strftime("%Y-%m-%d")}
    if lf_modes:                                          # low-frequency drive filters
        fs = lf_modes.get("fs", 48000)
        for ch, fir in lf_modes["firs"].items():
            sf.write(os.path.join(d, f"lfm_ch{ch}.wav"), np.asarray(fir, np.float32), fs,
                     subtype="FLOAT")
        meta["lf_modes"] = {"crossover_hz": lf_modes["crossover_hz"], "fs": fs,
                           "delay_ms": lf_modes["delay_ms"], "invert": lf_modes["invert"],
                           "channels": [int(c) for c in lf_modes["firs"]]}
    with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)


def load_profile(name: str):
    """Return (corrections {ch: Correction}, meta). Corrections carry the FIR and
    the scalars needed for playback (level/latency); plot curves are not stored."""
    d = _dir("profiles", name)
    with open(os.path.join(d, "meta.json"), encoding="utf-8") as fh:
        meta = json.load(fh)
    corrections = {}
    for ch_s, info in meta["channels"].items():
        ch = int(ch_s)
        fir, _ = sf.read(os.path.join(d, f"fir_ch{ch}.wav"), dtype="float64")
        corrections[ch] = Correction(
            fir=fir, fs=info["fs"], taps=info["taps"],
            # Profiles saved before the tap budget existed report 0, which `_budget`
            # reads as "use taps" — i.e. exactly the old behaviour for old profiles.
            budget_taps=int(info.get("budget_taps") or 0),
            latency_samples=info["latency_samples"], level_db=info["level_db"])
    lfm = meta.get("lf_modes") or meta.get("lf_mimo")   # pre-rename profiles
    if lfm:                                             # reload the LF drive filters
        firs = {}
        for ch in lfm["channels"]:
            fp = os.path.join(d, f"lfm_ch{ch}.wav")
            if not os.path.exists(fp):                  # profile saved before the rename
                fp = os.path.join(d, f"mimo_ch{ch}.wav")
            fir, _ = sf.read(fp, dtype="float64")
            firs[int(ch)] = fir
        lfm["firs"] = firs
    return corrections, meta


def delete_profile(name: str) -> None:
    import shutil
    d = os.path.join(_dir("profiles"), name)
    if os.path.isdir(d):
        shutil.rmtree(d)


def export_profile_zip(name: str, out_path: str) -> str:
    """Zip a profile directory for sharing/backup."""
    import shutil
    base = out_path[:-4] if out_path.endswith(".zip") else out_path
    return shutil.make_archive(base, "zip", os.path.join(_dir("profiles"), name))


def import_profile_zip(zip_path: str, name: str | None = None) -> str:
    import zipfile
    name = name or os.path.splitext(os.path.basename(zip_path))[0]
    dest = os.path.realpath(os.path.join(home(), "profiles", safe_name(name)))
    total_uncompressed = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            total_uncompressed += int(info.file_size or 0)
            if total_uncompressed > 64 * 1024 * 1024:
                raise ValueError("profile zip exceeds 64 MB uncompressed limit")
            target = os.path.realpath(os.path.join(dest, info.filename))
            if target != dest and not target.startswith(dest + os.sep):
                raise ValueError(f"unsafe path in profile zip: {info.filename!r}")
        os.makedirs(dest, exist_ok=True)
        z.extractall(dest)
    return name


def import_ir_measurement(name: str, wav_path: str) -> None:
    """Import an impulse-response WAV (one channel per column, as exported by a
    typical measurement tool) as a single-position measurement to re-design."""
    data, fs = sf.read(wav_path, dtype="float64")
    if data.ndim == 1:
        data = data[:, None]
    groups = [[c] for c in range(data.shape[1])]
    positions = [{c: data[:, c] for c in range(data.shape[1])}]
    save_measurement(name, positions, groups, {}, int(fs))


def profile_meta(name: str) -> dict:
    """Read a profile's metadata WITHOUT loading its FIR wavs — cheap enough to call
    for every profile while drawing a list."""
    p = os.path.join(_dir("profiles", name), "meta.json")
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def profile_size_bytes(name: str) -> int:
    d = _dir("profiles", name)
    try:
        return sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))
    except OSError:
        return 0


def profile_content_hash(name: str) -> str:
    """Deterministic blake2s hash over sorted (filename, bytes) inside a profile dir.

    Hashing a freshly built zip archive embedded OS file mtimes in the zip headers, so two
    byte-identical profiles on the Mac and Pi hashed differently and showed 'differs' forever.
    """
    import hashlib
    d = os.path.join(home(), "profiles", name)
    if not os.path.isdir(d):
        return ""
    h = hashlib.blake2s(digest_size=8)
    for fn in sorted(os.listdir(d)):
        p = os.path.join(d, fn)
        if not os.path.isfile(p):
            continue
        h.update(fn.encode("utf-8"))
        h.update(b"\x00")
        with open(p, "rb") as fh:
            h.update(fh.read())
        h.update(b"\x00")
    return h.hexdigest()


# ---- room acoustic model ----------------------------------------------------

def load_room() -> dict | None:
    """Load the persisted 2D room model from ~/.corrector/room.json, or None."""
    p = os.path.join(home(), "room.json")
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def save_room(room: dict) -> None:
    """Persist the 2D room model to ~/.corrector/room.json."""
    p = os.path.join(home(), "room.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(room, fh, indent=2)
    os.replace(tmp, p)

