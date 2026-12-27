#!/bin/sh
# First-time install on Linux (including a Raspberry Pi):  ./linux/bootstrap.sh
#
# Thin wrapper over ../scripts/bootstrap.sh, which is shared with macOS -- getting uv and
# running install.py is the same job on both. Kept as a per-platform entry point so each
# platform's directory contains the thing you actually run there.
exec "$(dirname "$0")/../scripts/bootstrap.sh" "$@"
