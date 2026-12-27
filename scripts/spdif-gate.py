#!/usr/bin/env python3
"""Run backlog.md's IEC 61937 gate test against a capture path.

    ./scripts/spdif-gate.py --device hw:2,0            # ten minutes, the real gate
    ./scripts/spdif-gate.py --file capture.raw         # replay a capture offline
    arecord -D hw:2,0 -f S16_LE -r 48000 -c 2 -t raw | ./scripts/spdif-gate.py --stdin

Read-only, writes nothing to disk, and safe to run while the appliance is playing -- though the
capture device it opens must not be one something else is holding.

Exits 0 when the front end delivers bursts intact, 1 when it does not, 2 on a usage error.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector.spdifgate import main            # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
