# display-flip-tracking

2026-09-27 · `main` · found while measuring the STAGE view. The panel's report said
`fps=60.0 late=300`, which is arithmetically impossible without alternating intervals. The owner:
*"I think the weird unstable FPS might be caused by your instrumentation. the FPS has been stable
when you're not looking at it"*. They were right about the trigger.

## Core

1. **GOAL** -- one late frame costs one frame. The panel returns to one flip per vblank within a
   single report window after any stall, including a screenshot.
2. **INTERPRETATION** -- the counter was right and the panel really ran at 30 fps. The trigger was
   my screenshot (SIGUSR1). The defect was the renderer's flip tracking, which could not recover
   from one out-of-step event.
3. **MEASURED** -- from the panel's own counters. Every drop to 30 fps today began within 10 s of a
   screenshot: 08:36:53 then 08:36:59, 10:23:48 then 10:23:55. It reproduced on demand:

   ```
   before  vblanks/flip 1=601 2=0    pageflip failed=0            present 14-20ms=601
   after   vblanks/flip 1=0   2=301  pageflip failed=301 errno 16  present <8ms=300 30-40ms=300
   ```

   The chain, each step measured:
   1. SIGUSR1 interrupts the flip wait's `poll()` with EINTR, and the loop takes that as a timeout
      (`timeouts=1 stale=1` per screenshot, while no wait exceeded 16 ms).
   2. The flip's event arrives a frame later and clears the NEXT frame's `waiting` flag, through a
      pointer to the same stack address.
   3. From then on every other `drmModePageFlip` hits EBUSY and falls back to a blocking
      `drmModeSetCrtc`.
4. **ONE OWNER** -- `wait_flip` and `issue_flip` are the only code that waits on or issues a flip.
   Each flip carries an ID, and only that ID's event completes it.
5. **GUARD** -- `tests/test_display.py::test_a_page_flip_is_completed_only_by_its_own_event`. On the
   old source, `_flip_problems` names all three defects: the stack pointer, the missing ID check,
   and EINTR taken as a timeout.

## Changes

* Flips are tracked by ID. A stray event is counted (`stale`), not obeyed. EBUSY waits and retries
  once before falling back to a modeset, and the fallback is counted (`setcrtc`).
* EINTR retries the `poll()`.
* The screenshot reads pixels on the render thread and writes the file on housekeeping. The render
  thread used to do both: a measured 48 ms frame, and 900 thousand `fwrite` calls on the render
  path.
* New per-window instruments: a present-interval histogram with min and max, and the kernel's
  vblanks per flip, swap time, flip wait, EBUSY/modeset/stale/timeout/EINTR counts.

## Outcome

Three screenshots, 12 s apart, on the final build:

```
each window   vblanks/flip 1=598-599 2=1   eintr=1  stale=0 timeouts=0 setcrtc=0  dmax 17-21 ms
next window   vblanks/flip 1=601     2=0   eintr=0
```

`Verified by eye:` not needed. The kernel's sequence numbers are the measurement.
