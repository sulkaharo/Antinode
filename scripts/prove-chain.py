#!/usr/bin/env python3
"""Prove the whole audio chain on an appliance. Run before and after any audio-path change.

    ./scripts/prove-chain.py [host]        # default antinode.local

Exits non-zero when a check FAILS. A check that reports `----` could not be decided -- almost
always because nothing is playing -- and is deliberately not a failure; see corrector.provechain.

A thin shim on purpose: the judgement lives in the package so it can be tested without a Pi, and
so a snapshot captured during a fault can be re-judged afterwards.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector.provechain import main            # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
