# direct-mode-engine-capture

**2026-09-13 · branch `spdif-bridge`** — user: *"Yes, do 1 and 2"*, then *"No worries about
interrupting audio"*. Item 1 (direct mode) turned out to be unfinished rather than switched off.

## Core

### 1. GOAL

**With direct mode on and the optical input playing, the engine captures `hw:Loopback2,1,1` and the
feeder copies `hw:Loopback2,1,2` onto the bus** — so the bus, the meter, the spectrum and the
format follower all keep working while the engine's audio skips two snd-aloop hops. With the mode
off, or with any other source on the bus, the config is byte-for-byte what it is today.

Checkable: `live.yml` names the optical cable, the feeder is on the tap, `/agent/sources` still
reports the bus level, and `chain-latency.sh` drops by roughly the two hops it removes.

### 2. INTERPRETATION + ASSUMPTIONS

* **The module is right and the caller is wrong.** `applies_to(capture_device)` tests the SOURCE's
  device and `tests/test_direct_mode.py` asserts exactly that (`applies_to(TOSLINK_READ) is True`).
  `remote_play` passes `STATE.capture`, which is the ENGINE's device — the fan-out. They can never
  match, which is why the mode did nothing when enabled.
* So `engine_capture` and `in_channels` must ask **which source is live**, not what the engine
  happens to be opening. `feeder.source()` answers that from the running feeder.
* `feeder_source` is already correct: the feeder calls it with its own source device, which for the
  optical input IS `TOSLINK_READ`, so it already returns the tap.
* **Not changed:** the clock chain, the filters, the mixer, the volume, the limiter. An A/B in which
  the correction also moved would say nothing about the hops.

### 3. MEASURED

The mode was enabled and observed to do nothing — `mode.json` written, both services restarted,
and `live.yml` still read:

```
capture:  type: Alsa   device: hw:Loopback,1,1        # the tee's fan-out, not the optical cable
```

The cause, verbatim:

```python
def engine_capture(capture_device: str) -> str:
    """The device the ENGINE should open. Unchanged unless direct mode applies to it."""
    return capture_device      # no conditional at all
```

The plumbing it depends on IS live — `spdif-out: tap -> plughw:Loopback2,0,2 (6 ch)`, from
`ANTINODE_TOSLINK_TAP` in the unit environment.

Budget this is spent against, from `chain-latency.sh`: bus cable write 33.2 + bus read 0.0 +
fan-out write 36.2 + fan-out read 9.6 = **79 ms of 268**.

### 4. ONE OWNER

`direct.py` owns "is direct mode in force". Two callers were asking it the wrong question; the fix
puts the question in the module rather than teaching each caller to compose it. **`applies_to` keeps
its device-based signature** so the existing guard still judges it — the new source lookup is a
private helper, not a second public rule.

### 5. GUARD

`tests/test_direct_mode.py` — all six existing tests must still pass unchanged, which is what pins
`applies_to`'s meaning. Two added:

* `engine_capture` returns the optical cable when the mode is on AND the feeder reports `toslink`,
  and the engine's own device otherwise — driven by a faked `feeder.source()`.
* `in_channels` returns 6 in that case and the caller's default otherwise.

**Watch them fail** against the current stub, which returns its argument in every case.

## Audio path

### 6. BUFFERS

`chain-latency.sh` before and after. Expect the bus and fan-out rows to leave the engine's path.
Nothing is resized: this removes hops, it does not shrink rings. `direct_chunksize` stays 0 so the
chunk is untouched and this A/B is about topology alone.

### 7. CLOCK DOMAINS

**Unchanged, and that is the point.** `spdif-out`'s ASRC still reconciles the TV to the cable;
CamillaDSP still servos `PCM Rate Shift` on whichever cable it captures. One adapter per independent
pair before and after. The engine simply servos cable 1 instead of a fan-out.

### 8. RT DELTA

Nothing added to any sample-carrying thread. Two processes open a different cable.

### 9. FAIL-SILENT

Two ways this is wrong without an exception:

* **Both the engine and the feeder open cable 1.** A `hw:` capture admits one reader, so the second
  gets EBUSY — loud, not silent. `feeder_source` already prevents it.
* **The format follower goes blind.** It reads the BUS meter to decide 2.0 versus 5.1, and reading
  the engine instead is circular: CamillaDSP reports only on channels its pipeline consumes, so a
  channel the mixer narrowed away reads digital zero however loud it is. This once stranded the
  appliance in 2.1 with a 5.1 film playing. The tap is what keeps the bus alive, and it is verified
  running above — **if the tap is ever absent, this mode must not engage.**

## 13. OUTSIDE OBSERVATION

Film audio noticeably closer to the picture, with no change in what it sounds like.
`Verified by ear: yes -- the owner confirmed a film playing correctly through direct mode, 2026-09-13.`

---

## 14. WHAT ACTUALLY HAPPENED (written after implementing, 2026-09-13)

**The premise of section 2 was wrong, and it was wrong in the way this repo keeps being wrong: it
was reasoned from the module and not from the call sites.** This contract states

> `feeder_source` is already correct: the feeder calls it with its own source device

and nothing called `feeder_source` at all. Nor `describe`. `direct.py` was a complete, carefully
documented module of which roughly half had no caller, which reads exactly like a working feature
and is not one. The diagnosis "the module is right and the caller is wrong" was right about
`engine_capture` and hid the larger fact that **direct mode had never been wired**.

Five defects, in the order they were found, and by what:

1. **`engine_capture` asked about the engine's device, not the source's.** Found by reading. The
   original subject of this contract.
2. **`_live_source_device` compared `feeder.source()` against the string `"toslink"`.** `source()`
   returns a DEVICE. The identical units error one level down from the one being fixed — and the
   guard written beside it monkeypatched `source()` to return `"toslink"` too, so code and test
   agreed about a fiction and the suite was green. *A test that asserts an invented contract says
   nothing about the code.* Every value in those guards is now taken from `feeder`'s own constants.
3. **`feeder_source` was unwired**, so the feeder and CamillaDSP would both have opened cable 1.
4. **Nothing re-asked the question.** `engine_capture` was consulted only when a playback STARTED,
   so the mode could engage only if the optical input happened to be live at that instant and could
   never be left. `_follow_direct_mode` now runs on the arbiter's tick. Its first version restarted
   the engine whenever the programme went quiet, because `feeder.sources` is signal-gated on
   purpose — four engage/release pairs inside two minutes on the appliance, each an audible gap.
5. **The arbiter's signal probe was left pointing at cable 1** after the feeder had been moved off
   it. `peak_dbfs` opened a device CamillaDSP was holding, took the EBUSY as silence, and concluded
   the TV was off — **while the owner was watching a film through that exact cable.** The feeder
   stopped, so the bus lost its writer and the meter, the spectrum and the format follower went
   blind together. Found only because the owner said "there's a movie playing, this is not silent".

**The shape they share is the finding.** Direct mode takes cable 1 away from everything else, and a
`hw:` capture admits one reader — so every OTHER reader of the optical input has to be told. Fixing
that per-consumer is what produced defects 3 and 5, one per consumer, discovered weeks apart in
effort if not in time. The substitution now happens **once**, in `feeder.sources()`, upstream of
where the decision is formed: `pick_now` builds the feeder's decision from that same list and
`_has_signal` probes the device in it, so the probe and the feeder cannot disagree about which
cable the optical input is. It must be upstream — translating below the decision (inside `_start`,
the obvious spot) makes the recorded device and the decided device permanently unequal, so every
one of the arbiter's 2 Hz ticks looks like a change and rebuilds the feeder forever.

### MEASURED

`./scripts/chain-latency.sh`, and **the instrument had to be fixed first**: it summed the bus and
fan-out rows unconditionally, so it reported 275.8 ms for a chain that had just got shorter — a
real improvement disguised as a regression, in the one tool whose entire purpose is the
before/after. It now reads the engine's actual capture out of `live.yml` and drops those rows from
the total, while still printing them, because they still exist for the visualisations.

| arm | windows | TOTAL (ms) |
|---|---|---|
| fan-out (classic) | 1 | 249.8 |
| direct | 3 | 208.2, 211.9, 199.0 |

About **−44 ms**, against a within-arm spread of 12.9 ms. The four hops removed are worth 61.5 ms
of buffer; the engine gives ~17 ms of that back because it reads the optical cable in 1024-frame
chunks where the tee read it in smaller ones, and the DAC fill settles higher.

**The baseline arm is a single window and the direct arm is three.** By this repo's own measurement
trap 7 that is not a ranking anyone should bet on, and it is stated rather than rounded away; the
gap is far outside the observed spread, which is the reason it is reported at all. An interleaved
A/B needs the owner not to be watching something, since each toggle reopens the engine.

Health in direct mode, 70 s window from a cursor: 0 tee frames dropped, 0 `spdif-out` dropouts,
0 unlocks, 0 recentres, 0 xruns, 312 AC-3 bursts per 10 s with 0 skipped, servo level 2094 against
a target of 2048 and `capture_rate` 47999. A 47746 seen once was a settling transient after an
engine restart, not the standing 254-frames-a-second fault that number names in CLAUDE.md — checked
rather than assumed, because that is the signature it looks like.

### RT DELTA

`_follow_direct_mode` and `direct.wanted()` run on the arbiter thread, which carries no samples.
`wanted()` opens and reads `mode.json` at 2 Hz; root is mounted `noatime` (checked), so a read costs
no SD write, and the file is page-cached after the first.

### STILL NOT DONE

* `describe()` has no route. There is no way to turn the mode on or off but to write `mode.json`
  and wait for the arbiter, which works and persists but is not an interface.
* The end-to-end lip-sync instrument. Every number above is a buffer occupancy sampled at an
  unrelated instant; none of them is a click on the optical input measured against the speaker.
