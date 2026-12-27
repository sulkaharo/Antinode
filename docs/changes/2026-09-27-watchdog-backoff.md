# watchdog-backoff

2026-09-27 · `claude/blissful-curie-5252aa` · the owner: *"the remote service's engine watchdog
retries forever when the engine cannot start at all"* -- a `corrector.cli remote --port 8080`
orphaned on their Mac since 2026-09-19 had written 29 MB of one line, and every retry spawned
CamillaDSP, which opened a CoreAudio input, so macOS showed the microphone in use for a week.

## Core

### 1. GOAL

**An engine that cannot start costs a bounded number of attempts and log lines, and says so.**
Checkable by driving the real watchdog tick for a simulated week against a resume that always fails
with the same error:

* attempts back off from 5 s, doubling, to a 600 s cap -- about 1000 a week, not ~120,000;
* log lines are the first failure, then one summary per hour with its count -- under 200 a week;
* `/agent/engine` and `/agent/snapshot` carry the watchdog's counters, last error and when it will
  next try, so "backing off" is readable without the log;
* a transient failure (the Pi's boot race) is still retried after 5 s, as today.

And separately: **a service that was never told which input to capture does not open one until
someone presses play.**

### 2. INTERPRETATION + ASSUMPTIONS

* **The delay grows with consecutive failures of ANY error; the error text only decides logging.**
  The request says "the SAME error". Resetting the delay whenever the text changes would let an
  error that carries a pid, a device index or a timestamp defeat the backoff completely, and two
  alternating errors would do the same. A failure to start is a failure to start. A NEW error text
  is logged immediately, because that is new information; a repeat waits for the hourly summary.
  So log lines are bounded by attempts, and attempts by the backoff, whatever the text does.
* **It never gives up.** An appliance must recover when the fault clears -- a DAC re-plugged, the
  tee finally writing. The cap is the answer to "forever": one attempt per 10 min costs nothing.
  The view reports `backing_off`, not "given up".
* **An episode ends when the engine is found running, or playback is not wanted.** Then the delay
  resets to 5 s and, if there were failures, one line says it recovered after N attempts. A user's
  play does not reset the backoff directly: it is its own immediate attempt, and if it succeeds the
  next tick sees the engine running.
* **Only the watchdog backs off.** `/api/reset`, `/api/play`, the boot resume and the servo
  watchdog's re-lock are explicit or one-shot and keep calling `_resume_playback` directly.
* **Item 5, "no configured routing":** on the Mac, routing IS configured (`enabled`, a playback
  device, five strips), so `why_not_configured()` would not have stopped it. What that host lacked
  was a *chosen capture*: `hardware.json`'s `capture_device` is `""`, and the service was started
  by `service.start()` with no `--capture`, so it opened `plat.default_loopback_capture()` --
  `BlackHole 2ch`, a guess. The Pi's unit always passes `--capture`. So the rule is: **no
  `--capture` and no routing capture device -> the boot resume does not resume**; it sets
  `want_playback = False` and says why. The watchdog then stays idle until a client plays, and from
  then on it recovers that playback, with the backoff. Cost, stated: a desktop whose service
  restarts has to press play once. The service outlives the UI, so that is rare, and it is the
  same as opening any other player.

### 3. MEASURED

From the owner's Mac, `~/.corrector/service.log` (the service is no longer running -- `ps` finds
no `corrector.cli remote`):

```
$ ls -la ~/.corrector/service.log
-rw-r--r--@ 1 sulka  staff  29671696 Sep 27 09:30 /Users/sulka/.corrector/service.log
$ wc -l service.log ; grep -c "watchdog: engine was down" service.log
  198370 service.log
194779
$ tail -1 service.log
  watchdog: engine was down -> Playback error: Failed to find matching physical playback format.
$ grep "capture:" service.log | tail -1
  capture: BlackHole 2ch
```

98.2% of the file is that one line. The service's banner reads `capture: BlackHole 2ch`;
`hardware.json` has `"capture_device": ""`, `"playback_device": "MacBook Pro Speakers"`,
`"outputs": 5`.

Inferred, not measured: the format error is five output channels asked of 2-channel laptop
speakers. That is why the engine could never start. It is not what this change fixes; this change
fixes what the watchdog does about an engine that can never start.

From the code (`remote.py`, `run()`'s `_watchdog` closure): every 5 s, if `want_playback` and the
primary is not running and `last_playback.json` exists, call `_resume_playback()` and print one
line. No memory of the previous attempt. So an engine that fails deterministically costs one
spawn and one line per 5 s: 17,280 of each a day.

### 4. ONE OWNER

The watchdog tick is the only caller that retries; the backoff lives beside it as
`STATE.resume` (a `ResumeBackoff` in `service_state.py`, so `remote_agent`'s snapshot reads the same
slot without importing `remote`). `/agent/engine` and `/agent/snapshot` render `STATE.resume.view()`,
one function, rather than each composing their own copy -- the polarity flag once had to be added
to both renderings separately.

The loop body moves out of `run()` into `_watchdog_tick(now)`, module level, for the reason
`_servo_watchdog`'s comment gives: a closure in `run()` is why a dead guard once shipped ticked.
The boot resume moves out the same way, as `_boot_resume()`, so item 5 can be driven by a test.

### 5. GUARD

`tests/test_watchdog_backoff.py`, driving the real `_watchdog_tick` with a fake clock:

* a week of a resume that always fails the same way: attempts ≤ 1100, log lines ≤ 200, and the
  view says `backing_off` with the count and the error;
* a transient failure is retried 5 s later, and recovery logs once and resets the delay;
* changing error text neither resets the delay nor escapes the bound;
* `_boot_resume()` with no `--capture` and no routing capture does not resume and clears
  `want_playback`; with `--capture` it resumes;
* `remote.snapshot()["playing"]["watchdog"]` carries the counters.

`Watched it fail:` recorded below.

## PERSISTED STATE / ROUTING

10. **OWNER SORT** -- nothing persisted. `STATE.resume` and `STATE.capture_chosen` are process
    state: a restarted service starts a fresh episode, which is correct -- a restart is itself a
    new attempt.
11. **PERSISTS** -- code only; the Pi picks it up on the next deploy of the package. No unit
    change: `linux/antinode-remote.service` already passes `--capture`, which is what keeps the
    appliance's boot resume unchanged.
12. **UNITS** -- seconds, monotonic clock (`time.monotonic()`), for every delay and window.

## AUDIO PATH

8. **RT DELTA** -- none. The watchdog thread carries no samples. It writes FEWER log lines.
9. **FAIL-SILENT** -- this was fail-loud, and too loud to read. The view on `/agent/engine` is the
   counter: `attempts`, `failures`, `consecutive`, `last_error`, `next_try_s`, `backing_off`.

## 13. OUTSIDE OBSERVATION

On a desktop: starting the app no longer lights the microphone indicator until play is pressed.
With an engine that cannot start: the indicator blinks at 5, 10, 20 ... then every 10 minutes, not
every 5 seconds, and `service.log` grows by a line an hour. On the appliance: nothing audible
changes. `Verified by ear: N-A` -- no signal-path change. Not checked on the appliance: the boot
resume still resumes there. That rests on `--capture` in its unit, not on a run.

## Outcome, 2026-09-27

`Watched it fail: yes`. The loop body was first moved verbatim into `_watchdog_tick` with no
backoff, and the guard ran against it: `AssertionError: 120960 resume attempts in a week` (one per
tick), the changing-error case the same, and `_boot_resume` resumed on the Mac's configuration
(`assert True == False`). After the change the file is green (10 passed), and the suite is
1483 passed, 11 skipped. `tests/test_service.py` read the watchdog's gates from `run()`'s source,
so it now reads them from `_watchdog_tick` and asserts `run()` calls it.

A simulated week against `ResumeBackoff` on its own gave **1014 attempts, 168 lines, ~29 KB**, down
from 120,960 attempts and a line each.

Against a real `corrector.cli remote` process on the owner's Mac, with `CORRECTOR_HOME` set to a
scratch copy of `~/.corrector` (so the owner's files were not written), `--mqtt off`:

* **No `--capture`:** the banner reads `playback: not resumed -- no capture device was chosen ...`.
  `/agent/engine` gives `want_playback: false` and `watchdog.attempts 0`. `pgrep camilladsp` finds
  nothing, so no input was opened.
* **`--capture "BlackHole 2ch"`:** the Mac's own error comes back. Polled `/agent/engine` every 5 s:

  ```
  t= 10s attempts 1  next_try 0.5     t= 25s attempts 3  next_try 18.2
  t= 15s attempts 2  next_try 6.9     t= 50s attempts 4  next_try 34.4
  ```

  `service.log` got one watchdog line in 55 s. The old loop would have written 11.
  `/agent/snapshot`'s `playing.watchdog` gives the same numbers.

Not checked: the appliance. Its boot resume should behave as before because its unit passes
`--capture`, but that is inferred from the unit, not from a run. `Verified by ear: N-A`.
