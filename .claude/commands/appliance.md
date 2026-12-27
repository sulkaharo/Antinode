---
description: Snapshot the appliance and read it correctly
---

Fetch the appliance's whole starting position in one call, then interpret it using the rules
below — which exist because the numbers do not carry them, and each has cost a session here.

```bash
./scripts/prove-chain.py "${1:-antinode.local}"
```

```bash
curl -s --max-time 15 "http://${1:-antinode.local}:8080/agent/snapshot" | python3 -m json.tool
```

## How to read what comes back

**The verdicts.** `PASS` and `FAIL` mean what they say. `----` means the question could not be
decided — almost always because nothing is playing — and is deliberately **not** a failure. Do not
report a `----` as healthy either; say which question went unanswered.

**Silence is not a fault when nothing is playing.** An output at −100 dBFS with the music paused is
correct. This has been misread here before: `snd_pcm_recover`'s third argument is `silent`, so the
tee healed capture xruns and told nobody, and every other counter honestly read zero for hours.

**Diff the structure, not `live`.** Everything outside the `live` block is stable between calls, so
`before` and `after` differ only where something really changed. `live` (levels, the resampler
servo) moves on every read by design — comparing it produces noise, not information.

**`conv_channels` is the load-bearing field.** A channel absent from it is a speaker playing
UNCORRECTED. That has shipped three times and was silent every time: playback continued, no error
anywhere, and the room simply sounded wrong.

**`plan.problems` being empty is the single most informative line.** A subwoofer once played an
empty cable for a whole session while every component separately reported success.

**Three instrument traps the payload cannot warn you about:**

- `avail_max` in `/proc/asound/.../status` is a high-water mark since the stream started, not a
  current level. Sample `delay` over time instead.
- `ps` and `top -n1` CPU are since-boot averages, not rates, and quantise badly on short samples.
  Take deltas from `/proc/<pid>/stat`.
- An empty `running` params block means the device is IDLE, not broken.

**If something looks wrong, do not reason from the source.** Ask the appliance again with a
narrower question — `/agent/engine`, `/agent/cards`, `/agent/sources` — and read `docs/backlog.md`
to see whether this fault already has a post-mortem. Reasoning from the code has produced the wrong
answer here more often than it has produced the right one.
