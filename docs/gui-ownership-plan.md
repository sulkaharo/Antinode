# Refactor plan: put the engine's own state where every tab can see it

> **Revision 2, 2026-09-05.** Sanity-checked by a second model against the code and
> against `docs/agent-todo.md`. It falsified two load-bearing claims (1b and 1c) and
> four smaller ones; all are corrected below, with the wrong version stated rather
> than deleted. Revision 1 was not safe to execute.

Written 2026-09-05 from a structural comparison against CamillaGUI (`HEnquist/camillagui` @
`948c751`, `camillagui-backend` @ `3c75305`). Not yet folded into `docs/agent-todo.md`; if it is
accepted it becomes section H there, one box per step, with the evidence under each.

---

## 1. The finding this plan exists for

**Antinode already owns every mechanism CamillaGUI has. Each one reaches exactly one surface.**

CamillaGUI's `SidePanel` is a *sibling* of its tab component, not a child, so on all 8 tabs it
always shows engine state, capture rate, rate adjust, buffer level, clipped samples, DSP load,
volume, dirty flags, a live validation message, a config-vs-DSP diff and a log viewer.

Antinode puts each of those inside one tab, or behind an agent endpoint:

| Mechanism | Antinode has it at | Reaches |
|---|---|---|
| Servo: buffer level vs target, capture rate, rate adjust | `_servo_state()`, `remote.py:337` | `/agent/engine` only — **no user surface** |
| Signal-path problems | `path_problems()` → `/api/state` | **the phone** (`remote.html:144`); `Transport` has no field, so the desktop drops it |
| Running-config validation | `config_problems(live)`, `remote_agent.py:185` | `/agent/snapshot` only |
| Config diff, live vs intended | `configdiff.py` | `scripts/config-diff.py` only — zero other importers |
| Dirty / unsaved indicator | `U.hw_dirty` + the 3-state label, `gui_feat_routing.py:466` | Routing tab only |
| Continuous validation of an edit | `cfg.problems()` | one call site, `gui_feat_routing.py:426` |
| Chain with per-link *why* | `plan.Plan.describe()`, `plan.py:84` | agent text — zero GUI importers |

Measured: `U.tport` — the engine's own answer — is referenced in **2 of 8 tabs** (10 times in
`gui_feat_playback.py`, 4 in `gui_feat_routing.py`). The persistent chrome (`gui_imgui.py:596-621`)
shows `U.busy`, `U.status`, a progress bar and the target badge — all facts about *the desktop*.
The one audio fact it prints, `f"{U.fs // 1000} kHz / 24-bit"`, reads `U.fs`, which is assigned in
exactly one place: `gui_workers.py:108`, when a **measurement** is loaded. The header states the
rate of the last loaded measurement, not the rate the engine is capturing at.

So this is a plan about **placement and ownership, not about building machinery**. That does NOT
make the steps small — review found the two most visible ones (0a's servo block and 0b's chrome
strip) are real work, and two of the ownership items are decisions rather than tasks.

## 2. Non-goals, stated so they are not re-litigated

* **Not D7's namespace split.** `U.desktop` / `U.view` / `U.appliance` was measured and refused:
  153 fields, a very large diff, and `U.appliance.volume` is exactly as assignable as `U.volume`
  unless something refuses the write. D7's own conclusion — enforcement by contract, one field at a
  time — is what phases 1 and 2 follow.
* **Not a generic `setparam` endpoint.** CamillaGUI's `/api/setparam/{name}` passes straight to the
  DSP. Antinode's named endpoints exist so `export.config_problems` can refuse at the choke point
  (invariant 2z). Adopting the generic setter would be a regression.
* **No undo/redo.** It is free in CamillaGUI because the whole editable state is one immutable
  document. Here it would mean making `HardwareConfig` a document, and 153 fields say no.
* **Nothing in this plan changes the audio path.** It is entirely desktop rendering plus additive
  reporting fields. Nothing here needs ears.

## 3. The plan

### Phase 0 — one object that says what the engine is doing, and one place that draws it

Prerequisite for **3a only**. The first draft also made it a prerequisite for phase 1; it is not
(`Transport.profile` already exists), and doing so blocked the cheap items behind a deploy.

**0a. Widen `Transport` with facts the appliance already computes.**
`Transport` is **constructed in 12 places** (`gui_core.py:128,131,332,344`,
`runtime_local.py:228,306,336,343,344,364`, `runtime_remote.py:223,224`) — the first draft said two.
All are keyword-only, so a defaulted field is still cheap, but only two are *populating* builders:
`runtime_local.py:364` and `runtime_remote._transport_from`.

**And they do not agree.** `LocalRuntime.transport()` never sets `profile`, `programme` or
`volume_db`, so a desktop driving a LOCAL engine reads `Transport.profile == ""` forever. Any step
that reflects a field from `Transport` must either populate the local builder too or state that it
is remote-only.

* `path_problems: list` — already in the `/api/state` payload (`remote.py:429`), already rendered
  by the phone, silently dropped by the desktop.
* the servo block. `_servo_state()` (`remote_telemetry.py:279-286`) returns **`level`,
  `capture_rate`, `target`** — there is no `rate_adjust`; that name in `/agent/engine` is the
  config boolean `enable_rate_adjust`. Two caveats the first draft missed:
  * `target` needs the **live config** (`GetConfigJson`), because CamillaDSP 4.1.3 does not
    implement `GetTargetLevel`;
  * it is **per engine** (`PLAY.engines()` — mains card and sub card) while `/api/state` is one
    flat dict. Decide which engine, or key it by device.
  At the desktop's 4 Hz remote poll that is up to 8 websocket round trips a second plus a config
  fetch unless the service caches it. **This is not "one parse line" — it needs a cached snapshot
  on the service side.**
  Note `capture_rate` is the servo's *estimate* (47746 against a 48000 source, in B7). That is the
  right number for a servo readout and the wrong one to print where "48 kHz / 24-bit" used to be.

Backward/forward compatible by construction: `d.get(...)` returns `None` against an older
appliance, and an older desktop ignores unknown keys.

*Guard:* a round-trip test that every key `/api/state` emits and `Transport` declares survives
`_transport_from`. Break it by deleting one parse line and watch it go red.

⚠️ **This step needs a service deploy, which restarts `antinode-remote` — a gap in the user's
audio** (`pi-deploy.sh:64`). It is one of three such steps, not the only one — see §4. Ask first.

**0b. A persistent engine strip in the chrome.**
Drawn in `gui()` beside `_target_badge`, so it is on every tab: state, the engine's capture rate
(replacing the header's `U.fs` line, which is wrong today), buffer level against target, clipped
count, and `path_problems` when non-empty.

**This is not wiring, and the first draft called it that.** `_top_bar` positions text by measured
widths straight onto a draw list; the tab row is already sized against window width
(`gui_imgui.py:474-477` — eight tabs at 116 px to keep the row at 998); `_target_badge` is
deliberately absent on Correct/Lab/Diagnose (`gui_plots.py:459`), so "beside the badge on every tab"
conflicts with the badge's own design. `path_problems` entries are full sentences and will need
truncation. Budget layout work, not a one-liner.

*Guard:* a frame test using the existing `FakeImgui` recorder (`tests/test_routing_view.py:375`)
asserting the strip draws the values from a fake `Transport`; one asserting the header rate is no
longer sourced from `U.fs`; and — missing from the first draft — one asserting a **local**
`Transport` carries the fields the strip and the reflect contract need.

### Phase 1 — the ownership debts. **Rewritten after review; the first draft was wrong twice.**

`test_state_ownership.APPLIANCE_FACTS_STILL_ON_THE_DESKTOP` lists **eight**, not six
(`tests/test_state_ownership.py:70-85`) — `volume` and `makeup` are still persisted by
`_save_settings` (`gui_data.py:516`) even though both now adopt correctly. D7's "six" is stale
against the file.

The first draft of this plan claimed all of them were misfiled and could be deleted. **Two of those
claims were false**, and both are recorded here rather than quietly dropped.

**1a. `active_profile`, `play_mode` — the cheap one, and it stands.**
`engaged.json` is written by `_save_engaged` (`remote.py:563,649,667,672`) and `/api/state` emits
`profile` from `_load_engaged()` (`remote.py:416`). B3 already measured that `active_profile`
adopts correctly today. Work is the anti-revert half only: drop both keys from
`_save_settings`/`_apply_settings`.

Two things the first draft missed:
* `/api/state` emits `profile` but **not** `mode`; `running` is `PLAY.running()`, the engine's live
  state. Equivalent in steady state, not the same fact. Decide which one `play_mode` reflects.
* `play_headless` (`gui_imgui.py:679`, reached from `cli.py`) resumes from `U.play_mode` and
  `U.active_profile` **after** `_apply_settings()`. `pi-setup.sh` installs only `antinode-remote`,
  so this looks legacy — but deleting the keys orphans it. Confirm it is dead before, not after.

**1b. `loudness`, `loudness_ref` — NOT a misclassification. The first draft was wrong.**
The draft claimed these are profile metadata because `remote_play.py:371` reads
`meta.get("loudness")`. That is the **play-by-name** path (`/api/play`). The desktop's `/api/start`
composes `loudness=` from `U.loudness`/`U.loudness_ref` (`gui_workers.py:1438-1440,1459`), and the
appliance does **not** overlay it — `grep -n loudness src/corrector/remote.py` returns nothing.
`U.loudness` is also the design control written into profile meta on save and adopted from meta on
load (`gui_workers.py:596,660,794`).

So the field is genuinely **dual-owned** — AGENTS.md's "a field that is both is the bug" — and the
debt list classifies it correctly. Deleting the `settings.json` key removes only the
restore-at-launch half; the value still travels on every `/api/start`.

**And D3 already put this decision to the user and got no answer**: making the appliance own
loudness changes what plays when the two disagree, which is an audible change on their system.
**This item is therefore a question, not a task.** It needs an appliance-side overlay (or a refusal
of the request field), which is a deploy. Do not touch the committed test's classification.

**1c. `layout`, `n_channels` — the plan must resolve a contradiction the CODEBASE already has.**
The first draft said "already adopted; just stop restoring". That contradicts a verdict B3 recorded
explicitly (agent-todo.md, "What the round-trip test settled about ownership"):

> `layout` | does **not** adopt | **also correct**, and the first draft of this test asserted otherwise

with the reasoning that `U.layout` is a DESIGN preference — the layout the next correction is
designed *for* — while the layout the appliance is *playing* is its own `programme` state.
`test_no_write_on_render.py:175` sets `layout_chosen=True` for that reason, and the routing
autodetect honours `U.layout_chosen` (`gui_feat_routing.py:691`).

**But `_adopt_engine_layout` ignores `layout_chosen` entirely** (`gui_workers.py:82-94`): it
overwrites `U.layout`, `U.n_channels`, `U.bass_enabled` and `U.sub_channel`, and then calls
`_save_settings()` — **from the 3 s sources poller thread** (`gui_core.py:383`). So one owner says
the design preference is sacred and another silently replaces it and writes it to disk.

Regardless of which way the decision goes, **one thing here is unambiguously a bug**: a background
poller writing `settings.json` whenever the engine's answer changes is state written by an
observation, which is the rule at the top of CLAUDE.md. That half can be fixed without the decision.

Split into two boxes:
* **1c-i (no decision needed):** `_adopt_engine_layout` stops calling `_save_settings()`. The
  adopted value is a live view; persisting it is what makes it outlive the appliance that produced
  it.
* **1c-ii (decision needed):** does the design follow the engine, or is `layout_chosen` sacred?
  Both positions are argued in the repo with evidence. Whichever wins, the loser's code changes and
  B3's table gets struck through rather than silently contradicted (todo rule 3).

The draft also attributed *"switch to 5.1, restart, reverts to 2.1"* to layout staleness. B3
attributes that report to the profile path. **Unverified either way — do not state it as fact.**

*Guard for 1a and 1c-i:* each removal shrinks `APPLIANCE_FACTS_STILL_ON_THE_DESKTOP`, and
`test_the_debt_list_is_honest` confirms a removed key is gone rather than renamed. One field per
commit.

### Phase 2 — generalise the reflect contract, after phase 1 and not before

Volume and makeup already implement it by hand. The gate is coarse: `gui_feat_playback.py:675` uses
`imgui.is_any_item_active()` — *any* widget anywhere in the app suppresses adoption. CamillaGUI's
shape is per-control: an origin flag set only by that control's own change handler, plus a poll
hold-off after a local write (`volumebox.tsx:100-118`).

Extract one helper carrying the contract — reflect while this control is idle, write only on a real
edit — **from the three or four real cases phase 1 produces**, not designed up front. That ordering
is the D1/D7 lesson: the protective form is behavioural, and it is extracted, not invented.

*Guard:* `test_no_write_on_render.py` already asserts the "does not write" half generally. Add the
"does reflect" half: render against an appliance that disagrees and assert the control shows the
appliance's value.

### Phase 3 — promote the two agent-only instruments to user surfaces

**3a. "Differs from the engine".** `configdiff.py` exists and is imported only by a CLI script.
Joining it to `/agent/config` behind a chrome badge plus a diff view is the single change that would
have made all six historical reports self-diagnosing — "the web remote shows 5.1 active, the Mac
keeps showing the 2.1 one" *is* "GUI ≠ engine", which CamillaGUI shows as a permanent ⚠️.

**3b. The chain, as a picture.** `Plan.describe()` already yields per-link device, params and *why*,
and `verify()` already names the link carrying something else. One row per link in Diagnose, red on
the diverging link. CamillaGUI spends 871 lines plotting a pipeline that never leaves CamillaDSP;
Antinode's chain — bus → tee → three fan-outs → two engines → two cards — is the longer and more
failure-prone one, and has no picture at all.

### Phase 4 — independent, small, do in any order

* Serve render policy from the appliance (fader range and max are hard-coded `-60.0, 0.0` at
  `gui_feat_playback.py:680`; CamillaGUI treats them as `volume_range`/`volume_max` in
  `/api/guiconfig`).
* Load-time provenance: CamillaGUI's `/api/getstartconfig` returns `source ∈ dsp|active|default` and
  prints "Loaded from DSP". `_restore_session` (`gui_imgui.py:205`) says nothing about where its
  numbers came from.
* A log tail in Diagnose. journald is pinned volatile, so the interesting window is the last few
  minutes — which is exactly what a viewer is for.

## 4. Sequencing and risk

```
0a ──► 0b ──┬──► 1a ─┐
            │        ├──► 2
            ├──► 1b ─┤
            ├──► 1c ─┘
            └──► 3a
                 3b, 4  (independent)
```

* **Steps that interrupt playback** (each needs `pi-deploy.sh`, which restarts `antinode-remote`
  — `pi-deploy.sh:64`): **0a**, **1b's real fix**, and **phase 4's "serve render policy"**. The
  first draft claimed 0a was the only one. Ask before each.
* **Phase 0 is NOT a prerequisite for phase 1.** `Transport.profile` already exists, so 1a and
  1c-i can be done first and need no deploy. The first draft blocked the three cheap items behind
  the expensive one.
* 3a and 3b are genuinely desktop-only: `configdiff.py` fetches over HTTP (`configdiff.py:187-205`)
  and `Plan.describe()` is already emitted by `/agent/snapshot` as `plan.links`
  (`remote_agent.py:147`). Neither needs an appliance change.
* Phase 2 must come after at least two of phase 1, or the helper is designed rather than extracted.
* Every step is guarded by tests that already exist or by a frame test using the existing fake;
  each new guard is run by name and broken to confirm it goes red, per CLAUDE.md rule 5.

## 5. Where Antinode is ahead, and must not regress

* The config choke point refuses; CamillaGUI's parameter channel passes through.
* The target badge — naming which machine a tab acts on. CamillaGUI has no need for it and no
  equivalent.
* The Routing tab's three-state save label already beats CamillaGUI's two booleans: it separates
  blocking `problems()` from non-blocking `warnings()` and says *why* a save is not happening.
  **Phase 0b and 3a are that contract lifted out of one tab, not a new idea.**
* Frame tests that render every tab against a disagreeing appliance. CamillaGUI's frontend tests
  cover pure functions only; nothing renders.

## 6. Hazard at the time of writing

A second agent session was editing this working tree concurrently (`remote.py`, `remote_play.py`,
`runtime_local.py`, `tests/test_state_ownership.py` uncommitted at 09:38 on 2026-09-05) and
deploying to the appliance. Phase 1 touches `test_state_ownership.py` and phase 0a touches
`remote.py` and `runtime_remote.py` — all files that session had open. **Confirm that work has
landed before starting.** See `.claude/todo-hold`.
