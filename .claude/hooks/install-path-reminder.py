#!/usr/bin/env python3
"""PostToolUse: an edit under linux/ is only half a fix until it is in the install path.

"An appliance that only sounds right until the next power cut is worse than one that never did,
because now nobody knows which state they are in." That is CLAUDE.md's rule, and it is written
down because the failure keeps arriving the same way: 2026-08-22, *"I rebooted the Pi and the
random scratches came back"* -- fixes that had been applied to the running machine and never to
what the installer lays down.

Advisory only. It prints a reminder and never blocks: a blocking hook in a project where the user
sometimes needs a fast one-line fix on a live appliance gets worked around, and then it protects
nothing. Exits 0 on anything unexpected for the same reason -- an instrument must not become the
fault.
"""
import json
import os
import sys

#: Paths whose edits imply an install-path question, with what specifically to check.
WATCHED = {
    ".service": "the installers substitute per-machine values into these; editing the live copy in "
                "/etc/systemd/system is lost on reinstall. NEVER cp a repo unit over a live one -- "
                "that replaced a working --capture hw:Loopback,1,1 with the template placeholder "
                "and took playback down. Use a drop-in, or edit the repo template and re-run the "
                "installer.",
    ".conf": "a system config needs a committed drop-in AND a line in linux/pi-setup.sh that "
             "installs it.",
    ".c": "committed is not installed -- linux/airplay-setup.sh is what compiles the tee, and a "
          "running binary cannot be overwritten while any process holds it.",
    ".sh": "if this changes what gets installed, tests/test_pi_scripts.py should assert it.",
}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    path = str(((payload.get("tool_input") or {}).get("file_path")) or "")
    if not path:
        return 0
    norm = path.replace("\\", "/")
    if "/linux/" not in norm and not norm.startswith("linux/"):
        return 0

    ext = os.path.splitext(norm)[1]
    detail = WATCHED.get(ext, "check where this has to be persisted -- see the table in CLAUDE.md.")
    name = os.path.basename(norm)
    print(json.dumps({"systemMessage":
                      f"{name}: a fix that does not survive a reboot is not a fix. {detail} "
                      f"Add the guard in tests/test_pi_scripts.py in the same commit."}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
