# Antinode architecture — a development manual

For anyone (human or agent) picking this codebase up cold. It says what the pieces are, why
they are shaped that way, which rules are load-bearing, and where past mistakes are buried so
they are not made twice. The package is `corrector`; the product is **Antinode**: DIY
mixed-phase room correction — measure a room with a calibrated mic, design correction filters,
play through them via CamillaDSP — on a desktop, or split between a desktop and a headless
Raspberry Pi.

> **Read [../AGENTS.md](../AGENTS.md) first.** It is the shorter entry point, and it carries the
> load-bearing invariants and the working rules. It also corrects this document where it has gone
> stale: this manual predates the loopback tee (`linux/antinode-tee.c`, `tee.py`), `devices.py`,
> and the per-output-card engine group (`playback.py:PlaybackService`), so its "exactly one
> `Camilla` instance per process" rule is superseded on multi-card systems. Fix this document when
> you change the architecture — it went stale because nobody did.

Companion documents: [backlog.md](backlog.md) (wanted-but-not-started, with context),
[from-drc.md](from-drc.md) (the DRC-derived work list and its outcomes),
[psychoacoustic-licensing.md](psychoacoustic-licensing.md) (what may legally ship),
[patent-watch.md](patent-watch.md) / [patent-workarounds.md](patent-workarounds.md).

---

## 1. The one-paragraph mental model

Everything is a pipeline with a seam in the middle:

```
Measure ──► Design ──► Profile ──► Compile ──► CamillaDSP engine ──► speakers
(sweep,      (pure       (saved      (YAML        (separate GPLv3
 mic, IRs)    NumPy)      filters)    config)      process, real-time)
```

The Python code never touches a sample in real time. It measures, computes filters, writes a
CamillaDSP YAML config plus FIR wav files, and supervises the engine process over its
websocket. Real-time audio is entirely CamillaDSP's job. Consequently almost every bug in
this project is either **numerics** (design), **config generation** (compile), or
**process/state supervision** (who owns the engine, what happens on restart) — and the fix
for the third category has been, repeatedly, to have exactly one owner.

## 2. Process topology

There are at most three processes, and the UI is always a client:

```
┌────────────────────┐   HTTP + NDJSON    ┌──────────────────────────────┐
│  GUI (imgui)       │ ─────────────────► │  audio service (remote.py)   │
│  gui_imgui.py      │   loopback or LAN  │  owns Camilla() + store      │
│  holds a Runtime   │                    │        │ spawn/supervise      │
└────────────────────┘                    │        ▼                      │
        also: cli.py, phone browser       │  camilladsp (Rust, GPLv3)    │
                                          └──────────────────────────────┘
```

* **`runtime.py`** is the seam. One `Runtime` protocol; `LocalRuntime` (in-process calls)
  and `RemoteRuntime` (HTTP client) implement it. `make(address)` decides which. The GUI's
  only entry point is `RT()` in `gui_imgui.py` — it must stay the *only* place that decides
  local vs remote.
* **Local is remote too.** On launch the GUI starts (or adopts) a local `remote.py` service
  via `service.py` and talks to it over 127.0.0.1 — the same API a Pi serves. Reason: the
  networked path must be the one exercised every session, or it rots; and the engine outlives
  a crashed UI. `LocalRuntime` remains as the in-process fallback when the service will not
  start (`ANTINODE_NO_SERVICE=1` forces it), because not playing music is worse than
  architectural purity.
* **The service binds loopback unless `--lan`.** The API has no authentication; `--lan` is
  the explicit decision to expose it (Pi appliance, phone remote). Discovery probes are only
  answered when shared.
* **One `Camilla` engine per OUTPUT CARD**, owned by `playback.PlaybackService`. This said "exactly one per process" until multi-card support arrived; a card is a clock domain, with its own crystal drifting tens of ppm against every other, and ALSA `type multi` does no compensation. The rule that survives is that a caller names *what it wants playing*, never how many engines that is. Two instances of the SAME engine was a
  real bug class (GUI and remote each owned one). `Camilla._reap_others()` plus a PID file
  guarantee at most one engine process survives a `start()`.
* **The engine is never bundled.** CamillaDSP is GPLv3, Antinode is Apache-2.0. `engine.py`
  (stdlib-only) downloads the pinned release to `~/.corrector/bin` at first need; `install.py`
  does the same at install time (deliberately duplicated — install.py may not import the
  package; a test pins the versions equal).

### Rules at the seam (enforced by `tests/test_runtime.py`, which runs every test against BOTH implementations)

1. **Errors are returned, not raised.** `Transport.error`, `MeasureResult.error/.cancelled`,
   functions returning `""` or a reason string. A remote call can always fail; the local
   implementation is not allowed a stronger contract.
2. **Long operations are jobs.** `start_measure → job(id) → cancel(id)`, with
   `run_measurement()` as the one shared polling loop. A failed *poll* is not a failed
   *measurement* — report "running" and keep polling; the sweep is still going on the Pi.
3. **Data travels as data, never as paths.** `Playback` carries FIR coefficients base64'd;
   each runtime writes them where *its* engine looks. A path on the laptop means nothing on
   the Pi.
4. **Compare, don't sync.** Profile libraries on two machines are compared by content hash
   (`compare_libraries`: same / differ / only-here / only-there); transfer is explicit
   (`transfer(src, dst, name)`). Sync is a distributed-state problem with a data-loss
   failure mode; comparison is a display problem.
5. **Capabilities are asked, not assumed.** `hello()` returns `protocol` (int, bump on
   breaking change) and `features` (set). Desktop and Pi are separate installs and will drift.

### Wire protocol

Plain HTTP on `ThreadingHTTPServer`, JSON bodies; one long NDJSON response for telemetry
(`/agent/live`) — spectrum resampled onto a fixed 480-point log grid sent once at stream
head, stereo as int16, ~120 kB/s at 30 Hz, newest-frame-wins on the client (`RemoteTap`).
Measured: JSON+base64 costs 34% bandwidth and 37 µs/frame — do not "optimise" this, and do
not introduce gRPC (the phone remote is a browser page on the same server; see backlog).
Key endpoints: `/agent/hello|devices|test|measure/start|measure/job|measure/cancel|profiles|
profile|config|live|shutdown`, `/api/start|play|passthrough|stop|volume|state|upload_profile`.

## 3. Source layout

**The module list lives in [MAP.md](MAP.md), which is generated from the sources and guarded by a
test.** It used to be a hand-written table here, and by 2026-08-29 it named two modules that no
longer existed and omitted thirty that did — including every `gui_feat_*` tab, `devices.py`,
`playback.py` and the whole loopback-tee path. A stale map is worse than none: it is read first,
believed, and sends the reader to a module that no longer owns what it claims.

So this section keeps only what a generated listing cannot say — the groupings that carry meaning.

**Design mathematics.** `fingerprint.DESIGN_MODULES` is the authoritative set: editing any module
in it marks every saved profile stale, on purpose, because the correction it produced can no longer
be reproduced. That tuple is the list; it is not repeated here, for the same reason the module table
is not.

**The seam.** `runtime.py` is the boundary between the UI and whatever is making sound, and it is a
facade over `runtime_types` (the vocabulary), `runtime_local` (this process's own engine) and
`runtime_remote` (HTTP to another machine). `tests/test_runtime.py` runs one conformance suite
against both implementations, which is the only thing that stops them drifting.

**The appliance's audio path** — the tee, the engine group, `devices.py` as the single owner of
"what is this audio device" — is described in AGENTS.md section 2, which supersedes anything here.

**Outside the package**: `install.py` (bare-Python bootstrap, no package imports allowed),
`scripts/` (`bootstrap.sh`, `prove-chain.py`, `config-diff.py`, `gen-map.py`), `mac/`, `linux/` and
`windows/` entry points, `linux/pi-setup.sh` / `pi-deploy.sh` and the systemd units,
`windows/Antinode.spec` (frozen exe; `--selftest` checks the things only freezing breaks), and
`.github/workflows/windows-exe.yml`.

### State on disk (`~/.corrector`, override with `CORRECTOR_HOME`)

`profiles/<name>/` (filters + meta incl. recipe, design settings, fingerprint),
`measurements/`, `captures/` (append-only take archive), `filters/` (live engine config +
content-hashed FIR wavs — content-hashed because CamillaDSP caches Conv coefficients by
*filename*), `bin/camilladsp`, `hardware.json` (routing; lives on the machine that PLAYS),
`settings.json`, `last_playback.json` (the appliance's last engaged playback — see §5.8),
`service.log`, `antinode.log` (frozen build). A **profile** describes the room (changes when
you measure); the **hardware config** describes the system (changes when you rewire). Keep
them separate.

## 4. The correction algorithms

### The design pipeline (per channel)

1. **Frequency-dependent windowing** of each measured IR — long windows in the bass for
   modal resolution, short at HF; window rule is `cycles`, `erb`, or **`audibility`**
   (default: the window follows measured group-delay audibility, floored by ERB temporal
   resolution). Power-average across mic positions → robust source magnitude.
2. **Regularised minimum-phase inversion** (Tikhonov/Kirkeby, unity-biased:
   `G = (T·M + β)/(M² + β)`), with β(f) driven by inter-seat variance, SNR (mic-cal-aware),
   and the excursion ceiling. Boost capped with a soft knee (`soft_min_db`); cuts keep full
   resolution, boosts ERB resolution (peaks are more audible than dips — Bücklein).
3. **Bounded excess-phase correction** — coherence-weighted, windowed by the audibility rule;
   only the invertible part of excess phase is touched. **This stage is the project's only
   source of latency**: it deliberately spends pre-delay (`Correction.latency_samples`).
4. **Modal decay control** (`modal.py`) — pooled AR pole estimation across positions, applied
   as minimum-phase radius-reduction: shortens the ring, not just the peak.
5. **LF mode control** (`modenull.py`) — a mode's coupling direction across loudspeakers is
   position-independent, so few seats suffice; drive the sources orthogonally to it and the
   mode is unexcited everywhere. Modes provably uncancellable by the layout become placement
   advice instead.
6. **Realisation** — one of two (see below).
7. **Pair matching + refinement** — ERB-symmetric inter-channel match; optional measured
   -residual refinement, both trim-clipped (`_TRIM_CLIP_DB = 18`) and cut against
   `budget_taps` so filters never creep past the requested length.

### Two realisations — remember both

| | FIR (`fir-minphase`, stable default) | Fixed-pole parallel (`parallel-fixed-pole`, experimental) |
|---|---|---|
| form | one long FIR, convolved by CamillaDSP `Conv` | ~dozens of 2nd-order sections + short FIR, poles **fixed in advance** (Bank 2007/2011/2013) |
| design | spectral division | one convex least-squares solve for numerators; stability structural |
| memory vs cost | memory = taps (16k taps ≈ 0.34 s) | radii ≈ 0.9999 give ~1 s decay at a few hundred MAC/sample |
| latency | **0 unless excess-phase is on** | **always 0** (magnitude-only by nature) |
| extras here | — | poles placed on measured modes; multi-position stacked LS fit; ERB fit weighting |

Playback of the parallel realisation currently renders the bank to an FIR
(`parallel.to_fir`) for the `Conv` engine — the SOS form is kept on the Correction for a
future biquad runtime (and it is the natural export for an ADAU1701-class DSP). **Latency for
lip-sync (TV use) is a solved problem**: magnitude-only designs are zero-latency on either
realisation; only excess-phase spends delay. What's missing is a UI preset, not an algorithm
(see backlog).

### The registry and reproducibility (`algorithms.py` + `fingerprint.py`)

Stages are registered `(kind, name, version)`; the shipped default is the pinned
`RECIPE_STABLE` (kirkeby-unity, erb-symmetric pair match, erb-bounded refine). Experimental
stages can be auditioned (Lab tab) but `for_device()` blocks them from becoming playback
defaults. The recipe fingerprint answers *which stages ran*; `fingerprint.design_fingerprint()`
answers *was the code the same* — an AST hash (docstrings stripped) of the design modules.
Profiles store both plus their design settings and source measurement, so Profiles/Lab can
flag staleness and rebuild with original parameters. **If you add a module that changes
filter output, add it to `DESIGN_MODULES`.**

### The routing model (`hardware.py` → `export._build_from_strips`)

The configured half, vs the measured half: per output a `Strip` with sends (input, trim,
polarity), role (`main|sub|tactile|aux`), `source: corrected|manual`, PEQ (RBJ biquads),
high/low-pass (Linkwitz-Riley even orders 2–8, Butterworth 1–8 — **no Bessel; the engine has
none**), gain/delay/invert/mute, and `measure`. Invariants with acoustic consequences, all
enforced in the *model* (`problems()`, `normalise()`), not the UI: a non-acoustic output is
never corrected and never measured (a shaker in a sweep injects structure-borne energy into
the mic); corrected strips ignore their manual PEQ (one source of truth per channel); strips
own crossovers when enabled, so the measured path's bass management is suppressed (never
filter the same band twice). Strip chain order is fixed: correction → PEQ → HP → LP →
gain/pol/mute → delay → loudness → volume → limiter (delay after crossover so the typed
number is the delay obtained; limiter last, always). With `enabled=False` (default) the
compiler branch is untouched and the measured path is byte-identical — a test asserts it.

**Inputs have an identity too, and it is the user's to state.** An input channel carries two
different facts: the **socket** it is wired to (`Port 2 L`, derived — channels come in pairs on
real hardware) and the **role** the signal has (`FL`, `C`, `LFE`…, `input_roles`, assigned per
hardware input). The wiring is a given that nothing in software can know, so the app is *told*
it; `input_format` is a **preset** that fills the assignment in, never a constraint on it. This
is what makes "send the centre to the fronts" expressible at all: you cannot route a channel you
cannot name. `layouts.INPUT_FORMATS` is deliberately separate from `LAYOUTS` — one describes the
programme, the other the speakers, and 5.1-into-4.1 is the normal case — but shares its SMPTE
vocabulary, so an input labelled `FL` and an output labelled `FL` read as one kind of thing.
Note `RL/RR` is the rear pair (the surrounds of a 4.x/5.1 system) and `SL/SR` the extra side pair
only 7.1 has.

**A device's width is a ceiling, not a target.** A picked speaker layout owns the output count;
a wide card must not overwrite it. Card width itself comes from `--dump-hw-params` (the top of
the range, widest ever seen) and never from a running value: while any stream is open ALSA reports
the *pinned* parameters to everyone, so a card the appliance is itself using will otherwise
report whatever it happens to be doing. On a shared-DAI card (the 8xOUT HAT) that pin covers
**both directions at once**, so the programme feeder holding capture at 2 channels capped the DAC
at 2 outputs.

## 5. Known use cases (what the software must keep serving)

1. **Single desktop** (macOS today): loopback (BlackHole) → corrected → DAC. The default.
2. **Split**: measure/design on the laptop, Pi plays. Either machine can hold the mic — plug
   it into the *Pi* (one clock → exact inter-channel delays) for a room measurement, or into
   the *laptop* on the sofa when the point is to capture playback from the listening seat (the
   Remote tab picks who plays and who records). Discovery (`discover.py`: remembered host →
   `antinode.local` → UDP broadcast probe), jobs for sweeps, telemetry for meters, `transfer`
   for profiles. Two USB output cards are time-aligned acoustically, not by patch cable
   (`sync.py`): the Pi plays, the sofa mic records, the laptop computes the offset and sends
   it back — the Remote tab's Sync Wizard walks this and the wiring.
3. **No microphone yet**: Routing tab, manual PEQ + crossovers, `enabled=True`, zero
   correction filters. Must never be blocked by "design a correction first".
4. **Active multi-way / 8×8 HAT**: routing gives N strips from the selected devices' channel
   counts; per-driver crossovers manual, room correction per *speaker* (never per driver — it
   is derived from a summed acoustic measurement).
5. **Tactile / aux outputs**: manual, low-passed, delayed (~3 ms/m), excluded from
   measurement and correction.
6. **5.1 from TV**: (e)ARC extractor with 6 analog outs → HAT inputs → per-channel corrected
   passthrough. Latency-sensitive: magnitude-only / parallel profiles. See backlog.
7. **Multichannel music**: stereo → 4 corrected speakers; upmix is the missing block, not
   correction. See backlog.
8. **Headless appliance**: the Pi is in Playback mode at all times using the last engaged
   config, unless something explicitly takes it out (a measurement). `remote.py` remembers the
   last playback to `last_playback.json` and re-engages it on boot; a measurement stops the
   engine, runs, then `_resume_playback()` puts it back. Phone web remote, `corrector push`
   from the desktop.
9. **AirPlay (or any loopback) source**: AirPlay is not a device, it is where the signal
   *enters*. `linux/airplay-setup.sh` installs shairport-sync writing into a kernel loopback
   (snd-aloop); the engine captures the other half, so to Routing the AirPlay stream is just a
   capture device (`sources.py` labels it). Same shape for any "app → loopback → corrected →
   speakers" source. Verified end-to-end on the Pi.

## 6. Testing philosophy (read before writing tests)

`run_tests.py` is a **pytest wrapper**; it runs everything in `tests/`. ~1085 tests, ~95 s,
and `-m "not slow"` gives a 42 s inner loop. It used to execute each file as a script,
which silently ran 441 of 766 test functions while printing PASS — see AGENTS.md section 5,
and note that a test file is **no longer** directly runnable, deliberately.

Hard-won rules, each bought with a real shipped bug:

* **Never grep for an identifier that appears in your own docstrings.** Check the call via
  AST, or strip comments first. (Five false-positive tests in one session.)
* **Run the real thing when possible.** Configs go through `camilladsp --check`; discovery
  through real sockets (macOS broadcast needs bind-to-interface; VPNs capture route probes);
  the runtime suite through a live HTTP server; sweeps through BlackHole.
* **GUI**: `tests/test_gui.py` walks the imgui push/pop AST (a native assert has no Python
  traceback); `tests/test_routing_view.py` runs real frames against fakes that **validate
  against the library's own pybind11 signatures** and the real color palette — a permissive
  mock passed while the app crashed on `path_stroke(col, flags, thickness)` and `C("bg")`.
  There is a duplicate-top-level-def guard (a second `_knob` silently shadowed the first).
* **A guard must be shown to fail.** After writing one, break the code the way it shipped
  and confirm the test catches it.
* **What tests cannot see**: layout and looks (screenshots from the user are the loop);
  Windows (green in CI now — `.github/workflows/windows-exe.yml`; the first real run exposed
  ~13 failures, mostly cp1252-vs-UTF-8, now fixed); real Pi hardware (the Pi has landed —
  `sulka@antinode.local`; the pi-deploy loop and AirPlay path are exercised on it, but the
  frame harness still can't see the physical audio); **listening** (no algorithm change has
  ever been blind-tested — the measured-vs-audible gap is tracked in `metrics.py` +
  `psychoacoustics.py`).

## 7. Gotchas that will bite again (each already bit once)

* CamillaDSP 3.x/4.x sample-format names are mutually exclusive (`FLOAT32LE` vs `F32`);
  `plat.camilla_formats(binary)` decides. Upstream release assets spell Intel "amd64".
* Engine stderr must go to a **file** — a full pipe blocks the engine (audio stops, stop()
  hangs). Hot-swap (`SetConfigJson`) only for gain-only changes; anything structural
  restarts the process.
* `hello_imgui` idles at 9 fps by default — `_set_idling(...)` disables idling while playing;
  smooth scrolling additionally requires the clock-driven row renderer in the spectrogram
  (rows from the clock, duplicate the frame when data is late; data loss over UI stutter).
* `implot.plot_heatmap` cannot subpixel-render and needs C-contiguous row-major data.
* PortAudio callbacks cannot be interrupted: cancellation polls the shared monitor dict; a
  cancelled sweep must **raise**, never return a half buffer (deconvolving half a sweep gives
  a plausible, wrong IR).
* `getaddrinfo` on a dead `.local` name blocks for seconds — resolve on an abandoned thread.
* Upload responses must not carry the engine's stale `error` (it read as "upload failed").
* The GUI's `atexit` stops **its own** engine only — closing a laptop must not silence a Pi.
* uv/venv never rsyncs to the Pi (wrong arch); `filters/` on the Pi is never overwritten.
* Format-fallback classification reads the **whole** engine log, not the last line — a USB
  card that only does S16/S24 emits its real reason earlier, and last-line-only never tried
  `S24_3_LE` (silent AirPlay for an afternoon).
* snd-aloop's rate is set by whoever opens the loopback first and holds it. shairport's
  `disable_standby_mode` locks it at AirPlay's 44.1 kHz so the engine can never claim it at
  48 — so airplay-setup.sh deliberately omits that line and sets `output_rate = 48000`
  instead. The single hardest-won line in that script.
* Live plots always render, even with no signal — so every plot path must guard empty/
  non-contiguous arrays before handing them to implot (a `plot_line` on an empty goniometer
  array crashed the whole Playback view). The FakeImplot rejects both, so a test catches it.

## 8. Development workflow

**uv is the toolchain** — the environment, the lockfile (`uv.lock`), and the runner; it also
fetches Python itself (`scripts/bootstrap.sh` → `uv run --no-project install.py`). The full
suite needs the optional extras, so the canonical invocation is what CI runs
(`.github/workflows/windows-exe.yml`):

```
uv sync --extra hw --extra gui     # sounddevice + imgui-bundle; the base alone fails ~3 tests
uv run python run_tests.py
```

A plain `uv run` (no `--extra`) or a bare `python` gives spurious failures — the base env has
no `sounddevice`/`imgui-bundle`/PIL, and a system `python` may also be too old (`ast.unparse`,
used by a couple of tests, needs 3.9+). Never diagnose a test failure without first
confirming you ran through uv with the extras synced. The Pi's auto-updater `uv sync --extra
hw`s when the lock moves.

Local: edit under `src/corrector/` (editable install — the macOS .app needs no rebuild),
`uv run python run_tests.py`, commit only with the suite green (43–74 s; this rule was
violated five times in one session, always regretted). GUI work: run one frame via the
test-routing-view harness before assuming it renders; visual checks need a human.
Pi iteration: `./linux/pi-setup.sh` once on the Pi, then `./linux/pi-deploy.sh` from the dev
machine (rsync + restart + log tail); drive it via `corrector discover` and the Runtime.
pi-deploy is the *only* update path — rsync of the working tree, no push/pull round trip, and
it excludes `.git`. There is deliberately no self-updater on the Pi: the appliance is
rsync-provisioned (no `.git`) and the repo is private (no credentials on the Pi), so a
git-pull timer would only ever no-op — "the Pi runs the latest" means "re-run pi-deploy after
a change", not a background job. AirPlay: `linux/airplay-setup.sh` after pi-setup.
Windows: cannot cross-compile; `windows/build_exe.cmd` on Windows or the CI workflow, smoke
test is `Antinode.exe --selftest`. Commit messages here carry the *why* at length — they are
the project's memory; keep doing that.
