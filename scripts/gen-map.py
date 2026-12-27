#!/usr/bin/env python3
"""Regenerate docs/MAP.md from the module docstrings and public symbols.

    ./scripts/gen-map.py

Run it whenever a module is added, removed, renamed, or its docstring changes.
tests/test_repo_map.py fails until you do.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector.repomap import main            # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
