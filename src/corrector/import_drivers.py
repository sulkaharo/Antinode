"""Import driver parameters from other loudspeaker tools' local files.

The point of this module is coverage without redistribution. A shipped driver list can
only ever hold entries we transcribed from manufacturer datasheets one at a time (see
corrector/drivers.py). But most people building speakers already have a driver library
locally — VituixCAD, WinISD, Hornresp, Speakerbench — and reading *their own copy* gives
them hundreds of drivers while we redistribute nothing. Those libraries are other
people's compilations, and the EU database right protects a compilation even when every
number in it is a bare fact, so importing locally is the only clean route.

Everything imported is marked unverified, because we did not read the datasheet. That is
not a formality: `drivers.load()` forces `verified: false` on anything from a user file,
and the picker labels it, so a transcription error in someone else's library cannot end up
presenting itself as datasheet-confirmed.

Supported today:

* **VituixCAD** — `Documents/VituixCAD/Enclosure/VituixCAD_Drivers.txt`, a tab-delimited
  table with a header row.
* **Speakerbench** — `.json` exports (also what VituixCAD itself imports).

Column matching is by pattern rather than by a fixed schema, and `describe()` reports
exactly which source column fed each field. Guessing silently would be the failure mode
here: a header we mis-map produces plausible numbers for the wrong parameter, which is the
same class of error as the web summary that reported this project's own driver with three
parameters wrong.
"""
from __future__ import annotations

import json
import os
import re

#: field -> patterns matched against a lowercased, punctuation-stripped header cell.
#: Order matters: the first pattern that matches wins, so put specific before generic.
_COLUMNS: dict[str, tuple[str, ...]] = {
    "name": (r"^name$", r"^driver$", r"^model$", r"^id$"),
    "brand": (r"^brand$", r"^manufacturer$", r"^vendor$", r"^make$"),
    "sd_cm2": (r"^sd\b", r"cone area", r"^area$"),
    "xmax_mm": (r"^xmax\b", r"^x ?max\b", r"linear excursion"),
    "xdamage_mm_pp": (r"^xdamage\b", r"^xmech\b", r"^xlim\b", r"^xdmg\b"),
    "fs_hz": (r"^fs\b", r"^f ?s$", r"resonan"),
    "qts": (r"^qts\b", r"^q ?ts$"),
    "re_ohm": (r"^re\b", r"^rdc\b", r"^r ?e$"),
    "bl": (r"^bl\b", r"^b ?l$", r"force factor"),
    "cms_mm_per_n": (r"^cms\b", r"complian"),
    "vas_l": (r"^vas\b", r"^v ?as$"),
    "mms_g": (r"^mms\b", r"^m ?ms$"),
    "power_aes_w": (r"^pe\b", r"^p ?max$", r"^power", r"^watt"),
    "sensitivity_db": (r"^spl\b", r"^sens", r"efficien"),
}

_NUMERIC = {k for k in _COLUMNS if k not in ("name", "brand")}


def _norm(h: str) -> str:
    """Lowercase a header and strip units/punctuation so 'Sd [cm²]' -> 'sd cm2'."""
    s = str(h).strip().lower().replace("²", "2").replace("³", "3")
    s = re.sub(r"[\[\]\(\)/,;:]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _map_headers(headers: list[str]) -> dict[str, int]:
    """field -> column index."""
    norm = [_norm(h) for h in headers]
    out: dict[str, int] = {}
    for field, pats in _COLUMNS.items():
        for pat in pats:
            for i, h in enumerate(norm):
                if i in out.values():
                    continue
                if re.search(pat, h):
                    out[field] = i
                    break
            if field in out:
                break
    return out


def _num(cell: str) -> float | None:
    """Parse a number tolerating a comma decimal separator and stray units."""
    s = str(cell).strip().replace(" ", " ")
    if not s or s in {"-", "--", "n/a", "na"}:
        return None
    s = re.sub(r"[^\d,.\-+eE]", "", s)
    if not s:
        return None
    # 1,234.5 -> 1234.5 ; 1,2345 -> 1.2345 (comma decimal)
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _fix_units(field: str, value: float, header: str) -> float | None:
    """Coerce to our units, using the header's hint AND a magnitude sanity check.

    Both are needed: headers lie or omit units, and magnitudes alone can't separate
    cm² from in². Where they disagree the magnitude wins, because it is the thing that
    would actually be wrong by a factor of 10000.
    """
    h = _norm(header)
    if field == "sd_cm2":
        if "m2" in h and "cm2" not in h and "mm2" not in h:
            value *= 1e4                    # m² -> cm²
        elif "mm2" in h:
            value /= 100.0                  # mm² -> cm²
        elif "in2" in h or "sq in" in h:
            value *= 6.4516
        if value < 5.0:                     # nothing plausible is under 5 cm²; must be m²
            value *= 1e4
        return value if 5.0 <= value <= 3000.0 else None
    if field == "xmax_mm":
        if re.search(r"\bm\b", h) and "mm" not in h:
            value *= 1000.0                 # m -> mm
        if 0.0 < value < 0.5:               # metres mislabelled
            value *= 1000.0
        return value if 0.3 <= value <= 60.0 else None
    if field == "cms_mm_per_n":
        if "m n" in h and "mm" not in h:
            value *= 1000.0                 # m/N -> mm/N
        if 0.0 < value < 1e-3:
            value *= 1000.0
        return value
    if field == "vas_l":
        if "cm3" in h:
            value /= 1000.0
        return value
    if field == "fs_hz":
        return value if 5.0 <= value <= 500.0 else None
    return value


def _record(fields: dict, headers: list[str], source: str) -> dict | None:
    if not fields.get("sd_cm2") or not fields.get("xmax_mm"):
        return None
    name = str(fields.get("name") or "").strip()
    brand = str(fields.get("brand") or "").strip()
    if not name:
        return None
    full = f"{brand} {name}".strip() if brand and brand.lower() not in name.lower() else name
    rec = {"name": full, "brand": brand or None, "model": name,
           "kind": "any", "source": source, "read": None, "verified": False,
           "notes": "imported from a local library - parameters not checked against a "
                    "datasheet"}
    for k, v in fields.items():
        if k in _NUMERIC and v is not None:
            rec[k] = v
    return rec


def from_tabular(path: str, delim: str | None = None) -> tuple[list[dict], dict]:
    """Read a delimited driver table (VituixCAD_Drivers.txt and friends).

    Returns (records, report). The report says which source column fed each field and
    which rows were dropped, so a bad mapping is visible rather than silent.
    """
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        lines = [ln.rstrip("\n\r") for ln in fh if ln.strip()]
    if not lines:
        return [], {"error": "file is empty"}
    if delim is None:
        head = lines[0]
        delim = "\t" if head.count("\t") >= 2 else (";" if head.count(";") > head.count(",") else ",")
    headers = lines[0].split(delim)
    cols = _map_headers(headers)
    if "sd_cm2" not in cols or "xmax_mm" not in cols:
        return [], {"error": "could not find Sd and Xmax columns",
                    "headers": headers, "delimiter": repr(delim)}
    recs, dropped = [], []
    for ln in lines[1:]:
        cells = ln.split(delim)
        if len(cells) < 2:
            continue
        vals: dict = {}
        for field, idx in cols.items():
            if idx >= len(cells):
                continue
            raw = cells[idx]
            if field in _NUMERIC:
                n = _num(raw)
                vals[field] = _fix_units(field, n, headers[idx]) if n is not None else None
            else:
                vals[field] = raw.strip()
        rec = _record(vals, headers, os.path.abspath(path))
        (recs.append(rec) if rec else dropped.append(cells[cols.get("name", 0)]
                                                    if cols.get("name", 0) < len(cells) else "?"))
    return recs, {
        "delimiter": repr(delim),
        "rows_read": len(lines) - 1,
        "imported": len(recs),
        "dropped": len(dropped),
        "dropped_examples": dropped[:8],
        "mapping": {f: headers[i] for f, i in sorted(cols.items(), key=lambda kv: kv[1])},
        "unmapped_columns": [h for i, h in enumerate(headers) if i not in cols.values()],
    }


def from_speakerbench_json(path: str) -> tuple[list[dict], dict]:
    """Speakerbench export. One driver per file, or a list."""
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        blob = json.load(fh)
    items = blob if isinstance(blob, list) else [blob]
    recs = []
    for it in items:
        if not isinstance(it, dict):
            continue
        flat = {}
        for k, v in it.items():
            if isinstance(v, dict):
                flat.update({f"{k}.{k2}": v2 for k2, v2 in v.items()})
            else:
                flat[k] = v
        vals: dict = {}
        for field, pats in _COLUMNS.items():
            for key, v in flat.items():
                if any(re.search(p, _norm(key.split(".")[-1])) for p in pats):
                    if field in _NUMERIC:
                        n = _num(v) if not isinstance(v, (int, float)) else float(v)
                        vals[field] = _fix_units(field, n, key) if n is not None else None
                    else:
                        vals[field] = str(v)
                    break
        rec = _record(vals, list(flat), os.path.abspath(path))
        if rec:
            recs.append(rec)
    return recs, {"rows_read": len(items), "imported": len(recs)}


def load_any(path: str) -> tuple[list[dict], dict]:
    if path.lower().endswith(".json"):
        return from_speakerbench_json(path)
    return from_tabular(path)


def describe(path: str) -> str:
    """Human-readable dry run: what would be imported, and how each field was mapped."""
    recs, rep = load_any(path)
    out = [f"source: {path}"]
    if rep.get("error"):
        out.append(f"  ERROR: {rep['error']}")
        if rep.get("headers"):
            out.append(f"  headers seen: {rep['headers']}")
        return "\n".join(out)
    for k in ("delimiter", "rows_read", "imported", "dropped"):
        if k in rep:
            out.append(f"  {k}: {rep[k]}")
    if rep.get("mapping"):
        out.append("  column mapping (check these!):")
        for f, h in rep["mapping"].items():
            out.append(f"    {f:16} <- {h!r}")
    if rep.get("unmapped_columns"):
        out.append(f"  ignored columns: {rep['unmapped_columns']}")
    if rep.get("dropped_examples"):
        out.append(f"  dropped (missing Sd or Xmax): {rep['dropped_examples']}")
    for r in recs[:5]:
        out.append(f"    e.g. {r['name']}: Sd {r.get('sd_cm2')} cm2, "
                   f"Xmax {r.get('xmax_mm')} mm, Fs {r.get('fs_hz')}")
    return "\n".join(out)


def main(argv=None) -> int:
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        print("usage: python -m corrector.import_drivers <file> [--write]\n"
              "       default is a dry run; --write appends to the user driver folder")
        return 0
    path = argv[0]
    write = "--write" in argv
    print(describe(path))
    if not write:
        print("\n(dry run — nothing written. Check the mapping above, then re-run "
              "with --write)")
        return 0
    from . import drivers
    recs, _ = load_any(path)
    if not recs:
        print("nothing to write")
        return 1
    out = None
    for r in recs:
        out = drivers.save_user(r, filename="imported.json")
    print(f"\nwrote {len(recs)} drivers to {out} (all marked unverified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
