#!/bin/sh
# Double-click this in Finder for a first-time install on macOS.
#
# The real work is in ../scripts/bootstrap.sh, which is identical on macOS and Linux
# (get uv, then run install.py). This exists because Finder only makes *.command
# double-clickable, and because a new user should find the macOS entry point in the
# macOS directory rather than having to know which of several scripts applies to them.
exec "$(dirname "$0")/../scripts/bootstrap.sh" "$@"
