"""Optional algorithm plugins.

Antinode's stage registry (see `algorithms.py`) is populated by import, so an
external package can contribute correction stages without the core knowing anything
about them. This module is the discovery hook.

Why this exists: some algorithms are worth *studying* but not worth *shipping* —
either because they are unvalidated, or because they implement a technique whose
patent status makes distribution a decision a downstream user should make for
themselves rather than inherit from us. Keeping them in a separate, separately
installed package means the shipped project contains only what we are prepared to
stand behind, while research comparisons remain possible for whoever wants them.

Two discovery routes, both optional and both failing silently:

* `ANTINODE_PLUGINS` — a comma-separated list of importable module names.
* the `antinode.plugins` entry-point group, for packages that install themselves.

A plugin is just a module that imports `corrector.algorithms` and calls
`@register(...)` at import time. Nothing else is required of it.
"""
from __future__ import annotations

import importlib
import os

#: (module_name, error) for anything that failed to load — surfaced in the UI rather
#: than swallowed, since a plugin the user expected and did not get is confusing.
FAILED: list[tuple[str, str]] = []
LOADED: list[str] = []


def _load_module(name: str) -> None:
    try:
        importlib.import_module(name)
        if name not in LOADED:
            LOADED.append(name)
    except Exception as e:                     # a broken plugin must never break startup
        FAILED.append((name, f"{type(e).__name__}: {e}"))


def load_plugins() -> list[str]:
    """Import any available plugins. Idempotent; safe to call more than once."""
    for name in (n.strip() for n in os.environ.get("ANTINODE_PLUGINS", "").split(",")):
        if name and name not in LOADED:
            _load_module(name)
    try:                                        # entry points are optional
        from importlib.metadata import entry_points
        eps = entry_points()
        group = eps.select(group="antinode.plugins") if hasattr(eps, "select") else []
        for ep in group:
            if ep.value not in LOADED and ep.name not in LOADED:
                try:
                    ep.load()
                    LOADED.append(ep.value)
                except Exception as e:
                    FAILED.append((ep.name, f"{type(e).__name__}: {e}"))
    except Exception:
        pass
    return list(LOADED)


def status() -> str:
    """One-line summary for the UI."""
    if not LOADED and not FAILED:
        return ""
    parts = []
    if LOADED:
        parts.append("plugins: " + ", ".join(LOADED))
    if FAILED:
        parts.append("failed: " + ", ".join(f"{n} ({e})" for n, e in FAILED))
    return " - ".join(parts)
