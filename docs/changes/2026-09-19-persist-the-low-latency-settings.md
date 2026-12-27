# Persist the settings that took the optical path from 178 ms to 94 ms

2026-09-19. Measured on the appliance today; this puts them where a reinstall cannot lose them.

## 1. GOAL

A fresh `pi-setup.sh` / `toslink-setup.sh` on this appliance reproduces today's latency without
anyone remembering a drop-in. Checkable: with every hand-made drop-in deleted, `spdif-out` still
runs with `--buffer-us 16000` and the bridge's processes still report SCHED_FIFO.

## 2. INTERPRETATION + ASSUMPTIONS

Four things changed today. They are **not** all the same kind of fact, and only two belong in the
repo (AGENTS.md, "Where state lives"):

| what | kind | where it belongs |
|---|---|---|
| `--buffer-us 16000` | design, same on any board | **the unit template** |
| SCHED_FIFO for the bridge | design, same on any board | **the unit template** |
| `direct_chunksize: 128` | appliance fact, and coupled to the kernel | `mode.json`, stays there |
| the PREEMPT_RT kernel | per-machine install | `config.txt`, built by `rt-kernel-build.sh` |

* **`--buffer-us 16000` is a measured floor, not a guess.** 12000 produced 427 dropouts and 581
  xruns in ten seconds; 16000 and 20000 were both clean over a minute each. 16000 is taken because
  it is the lower of the two that held, and the value is recorded with that evidence beside it.
* **The chunk stays out of the repo**, because 128 is only safe on the RT kernel: the stock kernel
  gave **14 engine underruns in 90 s** at 128 and **0** at 256. Baking 128 into a default would
  hand the next appliance -- or this one after a `revert` of the kernel -- a configuration that
  crackles. It is an appliance fact that travels with the kernel that makes it true.
* **`Nice=-5` in the template becomes dead** once the policy is SCHED_FIFO: nice values do not
  apply to real-time scheduling. Left in place and commented rather than deleted, because it still
  governs any board where the FIFO request is refused.

## 3. MEASURED

```
  before, chunk 1024, BUFFER_US default, SCHED_OTHER     177.9 ms
  after,  chunk 128 (RT), BUFFER_US 16000, SCHED_FIFO     93.6 ms
```

with 0 dropouts, 0 unlocks, 0 parity errors and the servo tracking (242..264 against 256) over a
60 s window.

Two of today's negative results matter as much and are recorded so they are not retried blind:

* **`--target-ms` cannot go below 52.** 44 and 40 both emptied the ring (`fill_min` 0, dropouts).
  It has to absorb a 1536-frame AC-3 block plus lateness; that is structural.
* **SCHED_FIFO did not change the input-gap histogram at all** (235 reads in the 20-50 ms bucket
  before and after). That bucket is the AC-3 block cadence, not scheduling -- ~75% of the 312
  blocks arriving in ten seconds. It is kept anyway because the smaller ALSA ring needs the writer
  to wake reliably, which is what it buys.

## 4. ONE OWNER

`TARGET_MS` keeps its single owner -- `antinode-spdif.sh`'s `:-52` default -- and is deliberately
NOT repeated in the unit, so there is one place to change it. `BUFFER_US` gains the same shape: the
script reads the environment and defaults to the program's own value, and the unit supplies the
number.

## 5. GUARD

`tests/test_pi_scripts.py`: the unit carries both directives, and the value is the measured one.
Watched to fail with the directives removed.

## 6. PERSISTS

`linux/antinode-spdif.service` is installed by `toslink-setup.sh`, which substitutes only the user
and paths. The hand-made `rt.conf` and `bufus.conf` drop-ins are deleted from the appliance in the
same change, so the unit is the only thing saying it.

## 7. OUTSIDE OBSERVATION

None intended: this changes where the settings live, not what they are. The check is that deleting
the drop-ins changes nothing audible and `ps` still shows `--buffer-us 16000`.
`Verified by ear: the 93.6 ms configuration itself, yes -- the owner reports it sounds great.`
