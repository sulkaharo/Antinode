#!/usr/bin/env python3
"""What `antinode-tee` is losing, per fan-out and per cause, over a stated window.

    ./scripts/tee-drops.py --for 600                  # measure a fresh 10-minute window
    ./scripts/tee-drops.py --since "2026-09-05 09:28:35"
    ./scripts/tee-drops.py --file window.txt --window-s 600

Read-only: it runs `journalctl` on the appliance and nothing else. The window is always stated
and never relative, because `--since "45 sec ago"` re-counts events across overlapping trials --
see corrector.teedrops for that trap and the two others this exists to close.

A thin shim on purpose: the judgement lives in the package so it can be tested without a Pi, and
so a window captured during a fault can be re-judged afterwards.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector.teedrops import main            # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
