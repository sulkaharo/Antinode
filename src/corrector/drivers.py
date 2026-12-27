"""Woofer database: shipped seed entries plus whatever the user drops in.

Why this is careful about provenance
------------------------------------
Xmax drives a boost ceiling, and a wrong Xmax means someone damages a driver trusting a
number we published. That is a real harm, not a tidiness concern, so:

* every entry records `source` (a URL or document reference) and `verified`;
* `verified: true` means the numbers were read off a **manufacturer datasheet**, not off a
  vendor listing, a forum post, or a search summary;
* unverified entries are kept out of the shipped file entirely, and any that arrive via
  user files are surfaced as unverified in the UI.

That rule exists because of a measured failure: a web summary of the SB Audience
Bianco-15OB350 reported Fs 34 Hz, Qts 0.57 and Vas 212.7 litres. The datasheet says
41 Hz, 0.70 and 134.8. Three parameters, all wrong, from a confident-looking source.

Only `sd_cm2` and `xmax_mm` are required — those two set the excursion ceiling, and both
are on the front page of every datasheet. The rest refine the reported drive voltage.

Licensing
---------
This file is **our own compilation**, assembled entry by entry from manufacturer
datasheets. It is deliberately not an extract from any existing driver database: besides
copyright, the EU database right (Directive 96/9/EC) protects a compilation even when
every individual number in it is an uncopyrightable fact, so scraping someone's catalogue
into a shipped dropdown would be a problem no amount of attribution fixes.

User entries live in `<home>/drivers/*.json` and are never redistributed by us.
"""
from __future__ import annotations

import glob
import json
import os

from .excursion import Driver

#: Cabinet/loading style, which decides whether a baffle width is meaningful.
KINDS = ("open-baffle", "sealed", "vented", "any")


def _data_path() -> str:
    return os.path.join(os.path.dirname(__file__), "data", "drivers.json")


def _user_dir() -> str:
    from .store import home
    return os.path.join(home(), "drivers")


def _as_driver(rec: dict) -> Driver | None:
    """Build a Driver from a record, or None if the required fields are missing."""
    try:
        sd = float(rec["sd_cm2"])
        xmax = float(rec["xmax_mm"])
    except (KeyError, TypeError, ValueError):
        return None
    if sd <= 0 or xmax <= 0:
        return None

    def num(key, dflt):
        try:
            v = float(rec.get(key))
            return v if v > 0 else dflt
        except (TypeError, ValueError):
            return dflt

    return Driver(
        name=str(rec.get("name") or f"{rec.get('brand','?')} {rec.get('model','?')}"),
        sd_cm2=sd, xmax_mm=xmax,
        xdamage_mm_pp=num("xdamage_mm_pp", 2.2 * xmax),
        bl=num("bl", 16.0), cms_mm_per_n=num("cms_mm_per_n", 0.13),
        re_ohm=num("re_ohm", 7.0), fs_hz=num("fs_hz", 40.0),
        qts=num("qts", 0.7), power_aes_w=num("power_aes_w", 300.0),
    )


def _load_file(path: str, user: bool) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return []
    recs = blob.get("drivers", blob) if isinstance(blob, dict) else blob
    out = []
    for r in recs if isinstance(recs, list) else []:
        if not isinstance(r, dict):
            continue
        r = dict(r)
        r["user"] = user
        # A user file cannot assert datasheet verification on our behalf.
        r["verified"] = bool(r.get("verified")) and not user
        out.append(r)
    return out


def load() -> list[dict]:
    """All known driver records: shipped seed first, then user files.

    A user record whose ``name`` matches a shipped one replaces it, so a local correction
    always wins over what we ship.
    """
    recs = _load_file(_data_path(), user=False)
    for p in sorted(glob.glob(os.path.join(_user_dir(), "*.json"))):
        recs.extend(_load_file(p, user=True))
    merged: dict[str, dict] = {}
    for r in recs:
        key = str(r.get("name") or "").strip().lower()
        if key:
            merged[key] = r
    return sorted(merged.values(), key=lambda r: (str(r.get("brand", "")),
                                                  str(r.get("model", ""))))


def names() -> list[str]:
    """Display labels for a picker. Unverified entries are marked as such."""
    out = []
    for r in load():
        label = str(r.get("name") or "?")
        if not r.get("verified"):
            label += "  (unverified)"
        out.append(label)
    return out


def by_name(name: str) -> dict | None:
    want = str(name or "").replace("  (unverified)", "").strip().lower()
    for r in load():
        if str(r.get("name") or "").strip().lower() == want:
            return r
    return None


def to_fields(rec: dict) -> dict:
    """Record -> the UI's driver field dict, so picking from the list and typing by hand
    end up in exactly the same state."""
    if not rec:
        return {}
    baffle = rec.get("baffle_cm_suggested")
    return {
        "name": str(rec.get("name") or ""),
        "sd_cm2": str(rec.get("sd_cm2") or ""),
        "xmax_mm": str(rec.get("xmax_mm") or ""),
        "baffle_cm": str(baffle) if baffle else "",
        "n_drivers": "1",
        "ref_spl": "90",
    }


def save_user(rec: dict, filename: str = "custom.json") -> str:
    """Append a record to a user file. Returns the path written."""
    d = _user_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, filename)
    existing = _load_file(path, user=True)
    keep = [r for r in existing
            if str(r.get("name", "")).lower() != str(rec.get("name", "")).lower()]
    for r in keep:
        r.pop("user", None)
    payload = {"drivers": keep + [rec]}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=1)
    return path
