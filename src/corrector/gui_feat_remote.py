"""The Remote tab and its private helpers, split out of gui_imgui.

One feature module. Shared helpers (U/RT, widgets, workers used by other tabs) are imported
from gui_imgui, which is fully loaded by the time the tab is first rendered -- the dispatch in
_tab_defs imports this module lazily, so there is no load-time cycle. Moved verbatim; behaviour
is unchanged.
"""
from __future__ import annotations


from .gui_imgui import (
    _profile_compare_worker, _profile_sync_worker,  # shared helpers, resolved at render time (no cycle)
    U, _bg, _bullet, _channel_device, _discover_worker, engine_routing,
    _host_info_worker, _labeled_combo,
    _load_alignment, _mic_host, _primary, _save_settings, _secondary, _section,
    _set_engine_host, _split_measurement, _sync_worker, alignment_age)


def _tab_remote(imgui, implot, C) -> None:
    """Every remote decision in one place: what is on the network, and who does what.

    These controls used to be sprinkled through Measure and Playback, which made the split
    setup read as a handful of unrelated options rather than one arrangement. There are really
    only two questions -- which machine drives the speakers, and which one has the microphone
    -- and this is where both are answered.
    """
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled(
        "This tab is for running Antinode across more than one machine. Another instance -- a "
        "Raspberry Pi wired to your speakers, say -- runs 'corrector remote --lan'; this one "
        "finds it and drives it, so you measure and design here while the sound comes out "
        "there. If you only use one computer, nothing here needs touching.")
    imgui.pop_text_wrap_pos()
    imgui.spacing()
    _section(imgui, C, "Antinode instances on this network")
    if U.hosts_busy:
        imgui.text_disabled("scanning...")
    elif _primary(imgui, C, "Scan the network", imgui.ImVec2(200, 28)):
        _bg(_discover_worker)
    imgui.same_line()
    imgui.text_disabled("finds hosts running 'corrector remote --lan'")

    imgui.spacing()
    # This computer is always an option and is always reachable, so it is listed as a peer
    # rather than being implied by an empty field.
    engine_remote = bool((U.remote_host or "").strip())
    rows = [("", "this computer", "local", "always available")]
    for h in U.hosts_found:
        rows.append((h["address"], h.get("hostname") or h["address"],
                     f"v{h.get('version', '?')}",
                     f"{h.get('running') or 'idle'}, {h.get('profiles', 0)} profiles"))
    if engine_remote and not any(r[0] == U.remote_host.strip() for r in rows):
        # Configured but not seen by this scan: keep it visible rather than appearing to have
        # silently dropped the user's host.
        rows.append((U.remote_host.strip(), U.remote_host.strip(), "?", "not found by scan"))

    for addr, name, ver, note in rows:
        engine_here = (addr == (U.remote_host or "").strip())
        mic_here = (addr == _mic_host())
        tags = []
        if engine_here:
            tags.append("AUDIO ENGINE")
        if mic_here:
            tags.append("MICROPHONE")
        label = f"{name}   {ver}   {note}"
        if tags:
            label += "   [" + " + ".join(tags) + "]"
        if (_primary if tags else _secondary)(
                imgui, C, f"{label}##inst{addr or 'local'}", imgui.ImVec2(-1, 24)):
            _set_engine_host(addr)
    _profile_sync_panel(imgui, C)
    if U.hosts_msg:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("success") if U.hosts_found else C("warning"), U.hosts_msg)
        imgui.pop_text_wrap_pos()

    imgui.spacing()
    _section(imgui, C, "Which instance does what")
    choices = [(addr, name) for addr, name, _v, _n in rows]

    # Audio engine: playback AND the measurement sweep. One role, because both mean "the
    # machine wired to the speakers" -- splitting them would invite a setup where the sweep
    # comes out of different speakers than the music.
    imgui.text_disabled("AUDIO ENGINE   (plays music and the measurement sweep)")
    cur = next((i for i, (a, _n) in enumerate(choices)
                if a == (U.remote_host or "").strip()), 0)
    imgui.set_next_item_width(340)
    ch, cur = imgui.combo("##engine", cur, [n for _a, n in choices])
    if ch:
        _set_engine_host(choices[cur][0])

    # Microphone: only this computer or the engine host. measure_split captures locally, and
    # the single-machine path captures on the engine -- a third machine is not a path that
    # exists, so it is not offered.
    imgui.text_disabled("MICROPHONE   (records the measurement sweep)")
    mic_opts = [("", "this computer")]
    if engine_remote:
        eng_name = next((n for a, n in choices if a == U.remote_host.strip()),
                        U.remote_host.strip())
        mic_opts.append((U.remote_host.strip(), eng_name))
    mcur = next((i for i, (a, _n) in enumerate(mic_opts) if a == _mic_host()), 0)
    imgui.set_next_item_width(340)
    ch, mcur = imgui.combo("##mic", mcur, [n for _a, n in mic_opts])
    if ch:
        U.mic_on_player = bool(mic_opts[mcur][0])
        U.refresh()
        _save_settings()

    imgui.spacing()
    imgui.push_text_wrap_pos(0.0)
    if not engine_remote:
        imgui.text_disabled(
            "Everything runs on this computer. Scan above and pick a host as the audio engine "
            "to drive speakers from another machine - a Raspberry Pi wired to your system, "
            "typically - while designing here.")
    elif _split_measurement():
        imgui.text_colored(C("accent"),
                           "Split setup: the host drives the speakers and plays the sweep; "
                           "this computer records it, so the calibration mic stays plugged "
                           "in here. Inter-channel timing is exact (one stream on the host's "
                           "clock) and the trigger offset and clock drift are measured.")
    else:
        imgui.text_colored(C("accent"),
                           "The host both plays and records, so the calibration mic must be "
                           "plugged into it. Play and capture share one clock, which is the "
                           "most accurate arrangement when the mic can reach that machine.")
    imgui.pop_text_wrap_pos()

    if engine_remote:
        _sync_wizard(imgui, C)
        imgui.spacing()
        _section(imgui, C, "Connection")
        imgui.set_next_item_width(300)
        # Committed when the edit is FINISHED -- Enter, or clicking away -- never per keystroke.
        # Each commit points the engine at that address and asks it for its devices, so typing
        # "antinode.local" used to select fourteen hosts in turn, none of which existed, and pay a
        # full mDNS timeout for each: the window froze between every letter. The half-typed names
        # were also SAVED, so an interrupted edit left the appliance pointed at a fragment.
        if U.host_edit is None:
            U.host_edit = U.remote_host or ""
        ch, U.host_edit = imgui.input_text("address##rh", U.host_edit,
                                           int(imgui.InputTextFlags_.enter_returns_true))
        if ch or imgui.is_item_deactivated_after_edit():
            _set_engine_host(U.host_edit)
            U.host_edit = None      # back to mirroring the committed host
        info = U.host_info
        if info is None:
            imgui.text_disabled("checking...")
        elif not info.get("reachable"):
            imgui.text_colored(C("danger"), f"cannot reach it: {info.get('error', '')}")
        else:
            imgui.text_colored(C("success"),
                               f"{info.get('hostname', '?')}  protocol {info.get('protocol')}"
                               f"  {len(info.get('features') or [])} features")
            imgui.text_disabled("  " + ", ".join(sorted(info.get("features") or [])))
        imgui.same_line()
        if _secondary(imgui, C, "Re-check", imgui.ImVec2(100, 22)):
            _bg(_host_info_worker)
        imgui.text_disabled(f"devices seen there: {len(U.devices)}")
def _wiring_lines(cfg) -> list:
    """One line per output: its role and the PHYSICAL device+channel it comes out of.

    The sync wizard aligns outputs but never said which amp/speaker to connect where -- so with
    a merged multi-card device (outputs 1-2 on one DAC, 3-4 on the next) the user could not tell
    which jack drives which speaker. _channel_device maps each output to the owning member card
    and the channel within it.
    """
    lines = []
    for st in sorted(cfg.strips, key=lambda s: s.out):
        name = st.name or st.role.upper()
        muted = " (muted)" if getattr(st, "mute", False) else ""
        lines.append(f"Output {st.out + 1} -> {name}{muted}:  "
                     f"connect to {_channel_device(cfg, st.out)}")
    return lines


def _sync_wizard(imgui, C) -> None:
    """Align two playback devices at the listening seat, acoustically.

    The flow the user asked for: the Pi plays a sweep from each output, the laptop on the
    sofa records it, and the delay that makes them arrive together is computed here and
    written back to the Pi. It is a focused use of the split measurement -- no patch cables,
    because aligning at the ear (device latency plus speaker distance) is the alignment that
    actually matters, and only a microphone in the room can measure it.
    """
    imgui.spacing()
    _section(imgui, C, "Sync playback devices (align at your seat)")

    # Only meaningful when the mic is HERE and the speakers are THERE: the sofa flow.
    if not _split_measurement():
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled(
            "Set the microphone to 'this computer' above to use this: it plays a sweep from "
            "each output on the host and records it here, so you sit at your listening spot "
            "with the laptop while it measures. With the mic on the host there is nothing to "
            "carry to the seat.")
        imgui.pop_text_wrap_pos()
        return

    # The ENGINE's routing: this wizard aligns the machine that drives the speakers, so the wiring
    # lines and the passbands it lists have to be that machine's. With the Routing tab showing this
    # Mac, it was describing the Mac's outputs while measuring the Pi's.
    cfg = engine_routing(cached_ok=True) or (U.hw if not (U.remote_host or "").strip() else None)
    n_out = cfg.outputs if cfg is not None else 0
    if n_out < 2:
        imgui.text_disabled("needs at least two output channels to align - set up the "
                            "routing (a 2.1 or a merged multi-card device) first")
        return

    # The panel is only the doorway: the wizard itself is a MODAL, because it has five steps, a
    # per-output table and diagnosis text that runs to several sentences -- none of which fits a
    # 360 px side panel, and a thin progress bar has nowhere to put the reason something failed.
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled(
        f"Aligns the {n_out} outputs of the configured routing so a bass note and its mains "
        "content reach your seat together -- essential when the sub is on a second sound card "
        "with its own latency and distance.")
    imgui.pop_text_wrap_pos()
    if U.alignment is None:
        U.alignment = _load_alignment()
    age = alignment_age(U.alignment)
    if age:
        a = U.alignment
        imgui.text_disabled(f"last aligned {age}"
                            + (f"  -  spread was {a.get('spread_ms')} ms" if a.get("spread_ms")
                               is not None else ""))
        # Separate cards drift, so an old alignment is a real caveat rather than a detail.
        if "day" in age:
            imgui.text_colored(C("warning"),
                               "separate sound cards drift; consider re-running it")
    if _primary(imgui, C, "Align outputs...", imgui.ImVec2(200, 28)):
        U.sync_step, U.sync_msg, U.sync_result, U.sync_record = 1, "", None, None
        U.sync_step_name, U.sync_progress = "", ""
        imgui.open_popup("Align outputs##syncmodal")
    _sync_modal(imgui, C, cfg, n_out)


#: The wizard's steps, in order, with what each one does. Drawn as a checklist so it is obvious
#: what has happened, what is happening, and what is still to come -- including that the timing
#: gets VERIFIED by measuring again, which is the part users would otherwise not expect.
_SYNC_STEPS = (
    ("levels", "Check levels", "a short burst per output, to catch a dead or quiet channel"),
    ("sweep", "Sweep", "one sweep per output, through the crossovers"),
    ("solve", "Solve", "compare each pair where their frequency ranges overlap"),
    ("verify", "Verify", "measure again with the delays applied, to prove it worked"),
    ("done", "Done", ""),
)


def _sync_modal(imgui, C, cfg, n_out) -> None:
    """The alignment wizard: a big modal with a step checklist, live progress and room to explain."""
    io = imgui.get_io()
    imgui.set_next_window_size(imgui.ImVec2(min(720.0, io.display_size.x - 80.0),
                                            min(560.0, io.display_size.y - 80.0)),
                               imgui.Cond_.appearing)
    if not imgui.begin_popup_modal("Align outputs##syncmodal")[0]:
        return
    running = U.sync_step == 2
    done = U.sync_step == 3
    rec = U.sync_record or {}

    # -- the checklist ---------------------------------------------------------
    cur = U.sync_step_name or ("levels" if running else "")
    order = [k for k, _t, _d in _SYNC_STEPS]
    reached = order.index(cur) if cur in order else -1
    for i, (key, title, detail) in enumerate(_SYNC_STEPS):
        if key == "done":
            continue
        if done and rec:
            mark, col = ("[x]", "success") if i < max(reached, 0) or rec.get("ok") else \
                        ("[!]", "danger") if i == reached else ("[ ]", "muted")
        elif i < reached:
            mark, col = "[x]", "success"
        elif i == reached:
            mark, col = "->", "accent"
        else:
            mark, col = "[ ]", "muted"
        imgui.text_colored(C(col), f" {mark}  {title}")
        if detail:
            imgui.same_line()
            imgui.text_disabled(f"   {detail}")
    imgui.separator()

    if U.sync_step == 1:
        _sync_intro(imgui, C, cfg)
    elif running:
        imgui.text_disabled(U.sync_progress or "working...")
        # "preparing" is a real multi-second phase (the host restarts its engines on a measurement
        # config), so it is named rather than shown as a progress bar sitting at zero.
        stage = U.meas_monitor.get("stage", "")
        if stage == "preparing":
            imgui.text_colored(C("accent"),
                               "preparing the host: switching its engines into measurement mode")
            imgui.progress_bar(-1.0 * imgui.get_time(), imgui.ImVec2(-1, 20), "please wait")
        else:
            imgui.progress_bar(float(U.meas_monitor.get("play_frac", 0.0)),
                               imgui.ImVec2(-1, 20),
                               {"levels": "playing test bursts", "sweep": "sweeping",
                                "solve": "analysing", "verify": "verifying"}.get(cur, "working"))
        peak = float(U.meas_monitor.get("in_peak", 0.0))
        imgui.text_disabled(f"microphone peak: {peak:.3f}"
                            + ("   (nothing is reaching the mic yet)" if peak < 1e-4 else ""))
        imgui.spacing()
        imgui.text_disabled("Sit still where you listen -- movement during a sweep shows up as a "
                            "timing error.")
    elif done:
        _sync_results(imgui, C, rec)

    imgui.separator()
    if running:
        imgui.text_disabled("measuring... (this runs the speakers on the host and records here)")
    else:
        if _secondary(imgui, C, "Close##syncclose", imgui.ImVec2(110, 28)):
            U.sync_step = 0
            imgui.close_current_popup()
        if done and rec.get("ok") is False:
            imgui.same_line()
            if _primary(imgui, C, "Try again##syncretry", imgui.ImVec2(140, 28)):
                U.sync_step, U.sync_msg, U.sync_record = 1, "", None
    imgui.end_popup()


def _sync_intro(imgui, C, cfg) -> None:
    """What the user must do before it starts, and what it will do."""
    imgui.push_text_wrap_pos(0.0)
    imgui.text_colored(C("accent"),
                       "Sit where you listen and hold the laptop at ear height, its measurement "
                       "microphone pointing at the speakers. Stay still until it finishes -- it "
                       "will play bursts, then a sweep from each output, then measure again to "
                       "check the result.")
    imgui.spacing()
    imgui.text_disabled("WIRING -- connect each amp/speaker to:")
    for ln in _wiring_lines(cfg):
        _bullet(imgui, ln)
    imgui.spacing()
    # The passband per output, because it explains WHERE each pair gets compared -- and a channel
    # that shares no band with any other is the one case that cannot be aligned at all.
    try:
        from . import passbands
        imgui.text_disabled("FREQUENCY RANGE per output (pairs are compared where they overlap):")
        for ln in passbands.describe(cfg.strips, U.fs):
            _bullet(imgui, ln)
    except Exception:
        pass
    imgui.pop_text_wrap_pos()
    imgui.separator()
    # The MICROPHONE is picked here, not just displayed. It was read-only, which meant discovering
    # the wrong mic was selected sent you to another tab and back -- and a measurement mic is very
    # often plugged in only when it is time to measure, so Refresh has to be here too.
    imgui.begin_group()
    _, U.in_sel = _labeled_combo(imgui, "Measurement microphone", U.in_sel, U.in_names, 320)
    imgui.end_group()
    imgui.same_line()
    imgui.begin_group()
    imgui.text_disabled(" ")                      # spacer, to line up with the combo
    if _secondary(imgui, C, "Refresh##syncmic", imgui.ImVec2(90, 22)):
        U.refresh(rescan=True)
    imgui.end_group()
    # Deliberately NO level meter here: U.level is the ENGINE's capture level (the host's program
    # input), not this laptop's microphone, so showing it beside a mic picker would be a confident
    # lie. The level-check step measures the actual microphone a moment later and reports per output.
    imgui.spacing()
    if not U.in_names:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("danger"),
                           "No input device is available on this computer. Connect the measurement "
                           "microphone and press Refresh -- the alignment records here while the "
                           "speakers play on the host, so it cannot run without one.")
        imgui.pop_text_wrap_pos()
        return
    # HOW LOUD it is allowed to get. The auto-range starts quiet and stops as soon as every output
    # clears the room noise by enough to measure, so this is a ceiling and not a volume -- but the
    # ceiling is what a quiet system runs into, and it used to be a constant with no way to say
    # "my speakers need more than that".
    from .sweep import reachable_max_dbfs
    from .sync import PROBE_START_DBFS
    top = reachable_max_dbfs()
    imgui.set_next_item_width(240)
    ch, val = imgui.slider_float("loudest test level (dBFS)##syncmax",
                                 float(U.probe_max_dbfs), -24.0, top, "%.0f")
    if ch:
        U.probe_max_dbfs = max(-24.0, min(float(val), top))
        _save_settings()
    imgui.push_text_wrap_pos(0.0)
    imgui.text_disabled(
        f"It starts at {PROBE_START_DBFS:.0f} dBFS and goes no louder than it must. Raise this if "
        f"the check says an output is too quiet while the amplifier is already up: the bursts are "
        f"swept, so {top:.0f} dBFS is where their peaks reach full scale and nothing louder exists "
        f"to ask for. Lower it if it startles you.")
    imgui.pop_text_wrap_pos()
    imgui.spacing()
    if _primary(imgui, C, "Start", imgui.ImVec2(160, 30)):
        U.sync_step = 2
        _bg(_sync_worker)


def _sync_results(imgui, C, rec) -> None:
    """Levels, delays, the verification verdict, and -- when it failed -- why."""
    lv = rec.get("levels") or {}
    if lv.get("problems"):
        imgui.text_colored(C("danger"), "LEVELS -- fix these first:")
        imgui.push_text_wrap_pos(0.0)
        for p in lv["problems"]:
            _bullet(imgui, p)
        imgui.pop_text_wrap_pos()
    elif lv.get("notes"):
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("success"), "Levels: " + " ".join(lv["notes"]))
        imgui.pop_text_wrap_pos()

    solve = rec.get("solve") or {}
    if solve.get("order"):
        imgui.spacing()
        ok = bool(rec.get("ok"))
        imgui.text_colored(C("success") if ok else C("warning"),
                           f"Measured spread at the seat: {solve.get('spread_ms', 0.0):.2f} ms"
                           + (f"   (pairs agree to {solve.get('residual_ms', 0.0):.2f} ms)"
                              if solve.get("residual_ms") is not None else ""))
        for ch, label, ms in solve["order"]:
            ref = "  <- reference (everything waits for this one)" \
                if ch == solve.get("reference") else ""
            imgui.text_disabled(f"   {label}: delay {ms:.2f} ms{ref}")
        # Per-pair evidence: which band each comparison used and how well it correlated. This is
        # what turns "it did not work" into something diagnosable.
        pairs = solve.get("pairs") or {}
        if pairs and imgui.collapsing_header("How each pair was compared##syncpairs"):
            for k, r in pairs.items():
                band = r.get("band_hz") or ("?", "?")
                flag = "" if r.get("used") else "   (ignored: too little in common)"
                pol = "   POLARITY INVERTED" if r.get("inverted") else ""
                imgui.text_disabled(
                    f"   outputs {k}: {band[0]:.0f}-{band[1]:.0f} Hz, "
                    f"lag {r.get('lag_ms', 0.0):+.2f} ms, match {r.get('coherence', 0.0):.2f}"
                    f"{flag}{pol}")
    ver = rec.get("verify")
    if ver:
        imgui.spacing()
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("success") if ver.get("ok") else C("warning"), ver.get("note", ""))
        imgui.pop_text_wrap_pos()
    if rec.get("attempts"):
        imgui.text_disabled(f"attempts: {rec['attempts']} of {3}")
    if U.sync_msg:
        imgui.spacing()
        imgui.push_text_wrap_pos(0.0)
        imgui.text_colored(C("success") if rec.get("ok") else C("danger"), U.sync_msg)
        imgui.pop_text_wrap_pos()


def _profile_sync_panel(imgui, C) -> None:
    """Get this machine's profile library onto the appliance.

    Designs are made here and pushed to PLAY, and a push that plays does not store -- so an
    appliance in daily use held one profile from July while the correction it was actually running
    had no name at all. Its remote offered that stale design as the only thing it could see:
    "the profile picker doesn't seem to work and looks to me like it's hardcoded to an old
    profile". It was not hardcoded; it was the whole library.

    One-way and additive. A profile only the appliance has is listed and left alone, because the
    alternative is a button that can delete someone's work.
    """
    host = (U.remote_host or "").strip()
    if not host:
        return
    imgui.spacing()
    _section(imgui, C, "Profiles on the appliance")
    cmp_ = U.profile_cmp or {}
    if not cmp_:
        imgui.text_disabled("  compare to see what this machine has that the appliance does not")
    else:
        send = sorted(n for n, st in cmp_.items() if st in ("a", "differ"))
        same = sorted(n for n, st in cmp_.items() if st == "same")
        theirs = sorted(n for n, st in cmp_.items() if st == "b")
        imgui.text_disabled(f"  {len(same)} already there, {len(send)} to send"
                            + (f", {len(theirs)} only on the appliance" if theirs else ""))
        for n in send[:8]:
            imgui.text_colored(C("accent"), f"  -> {n}")
        if len(send) > 8:
            imgui.text_disabled(f"  ...and {len(send) - 8} more")
        for n in theirs[:4]:
            imgui.text_disabled(f"  (kept on the appliance only: {n})")
    if _secondary(imgui, C, "Compare libraries##pcmp", imgui.ImVec2(220, 26)):
        _bg(_profile_compare_worker)
    imgui.same_line()
    n_send = sum(1 for st in (cmp_ or {}).values() if st in ("a", "differ"))
    if n_send and _primary(imgui, C, f"Send {n_send} profile(s)##psync", imgui.ImVec2(220, 26)):
        _bg(_profile_sync_worker)
    if U.profile_sync_msg:
        imgui.push_text_wrap_pos(0.0)
        imgui.text_disabled(U.profile_sync_msg)
        imgui.pop_text_wrap_pos()
