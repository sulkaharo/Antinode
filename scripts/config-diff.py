#!/usr/bin/env python3
"""Diff what an appliance's engines are RUNNING against the routing it was configured with.

    ./scripts/config-diff.py [host]        # default antinode.local

Exits non-zero when they disagree. Read-only -- safe while the user is listening.

A hot-swap goes over the websocket and never rewrites live.yml, so the file on disk cannot answer
"did my change actually land". This asks the engine.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector.configdiff import main            # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
