# The discrete LFE input needs the standard's +10 dB, because our decoder does not apply it

2026-09-13. Asked for by the owner, after noticing that a 5.1 test clip did not excite the sub.

## 1. GOAL

A discrete LFE channel decoded from AC-3 reaches the sub **10 dB louder, relative to the mains,
than it does today** — the gain the standard expects a replay chain to add and that nothing in this
appliance currently adds. Checkable from the running engine: the sub strip's send from the LFE input
reads `+10.0 dB` where it reads `+0.0 dB` now, with every other send unchanged.

**This is not the fault the owner reported.** They measured LFE roughly 60 dB below the centre
channel; this accounts for 10 of those dB and is worth doing on its own merits, because it is a
correctness bug independent of whatever is eating the other 50. Said plainly here so that a later
reader does not find this change and conclude the LFE problem was solved by it.

## 2. INTERPRETATION + ASSUMPTIONS

* **The standard's rule.** AC-3 stores the LFE channel 10 dB below its intended reproduction level;
  a compliant replay chain adds +10 dB. `HardwareConfig.bass_manage_sub`'s docstring has recorded
  this from the day it was written.
* **Why the default was 0 dB, and why that reasoning does not cover us.** That docstring continues:
  *"most decoders have already applied that by the time it reaches a line input, so doubling it is a
  real risk and the default here is 0 dB rather than a guess."* That is correct for the case it was
  written against — an ANALOGUE LINE INPUT fed by an external decoder that has already rendered.
  This appliance now decodes AC-3 **itself**, in `spdif-ac3` via ffmpeg, and hands the engine the
  channel as stored. The assumption behind the default is simply not true on this path. It is
  measured below rather than assumed, because the whole reason the default was 0 was to avoid
  guessing.
* **Applied in the ROUTING, not in `spdif-ac3`.** The decoder is the tidier owner on paper — it is
  an AC-3 convention — and it is the wrong place here, for a reason that is not stylistic:
  `spdif-ac3` writes **int16** and already hard-clamps. LFE stored at −10 dBFS is exactly what the
  convention implies for a full-scale mix, so +10 dB there would clip the loudest bass in the
  programme into a hard limit — distortion on precisely the content this change exists to restore.
  The routing applies it inside CamillaDSP, in float, upstream of the master volume and the limiter,
  which is where this appliance already has its headroom.
* **Not changed:** the mains' bass sum, the crossover, the channel map, the decoder, any buffer.
* **Deliberately NOT bundled:** ffmpeg's AC-3 decoder defaults `drc_scale` to 1, so this appliance
  applies whatever dynamic-range compression the stream asks for, where a receiver in normal mode
  would not. That is a real finding from the same investigation and a plausible contributor to
  "the bass is not there", but it is a separate change with a separate risk, and bundling it would
  make this one unmeasurable.

## 3. MEASURED

**Does ffmpeg apply the gain?** No. Six channels at an identical amplitude, encoded to AC-3 at
640 kbps and decoded back, all through ffmpeg 9.0.1:

```
  ch     in dBFS  out dBFS   delta
  FL      -41.07    -41.08   -0.00
  LFE     -41.08    -41.08   -0.00

  LFE relative to FL:  in -0.00 dB   out +0.00 dB
```

And the decoder exposes no option that would: `ffmpeg -h decoder=ac3` lists `cons_noisegen`,
`drc_scale`, `heavy_compr`, `target_level` and `downmix`, and nothing touching LFE level.

**Caveat, stated rather than rounded away.** A symmetric round trip cannot by itself separate
"neither end applies ±10 dB" from "the encoder applies −10 and the decoder applies +10", since both
produce 0.00. It is decisive for our case anyway: our bitstream comes from an LG TV, not from
ffmpeg, so only the DECODER's behaviour is in play — and for the decoder to be adding +10, ffmpeg's
encoder would have to be attenuating by exactly 10 dB, which no option describes and no
documentation claims. If that turns out to be wrong the symptom is unmistakable and the fix is one
number.

**What the appliance stores today** (`hardware.load()` on antinode.local):

```
  sub out 4 SUB
    in 3  +0.00 dB  invert=False      <- LFE
    in 0..5 (mains)  -7.00 dB
  LFE input channel: 3
```

## 4. ONE OWNER

**There are two of it, so it gets consolidated before it gets fixed**, which is the rule that
applies here rather than an optional tidy-up:

* `HardwareConfig.bass_manage_sub(lfe_gain_db=0.0)` — the parameter default.
* `layouts.to_hardware`, line 280 — `Send(input=out)` for a discrete LFE, an implicit 0 dB.

Two paths build the same sub strip and would disagree the moment one was changed. This is exactly
the history `bass_sum_gain_db` already has: it existed twice, the copies drifted, and a routing
built from the registry disagreed with one built by bass-managing a config. The LFE trim is the
same rule that never got the same treatment.

So: a single `lfe_trim_db()` beside `bass_sum_gain_db`, owning the AC-3 rule and carrying the
measurement above, called from both sites.

## 5. GUARD

`tests/test_hardware.py` / `tests/test_layouts.py`:

* the sub's send from a discrete LFE input is `+10.0 dB` from **both** construction paths, and the
  two paths agree with each other — the assertion that would have caught `bass_sum_gain_db`;
* an explicit `lfe_gain_db=` still overrides, so an owner with an external decoder can set 0;
* the mains' sum gains are untouched by this change.

**Watch them fail** against the current 0 dB before fixing.

## 6. UNITS

dB relative to the other INPUT channels as the decoder emits them — not an absolute level, and not
relative to the sub's own calibrated output trim, which is measured per room and untouched here.

## 7. PERSISTS / OWNER SORT

**Appliance fact.** It lives in `hardware.json` on the appliance, like the rest of the routing.

A default is not retroactive: `~/.corrector/hardware.json` already holds `+0.00` and will keep
holding it until the routing is rebuilt. So the change is not finished when the code is right — the
appliance's stored routing has to be re-derived and the live engine checked to be running it.

## 8. RT DELTA / BUFFERS / CLOCK DOMAINS

None, none, and unchanged. This is one coefficient in a mixer that already exists; no buffer, no
thread, no device, no rate.

## 9. FAIL-SILENT

Wrong without an exception in two ways:

* **Doubled**, if a future source is an external decoder that already applied the gain. Loud, not
  silent — bass 10 dB hot is obvious — and the override in the guard above is the escape.
* **Clipped**, if it were applied in the int16 decoder instead. That is the reason it is not.

## 10. OUTSIDE OBSERVATION

Bass-heavy 5.1 content should have noticeably more low end from the sub, with the mains unchanged.
`Verified by ear: pending — needs the owner.`

## 11. APPLIED

The live engine's sub row, read from `/agent/engine` after the change:

```
  out 3 from [(3, 10.0), (0, -14.0), (1, -14.0), (2, -14.0), (4, -14.0), (5, -14.0)]
```

The LFE send moved 0.0 -> 10.0 and nothing else moved.

**The stored routing had to be edited, not rebuilt.** A default is not retroactive, and calling
`bass_manage_sub()` to re-derive the strip would have moved the mains as well: the appliance stores
them at -7.00 dB where the current `bass_sum_gain_db(5)` says -13.98. So only the LFE send was
touched, and only where it still held the old default of exactly 0.0 -- a value someone chose
deliberately is theirs. `~/.corrector/hardware.json.bak-lfe` is the backup.

### Two things found in passing, neither fixed here

* **The stored mains sum is -7.00 dB and the rule says -13.98.** The stored routing predates the
  `bass_sum_gain_db` consolidation. It does not currently show up in the room, because
  `for_active_inputs` re-derives the mains' gain on every reroute and the engine therefore runs
  -14.0 -- but the stored file and the running engine disagree by 7 dB, and the stored value is
  what a path that does NOT go through `for_active_inputs` would use.
* **`for_active_inputs` is a THIRD copy of the bass-sum rule**, computing
  `round(-20.0 * math.log10(len(mains)), 1)` inline instead of calling `bass_sum_gain_db`. That is
  the same duplication that function's own docstring describes having been consolidated out of two
  other places. Pre-existing and not created by this change, so it is recorded rather than swept
  in -- but it is the next one to go.
