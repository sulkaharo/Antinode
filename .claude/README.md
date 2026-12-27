# Why this allowlist looks the way it does

`settings.json` cannot carry comments, and this repository's convention is that a rule states the
failure it prevents. So the reasoning lives here.

## The problem it addresses

Measured over this project's agent transcripts: **5508 Bash calls, of which roughly 500 were
`ssh antinode.local '...'`** — nearly all of them re-deriving the same appliance ground truth with a
slightly different inline script, and nearly all of them prompting for permission first. The prompts
are not the real cost; the real cost is that an agent facing a prompt on every read reaches for
fewer reads, and this project's dominant failure mode is reasoning from source instead of measuring
the running system (CLAUDE.md, "No speculation").

So the `allow` list is chosen to make **observation cheap and action deliberate**.

## The split

**Allowed** are things that cannot change what the room is playing: reading files, the appliance's
`/agent/*` GET endpoints, the test suite, and read-only `git`. The `ssh` entries are deliberately
narrow — one per diagnostic that has actually been needed (`/proc/asound`, `journalctl`,
`systemctl status`, `arecord -l`) rather than a blanket `ssh antinode.local:*`, which would allow
every write to the appliance under a rule whose name says "read-only".

**Ask** covers everything that interrupts the user's music or leaves the machine: deploys, `sudo`,
service restarts, `scp`/`rsync`, POSTs to the appliance, and `git push`. These stay prompts on
purpose. `./linux/pi-deploy.sh` restarts `antinode-remote`, and changing the tee's source restarts
the tee; both are audible gaps in whatever is playing, and AGENTS.md §4 says to ask before taking
one. Listing them explicitly means a later, broader `allow` rule cannot quietly swallow them.

## Rules are prefix matches

`Bash(git log:*)` matches any command starting `git log`. That is why the `ssh` entries name the
remote command: the prefix has to include enough of the line to be a real restriction. It also means
a quoted remote command (`ssh antinode.local 'cat /proc/asound/...'`) will NOT match the unquoted
rule. Prefer the unquoted form for these diagnostics, and if the quoting is unavoidable, take the
prompt rather than widening the rule.

## The better fix is fewer commands, not more rules

Item C1 of [docs/agent-todo.md](../docs/agent-todo.md) is a single `/agent/snapshot` endpoint
returning everything an investigation starts with: the plan and its verification, per-engine state
and levels, the cards and their running `hw_params`, tee and feeder state, the engaged profile, the
volume, the layout. One allowed call replaces the five to fifteen ad-hoc ssh round trips that this
allowlist is currently smoothing over. When that lands, most of the `ssh` entries here should be
deleted rather than extended.

# The Stop hook

`hooks/todo-guard.py` refuses to let a turn end while [docs/agent-todo.md](../docs/agent-todo.md)
still has unticked boxes, naming the next one.

It exists because the todo is written as an assignment with an end, and intention alone has already
been shown not to carry work across this project's sessions: they happen days apart with no memory
of each other, and the same state-ownership bug was reported six times across three of them.

**Three safety valves, because a Stop hook that always blocks is a session that can never end —
a worse failure than an unfinished list.**

1. **`.claude/todo-hold`** — while that file exists the hook does nothing. This is the escape hatch
   for a conversational turn, a question, or a deliberate pause:

   ```bash
   touch .claude/todo-hold
   ```

   Delete it to resume. It is gitignored, so it never travels.
2. **A cap of 8 consecutive blocks per session.** After that the hook only prints a reminder. A
   model that cannot make progress must not be pinned in a loop by a shell script — if it is stuck,
   a human needs to see the turn end and say why.
3. **Everything unexpected exits 0 and blocks nothing** — no todo file, malformed stdin, an
   unreadable counter. An instrument must not become the fault (CLAUDE.md), and that goes double
   for one wired into the stop path.

Counter state lives in the system temp directory keyed by session id, never in the repo.

Verified by piping each case to the script directly: boxes remaining blocks with the next box named;
the ninth consecutive call stops blocking; the hold file silences it; a missing todo, malformed
stdin and a fully-ticked list each block nothing.

**Note:** the settings watcher only picks up `.claude/` if it existed when the session started, so
this takes effect from the next session.

# The two advisory hooks

Both print and neither blocks. `todo-guard.py` is the only hook here allowed to stop a turn, and
`tests/test_agent_commands.py` asserts that — a second blocking hook would make a session
unendable for an independent reason, and these two have a weaker claim anyway: they can see *what*
changed, not whether it was verified.

**`install-path-reminder.py`** (`PostToolUse` on `Write|Edit`) speaks when an edit lands under
`linux/`, and says which install path that kind of file needs. *"An appliance that only sounds
right until the next power cut is worse than one that never did, because now nobody knows which
state they are in."* The failure keeps arriving the same way — 2026-08-22, *"I rebooted the Pi and
the random scratches came back"*: fixes applied to the running machine and never to what the
installer lays down. For a `.service` edit it also repeats the specific disaster, because that one
took playback down: copying a repo unit template over a live unit replaced a working
`--capture hw:Loopback,1,1` with the template's placeholder.

**`suite-reminder.py`** (`Stop`) says how many uncommitted changes sit under `src/`, `tests/`,
`linux/`, `scripts/` and the build files. `docs/` and `.claude/` are excluded deliberately: a test
reminder after a documentation edit is noise, and noise is how a reminder becomes something people
stop reading.

Both exit 0 on anything unexpected — malformed stdin, no git, an unreadable tree. An instrument
must not become the fault, and that goes double on the stop path.

Verified by piping each case in, then by wiring them and confirming the `PostToolUse` one really
fires: a sentinel appended to its command, an edit made under `linux/`, the sentinel read back.
