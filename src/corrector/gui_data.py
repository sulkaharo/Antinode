"""The desktop's small facts: what a profile IS, what a design WAS, where a thing is stored.

The second module of the `gui_imgui.py` split, taking the second name its `__getattr__` has always
listed. Everything here is a pure function of its arguments or of `U`, and **nothing here draws, and
nothing here touches the appliance** -- which is why it could be lifted out whole: measured with
`scripts/callgraph.py`, the group has zero edges out of itself.

**Signatures are the theme.** Four of these answer "is this the same thing?", and each exists
because two things that were not the same looked identical:

* `_filter_signature` / `_profile_sig` / `_profile_twins` -- profiles regenerated from the same
  capture with no stored settings all take the CURRENT ones, so four profiles once became byte
  identical under four names and nobody noticed. `_SIG_CACHE` is here too; a signature is a hash of
  files on disk, and recomputing it per frame was reading wavs during a render.
* `_design_signature` / `_design_is_stale` -- filters are stored, not the recipe for making them, so
  a design-code change leaves a profile holding output the same measurement would no longer
  produce. (`_design_is_stale` itself stayed behind: it asks the design worker, and this module
  does not know about workers.)

**`alignment_age` and the alignment files** are here for the same reason: the alignment is a fact
about the room that outlives any one session, and reading it is not rendering.
"""
from __future__ import annotations

import os
import time

import numpy as np

from .gui_core import U

_AUTOSAVE = "~session"                 # hidden slot for the working capture set


_AUTOSAVE_PROFILE = "~current"         # hidden slot for an unsaved/on-the-fly correction


def _autosave_positions() -> None:
    """Persist the current working captures to a hidden slot so they survive a
    restart without an explicit Save. Removed when positions are cleared."""
    from . import store
    try:
        if U.positions:
            pos_list = [U.positions[s] for s in sorted(U.positions)]
            store.save_measurement(_AUTOSAVE, pos_list, U.groups, U.arrivals, U.fs,
                                   U.cal_path or None, U.latency_s, layout=U.layout or "")
        else:
            store.delete_measurement(_AUTOSAVE)
    except Exception:
        pass


def store_load_meta(name: str):
    """(corrections, meta) for a profile - a thin alias so the graph reconstruction does
    not re-read the FIR wavs it already has."""
    from . import store
    return store.load_profile(name)


def targets_name() -> str:
    from . import targets
    return targets.names()[U.target_sel]


def perm_repr(perm: dict) -> dict:
    return {k: (v if isinstance(v, (str, bool, int, float)) else str(v))
            for k, v in perm.items()}


def _db_to_frac(db: float) -> float:
    """Absolute dBFS -> VU dial position. Delegates: `display_constants` owns the range now,
    because the panel renderer needs the same mapping and cannot import this module."""
    from .display_constants import db_to_frac
    return db_to_frac(db)


def _code_stamp() -> dict:
    """Fingerprint of the design code, stored with a profile. See corrector.fingerprint."""
    from . import fingerprint as F
    return {"fingerprint": F.design_fingerprint(), "modules": F.per_module()}


def _recipe_summary() -> str:
    """The algorithms that produced a design, as one readable line.

    The Profiles view has always displayed `meta["recipe"]`, and nothing has ever written
    it -- so every profile read "(pre-registry profile)", including ones designed minutes
    earlier. Names the pinned recipe plus whatever the Algorithms panel has overridden,
    because the override is exactly what you want to remember about a comparison.
    """
    from . import algorithms as A
    stable = {sp.kind: sp.variant for sp in A.RECIPE_STABLE.stages}
    parts, over = [], dict(U.algo_sel or {})
    for kind in sorted(set(stable) | set(over)):
        got = over.get(kind) or stable.get(kind)
        if not got:
            continue
        parts.append(f"{kind}/{got}" + ("" if got == stable.get(kind) else " *changed*"))
    parts.append(f"realization/{U.realization}")
    if U.excess_fdw != "cycles":
        parts.append(f"excess_phase/fdw-{U.excess_fdw}")
    return f"{A.RECIPE_STABLE.name}@{A.RECIPE_STABLE.fingerprint()}: " + ", ".join(parts)


def _source_ref() -> dict:
    """Which measurement a design came from, in a form a rebuild can trust.

    `U.meas_name` is empty whenever you design from a live capture rather than a named
    saved set, which is the common case -- so every such profile showed "(not recorded)"
    and the automatic rebuild refused to touch it. The data is on disk either way, in the
    hidden session slot, so record that; and record a fingerprint of the IRs with it,
    because the session slot is overwritten by the next capture and rebuilding from
    whatever happens to be there now would be worse than refusing.
    """
    from . import store
    name = U.meas_name or _AUTOSAVE
    return {"source": name, "source_live": not bool(U.meas_name),
            "source_fingerprint": store.measurement_fingerprint(name)}


#: Every setting that determines the designed filters, by name. Stored with a profile so
#: it can be REBUILT faithfully, and hashed so a stale design cannot be saved under a new
#: name. Both used to be one hand-written tuple, which meant a new control had to be added
#: in two places and silently degraded one of them if you forgot.
DESIGN_SETTING_KEYS = (
    "realization", "par_phase", "target_sel", "max_boost", "strength", "curtain",
    "excess_fhi", "excess_fdw", "main_seat_boost", "pair_match", "modal_enabled",
    "lfmode_enabled", "lf_algo", "lfmode_xo",
)


def _design_settings() -> dict:
    """The design-determining settings as a plain dict, JSON-safe."""
    out = {k: getattr(U, k) for k in DESIGN_SETTING_KEYS}
    out["target"] = targets_name()          # by NAME: an index shifts if targets change
    out["algo_sel"] = dict(U.algo_sel or {})
    return out


def _restore_design_settings(meta: dict) -> bool:
    """Put the controls back to what produced a profile. True if anything was stored.

    Needed for an automatic rebuild to be faithful: without it a rebuild would use
    whatever the UI happens to be showing, quietly producing a *different* correction
    under the profile's name — worse than leaving the stale one alone.
    """
    d = meta.get("design") or {}
    if not d:
        return False
    from . import targets
    for k in DESIGN_SETTING_KEYS:
        if k in d:
            setattr(U, k, d[k])
    names = targets.names()
    if d.get("target") in names:             # by name, so it survives a reordering
        U.target_sel = names.index(d["target"])
    U.algo_sel = dict(d.get("algo_sel") or {})
    return True


def _design_signature() -> tuple:
    """The settings that determine the designed filters.

    Compared against the signature stored when the design ran, this says whether the
    corrections in memory still correspond to what the controls now show. Without it,
    changing an algorithm and pressing Save profile silently saves the PREVIOUS
    design - which is how three profiles named for three different algorithms ended up
    with byte-identical filters.

    Derived from `_design_settings()` so the two cannot drift apart.
    """
    d = _design_settings()
    return (tuple(sorted((k, repr(v)) for k, v in d.items())),
            U.meas_name, len(U.positions))


def _profile_stale(meta: dict) -> list[str]:
    """Which design modules have changed since this profile's filters were built.

    `["unknown"]` for a profile saved before the stamp existed: its filters were built by
    code that has since changed, we just cannot say which parts, and treating that as
    "probably fine" is how a stale filter set survives indefinitely.
    """
    from . import fingerprint as F
    code = meta.get("code") or {}
    if not code.get("modules"):
        return ["unknown"]
    if code.get("fingerprint") == F.design_fingerprint():
        return []
    return F.changed_since(code["modules"]) or ["unknown"]


_SIG_CACHE: dict[str, str] = {}


def _filter_signature(corrs: dict, lf_modes: dict | None = None) -> str:
    """Content hash of a correction's filters. Two profiles with the same signature are the same
    correction under two names.

    The LF mode-null drives are part of the correction and are hashed with it. They are separate
    FILES, and hashing only the per-channel FIRs made a design that had newly gained mode-nulling
    -- a different sound in the bass, several new filters, the mains newly high-passed -- report
    "byte identical to the previous correction". The signature has to cover everything that
    changes what comes out of the speakers, or it quietly argues against work that was done.
    """
    import hashlib
    h = hashlib.blake2s(digest_size=6)
    for ch, c in sorted(corrs.items()):
        h.update(str(ch).encode())
        h.update(np.asarray(c.fir, dtype=np.float64).tobytes())
    if lf_modes:
        h.update(b"|lf|")
        h.update(f"{lf_modes.get('crossover_hz')}|{lf_modes.get('delay_ms')}"
                 f"|{lf_modes.get('invert')}".encode())
        for ch, fir in sorted((lf_modes.get("firs") or {}).items()):
            h.update(str(ch).encode())
            h.update(np.asarray(fir, dtype=np.float64).tobytes())
    return h.hexdigest()


def _profile_sig(name: str) -> str:
    """A profile's filter signature, from its metadata or computed from its FIRs.

    Older profiles predate `filter_sig` being stored -- which is precisely the set that
    needed the duplicate warning, so reading it only from metadata made the warning useless
    exactly where it mattered. Computed once per profile and cached, because this is
    consulted from a render path.
    """
    if name in _SIG_CACHE:
        return _SIG_CACHE[name]
    from . import store
    sig = (store.profile_meta(name) or {}).get("filter_sig") or ""
    if not sig:
        try:
            corrs, _m = store.load_profile(name)
            sig = _filter_signature(corrs, (store.profile_meta(name) or {}).get("lf_modes"))
        except Exception:
            sig = ""
    _SIG_CACHE[name] = sig
    return sig


def _profile_twins(sig: str, exclude: str = "") -> list[str]:
    """Saved profiles whose filters are byte-identical to `sig`.

    This exists because four profiles on the author's own machine turned out to hold the
    SAME filters -- saved one after another from a single design with only the name changed,
    two of them named for a realization their metadata says they do not use. Switching
    between them audibly did nothing, which is exactly what was reported, and nothing in the
    app said so: the stale-design warning only fires when a design SETTING changes, and
    renaming is not a setting.
    """
    from . import store
    if not sig:
        return []
    out = []
    for nm in store.list_profiles():
        if nm == exclude or nm == _AUTOSAVE_PROFILE:
            continue
        if _profile_sig(nm) == sig:
            out.append(nm)
    return out


def _alignment_path() -> str:
    from .store import home
    import os as _os
    return _os.path.join(home(), "alignment.json")


def _save_alignment(rec: dict) -> None:
    """Persist the alignment as a record, not just the applied numbers.

    The delays live on the strips (that is what the engine reads), but WHEN it was taken and how
    well it went are what tell you whether to trust it later -- separate sound cards drift, so an
    alignment has an age. Best-effort: failing to write this must never fail the alignment.
    """
    import datetime
    import json
    try:
        solve = rec.get("solve") or {}
        out = {
            "taken_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "delays_ms": rec.get("delays_ms") or {},
            "reference": solve.get("reference"),
            "spread_ms": solve.get("spread_ms"),
            "residual_ms": solve.get("residual_ms"),
            "verify_ms": (rec.get("verify") or {}).get("spread_ms"),
            "attempts": rec.get("attempts"),
            "labels": {str(k): v for k, v in (rec.get("labels") or {}).items()},
            "passbands": rec.get("passbands") or [],
            "levels": (rec.get("levels") or {}).get("delta_db"),
            "pairs": {k: {kk: (round(vv, 3) if isinstance(vv, float) else vv)
                          for kk, vv in v.items()}
                      for k, v in (solve.get("pairs") or {}).items()},
        }
        with open(_alignment_path(), "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)
    except Exception:
        pass


def _load_alignment():
    import json
    try:
        with open(_alignment_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def alignment_age(rec) -> str:
    """"3 days ago" for the wizard's header, or "" when there is no record."""
    if not rec or not rec.get("taken_at"):
        return ""
    import datetime
    try:
        t = datetime.datetime.fromisoformat(rec["taken_at"])
    except Exception:
        return ""
    d = datetime.datetime.now() - t
    if d.days >= 2:
        return f"{d.days} days ago"
    hrs = int(d.total_seconds() // 3600)
    if hrs >= 1:
        return f"{hrs} hour{'s' if hrs != 1 else ''} ago"
    mins = int(d.total_seconds() // 60)
    return f"{mins} min ago" if mins >= 1 else "just now"


def _card_gains(eng, cfg) -> dict:
    """{device: hardware volume} for each output card of the routing, read on the PLAYER.

    Asked of the machine that owns the cards, not this one -- the whole point is to surface
    attenuation applied downstream of Antinode on the host driving the speakers.
    """
    try:
        info = eng.card_gains(cfg.output_devices())
        return info or {}
    except Exception:
        return {}


#: axis -> (label, [(value, short name, hint)]). Only axes with a real alternative.
def _target_axis():
    """The target-curve axis, built from the target list rather than hardcoded.

    Missing until now, which made the Lab unable to compare the one choice with the
    largest audible consequence: every candidate used whatever target the Correct tab
    happened to be set to. Descriptions come from targets.DESCRIPTIONS, so a new curve
    appears here for free.
    """
    from . import targets
    return ("target", "Target curve",
            [(n, n, targets.DESCRIPTIONS.get(n, "")[:110]) for n in targets.names()])


_SUITE_AXES_STATIC = [
    ("realization", "Filter design", [
        ("fir", "FIR", "16k-tap min-phase FIR + bounded excess phase (85 or 22 ms - see Phase window)"),
        ("parallel", "Parallel", "fixed-pole bank, magnitude only, zero latency"),
        ("parallel-phase", "Parallel+phase", "bank + excess phase on a measured budget"),
    ]),
    # FIR path only: the parallel phase variant uses a group-delay budget instead of a
    # windowed excess-phase kernel, so this axis does not reach it (see
    # _suite_permutations, which drops it there rather than reporting a false tie).
    ("excess_fdw", "Phase window", [
        ("cycles", "cycles", "3 cycles at 20 Hz -> 1 cycle at the reach (85 ms)"),
        ("erb", "auditory", "the ear's own duration per band, 1/(2*ERB(f)) (22 ms)"),
    ]),
    ("source_domain", "Source domain", [
        ("steady-state", "steady-state", "invert the full in-room response (shipping)"),
        ("direct-field", "direct-field", "flatten the DIRECT sound above the transition, "
                                        "crossfading to steady-state below it"),
    ]),
    ("refine", "Refinement", [
        ("erb-bounded", "on", "fold a verification sweep's residual back in (shipping)"),
        ("off", "off", "no measured-residual refinement"),
    ]),
    ("inversion", "Inversion", [
        ("", "unity-biased", "regularise toward 0 dB (shipping)"),
        ("kirkeby-zero", "toward-zero", "the textbook form, as a baseline"),
    ]),
    ("pair_match", "L/R matching", [
        (True, "on", "correct the interaural difference (shipping)"),
        (False, "off", "per-channel only"),
    ]),
    ("modal_enabled", "Modal decay", [
        (True, "on", "shorten ringing modes (shipping)"),
        (False, "off", "magnitude/phase only"),
    ]),
]


_SUITE_AXES_CACHE = None


def suite_axes():
    """The Lab's comparison axes, with the target-curve axis appended.

    Built on first use, not at import: the target axis is derived from the target list, and
    doing that at module top level coupled load order -- moving _target_axis to another module
    (the <1000-line split) broke the import because this ran before the def was bound. Lazy +
    cached removes the coupling; callers read suite_axes() instead of a module-level list.
    """
    global _SUITE_AXES_CACHE
    if _SUITE_AXES_CACHE is None:
        _SUITE_AXES_CACHE = _SUITE_AXES_STATIC + [_target_axis()]
    return _SUITE_AXES_CACHE


def _suite_name(perm: dict) -> str:
    """Label a permutation by what makes it DIFFERENT, so the shipping configuration
    reads as plain "FIR" rather than listing every default it happens to use.

    The default is the FIRST value listed for each axis in suite_axes(); realization is
    always named because it is the headline. This used to match the literal strings
    "unity-biased" and "on", which silently stopped working the moment an axis was added
    whose default was spelled anything else — the new phase window then labelled every
    row "phase:cycles", including the ones that were entirely stock.
    """
    parts = []
    for key, _lbl, vals in suite_axes():
        if key not in perm:
            continue
        short = next((n for v, n, _h in vals if v == perm[key]), str(perm[key]))
        if key == "realization":
            parts.append(short)
        elif len(U.suite_axes.get(key) or ()) > 1:
            # Name what VARIES in this comparison, not what differs from an arbitrary
            # first-listed value. With one target selected, labelling every row
            # "target:Harman" says nothing; with three it is the whole point.
            parts.append(f"{_lbl.split()[0].lower()}:{short}")
    return " / ".join(parts) or "default"


def _lab_key(perm: dict) -> str:
    """Cache identity for a candidate: the full combination, canonically.

    Deliberately NOT the display name. The label only mentions axes that vary in the
    current comparison, so "FIR" means one thing when the target axis has a single value
    and another when it has three - and a cache keyed on the label would then serve a
    design built for one target under a row asking for a different one.
    """
    return "|".join(f"{k}={v}" for k, v in sorted(perm.items(), key=lambda kv: kv[0]))



# ---- the desktop's own settings file ----------------------------------------------------------
#
# Moved here with the split: `settings.json` is a stored FACT about this machine, and the question
# of which machine owns each key is the one that keeps costing this project (AGENTS.md, "Where
# state lives"). `tests/test_state_ownership.py` reads `_save_settings` wherever it lives and makes
# every persisted key declare an owner.

def _apply_settings() -> None:
    from . import store
    s = store.load_settings()
    if not s:
        return
    # `resolve` rather than the bare setting: it falls back to OUR copy when the original has
    # moved, and -- only when nothing is remembered at all -- to the single stored calibration.
    # Both halves were reported on 2026-09-06, when the path went blank and Capture did nothing.
    # It never guesses between several: the wrong mic's curve is indistinguishable from the right
    # one until the room sounds wrong.
    from . import calibration as _cal
    U.cal_path = _cal.resolve(s.get("cal_path") or U.cal_path) or (s.get("cal_path") or U.cal_path)
    U.target_sel = s.get("target_sel", U.target_sel)
    U.n_channels = s.get("n_channels", U.n_channels)
    from . import layouts
    U.layout = s.get("layout") or layouts.infer(
        U.n_channels, s.get("bass_enabled", False), s.get("sub_channel", 2))
    U.loudness = s.get("loudness", U.loudness)
    U.loudness_ref = s.get("loudness_ref", U.loudness_ref)
    U.volume = s.get("volume", U.volume)
    U.makeup = s.get("makeup", U.makeup)
    U.listen_m = s.get("listen_m", U.listen_m)
    U.dist_override = {int(k): float(v) for k, v in (s.get("dist_override") or {}).items()}
    U.spl_ref = s.get("spl_ref", U.spl_ref)
    U.max_boost = float(s.get("max_boost", U.max_boost))
    if isinstance(s.get("driver"), dict):
        U.driver = {**U.driver, **{k: str(v) for k, v in s["driver"].items()}}
    U.pair_match = bool(s.get("pair_match", U.pair_match))
    U.lf_algo = s.get("lf_algo", U.lf_algo)
    U.realization = s.get("realization", U.realization)
    U.par_phase = float(s.get("par_phase", U.par_phase))
    U.remote_host = s.get("remote_host", U.remote_host)
    U.hw_host = (U.remote_host or "").strip()   # keep Routing synced with the active target host
    U.mic_on_player = bool(s.get("mic_on_player", U.mic_on_player))
    # When targeting a remote appliance, the appliance owns what is playing and which
    # profile is engaged -- restoring this desktop's local values at launch would flash
    # or impose stale local state onto the remote view before the first Transport poll.
    if not (U.remote_host or "").strip():
        U.play_mode = s.get("play_mode", "")
        # A profile that is no longer there is not an error to report -- it is a stale pointer to
        # forget. It can go missing in ways no delete handler can catch: removed by hand, removed on
        # another machine, or by a build whose delete did not persist the clearing.
        U.active_profile = s.get("active_profile", "")
        if U.active_profile:
            try:
                from . import store
                if U.active_profile not in store.list_profiles():
                    U.active_profile = ""
            except Exception:
                pass
    else:
        U.play_mode = ""
        U.active_profile = ""
    U.probe_max_dbfs = float(s.get("probe_max_dbfs", U.probe_max_dbfs))
    U.win_loopback = bool(s.get("win_loopback", U.win_loopback))
    U.auto_rebuild = bool(s.get("auto_rebuild", U.auto_rebuild))

    def match(names, val, default):
        return names.index(val) if val in names else default
    U.out_sel = match(U.out_names, s.get("out_name"), U.out_sel)
    U.in_sel = match(U.in_names, s.get("in_name"), U.in_sel)
    U.pcap_sel = match(U.in_names, s.get("pcap_name"), U.pcap_sel)
    U.pout_sel = match(U.out_names, s.get("pout_name"), U.pout_sel)


def _save_settings() -> None:
    from . import store

    def nm(names, sel):
        return names[sel] if 0 <= sel < len(names) else ""
    store.save_settings({
        "out_name": nm(U.out_names, U.out_sel), "in_name": nm(U.in_names, U.in_sel),
        "pcap_name": nm(U.in_names, U.pcap_sel), "pout_name": nm(U.out_names, U.pout_sel),
        "cal_path": U.cal_path, "target_sel": U.target_sel, "n_channels": U.n_channels,
        "layout": U.layout,
        "max_boost": U.max_boost, "pair_match": U.pair_match, "lf_algo": U.lf_algo,
        "driver": U.driver,
        "realization": U.realization, "par_phase": U.par_phase,
        "loudness": U.loudness, "loudness_ref": U.loudness_ref, "spl_ref": U.spl_ref,
        "volume": U.volume, "makeup": U.makeup, "listen_m": U.listen_m,
        "dist_override": {str(k): v for k, v in U.dist_override.items()},
        "remote_host": U.remote_host, "mic_on_player": U.mic_on_player,
        "play_mode": U.play_mode, "active_profile": U.active_profile,
        "probe_max_dbfs": U.probe_max_dbfs,
        "win_loopback": U.win_loopback, "auto_rebuild": U.auto_rebuild})


_STORE_CACHE_TS: float = 0.0
_STORE_CACHE_HOME: str = ""
_META_CACHE: dict = {}


def _refresh_store(force: bool = False) -> None:
    import time as _t
    from . import store
    global _STORE_CACHE_TS, _STORE_CACHE_HOME
    h = store.home()
    now = _t.monotonic()
    if not force and h == _STORE_CACHE_HOME and (now - _STORE_CACHE_TS) < 1.5 and (
            U.store_meas or U.store_profiles):
        return
    U.store_meas = [m for m in store.list_measurements() if m != _AUTOSAVE]
    U.store_profiles = [p for p in store.list_profiles() if p != _AUTOSAVE_PROFILE]
    _STORE_CACHE_HOME = h
    _STORE_CACHE_TS = now
    if force:
        _META_CACHE.clear()


def _cached_profile_meta(name: str) -> dict:
    """Read profile meta.json cached by (home, mtime) so 60 Hz renders do zero JSON parsing."""
    from . import store
    p = os.path.join(store.home(), "profiles", name, "meta.json")
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return {}
    key = (p, mt)
    hit = _META_CACHE.get(name)
    if hit and hit[0] == key:
        return hit[1]
    meta = store.profile_meta(name)
    _META_CACHE[name] = (key, meta)
    return meta

