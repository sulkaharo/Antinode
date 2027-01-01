# bridge-footer-overlap

2027-01-01 · `main` · the owner: *"Do this task here: Fix overlapping text on the BRIDGE screen"*.

## Core

1. **GOAL** -- on BRIDGE no two texts in the footer touch, and none leaves the screen, for the longest
   source explanation and for long profile names.
2. **INTERPRETATION + ASSUMPTIONS** -- the three footer columns stay where they are. The explanation
   wraps, as COMPACT already does with the same text. A long name shrinks and then ends in "...".
3. **MEASURED** -- `docs/screens/panel-bridge.png`, the appliance's own framebuffer: the explanation
   runs from x 24 to 1027 at y 656, underneath the status centred on 640 (x 490 to 790). The guard
   below reproduces it from the drawing code; its output is under Outcome.
4. **ONE OWNER** -- wrapping: `text_wrapped`. Shrinking: `font_fit`. BRIDGE uses both, adds neither.
   The "..." step moves out of `text_wrapped` into `ellipsize`, so that there is one of it.
5. **GUARD** -- `tests/test_display.py::test_the_bridge_footer_never_prints_over_itself`. It compiles
   the real `mode_bridge` against a recorder. Watched it fail: yes, see Outcome.

## Audio path

6. **BUFFERS** -- none touched.
7. **CLOCK DOMAINS** -- none. The panel is an HTTP client.
8. **RT DELTA** -- none. The renderer carries no samples.
9. **FAIL-SILENT** -- a wrong picture, not wrong audio. The guard is what says so.

## Closing

13. **OUTSIDE OBSERVATION** -- on BRIDGE, the grey explanation sits in its own block at the lower left
    and the amber status is readable. `Verified by ear: N-A`.

## Outcome

The guard on the old code, and it matches the capture (amber text from x 490 to 790):
```
'analog direct: the engine captures the HDMI extractor on the ADC, so the TV is not in the audio path'
(x 24.0..1032.6) prints over 'corrected  -  driving 2.1 of 6.1' (x 490.2..789.8)
3 failed, 14 passed
```
After: the explanation is two lines, x 24 to 459, and all three cases pass. The guard uses DejaVu's
own advance widths, with positions straight from `mode_bridge`.

**Not done yet:** built and run on the panel. `docs/screens/panel-bridge.png` is still the old capture.
