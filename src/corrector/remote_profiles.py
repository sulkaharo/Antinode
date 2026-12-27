"""Saved correction profiles as the appliance sees them: list, fetch, engage, receive.

Split out of `remote.py`. It depends on nothing else in that module, which is what made it safe to
move -- see `docs/agent-todo.md` D4.

**The engaged profile is an appliance fact.** Which correction is in force is stored here and read
back, never sent from a desktop on connect; two interfaces disagreeing about which profile is
engaged is the shape of the bug that keeps coming back (AGENTS.md, "Where state lives").
"""
from __future__ import annotations

from .swallowed import swallowed

import json
import os

from . import store

def profile_list() -> dict:
    """Profiles here, with content hashes.

    The hash is what lets the desktop *compare* libraries instead of *syncing* them — sync is
    a distributed-state problem with a data-loss failure mode, comparison is a display
    problem. With this the UI can say "on both, identical" or "on both, differ".
    """
    import hashlib
    out = []
    for name in store.list_profiles():
        meta, size, h = {}, 0, ""
        try:
            meta = store.profile_meta(name) or {}
            size = int(store.profile_size_bytes(name))
        except Exception as e:
            # A profile whose metadata will not load lists as size 0 with an empty fingerprint,
            # which reads as "designed by an old version" rather than "unreadable".
            swallowed(f"profile listing: meta for {name!r}", e)
        try:
            h = store.profile_content_hash(name)
        except Exception as e:
            # An empty hash makes two different profiles compare EQUAL to any client diffing them.
            swallowed(f"profile listing: hash for {name!r}", e)
        out.append({"name": name, "hash": h, "size": size,
                    "fingerprint": str(meta.get("design_fingerprint", ""))})
    return {"profiles": out}


def _profile_bytes(name: str) -> bytes:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = store.export_profile_zip(name, os.path.join(td, name + ".zip"))
        with open(p, "rb") as fh:
            return fh.read()


def _engaged_path() -> str:
    from .store import home
    return os.path.join(home(), "engaged.json")


def _load_engaged() -> dict:
    """{"profile": name, "mode": mode} -- what this appliance considers engaged.

    Separate from last_playback.json on purpose. That file is a SNAPSHOT for resuming after a
    reboot: a whole request, filters and all, keyed to nothing. This is the appliance's own
    answer to "which correction is selected?", which is a different question and the one the
    remote asks. Conflating them is why the remote could not show a selection -- the Pi held a
    working correction with no idea what it was called.
    """
    import json
    try:
        with open(_engaged_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return {"profile": str(d.get("profile", "") or ""), "mode": str(d.get("mode", "") or "")}
    except (OSError, ValueError):
        return {"profile": "", "mode": ""}


def _save_engaged(mode: str, profile: str | None = None) -> None:
    """Record what is engaged now. Best-effort: it must never fail the playback.

    `profile` of None keeps the remembered name, which is what Passthrough and Stop want -- the
    user has changed the MODE, not chosen a different correction, and clearing the name would
    empty the remote's picker every time they paused.
    """
    import json
    cur = _load_engaged()
    if profile is not None:
        cur["profile"] = profile
    cur["mode"] = mode
    try:
        with open(_engaged_path(), "w", encoding="utf-8") as fh:
            json.dump(cur, fh)
    except OSError:
        pass


def push_profile(name: str, host: str, port: int = 8080, play: bool = True) -> str:
    """Upload a locally-designed profile to a playback host. Returns a status line.

    Lives here rather than in cli.py because the GUI needs it too: the send-to-Pi loop was
    CLI-only, so the split setup required a terminal even though the GUI already knew the
    host. Raises nothing the caller has to translate — the message is the result.
    """
    import tempfile
    import urllib.error
    import urllib.request
    from urllib.parse import quote
    if name not in store.list_profiles():
        return f"send failed: no such profile '{name}'"
    base = host if "://" in host else f"http://{host}"
    if ":" not in base.split("//", 1)[1]:
        base += f":{port}"
    with tempfile.TemporaryDirectory() as td:
        zp = store.export_profile_zip(name, os.path.join(td, name + ".zip"))
        with open(zp, "rb") as fh:
            blob = fh.read()
    url = f"{base}/api/upload_profile?name={quote(name)}&play={'1' if play else '0'}"
    req = urllib.request.Request(url, data=blob, method="POST",
                                 headers={"Content-Type": "application/zip"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f"send failed: {e} - is 'corrector remote' running on {base}?"
    if res.get("error"):
        return f"send failed - host reported: {res['error']}"
    if res.get("engine_error") and play:
        return f"sent '{name}' but playback reported: {res['engine_error']}"
    size = f"{len(blob) / 1024:.0f} kB"
    return (f"sent '{name}' ({size})"
            + (f" - now playing [{res.get('running') or 'idle'}]" if play else ""))
