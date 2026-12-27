"""Which channels the programme is actually using, and when to believe it changed.

Pure policy, no devices -- the same split `arbiter.py` keeps for "which source owns the bus".
Everything here is a function of levels over time, so it can be reasoned about and tested without
a Pi, a sound card or a film.

**The problem.** A routing is built for a channel layout, but the programme's layout changes while
the system plays: a 5.1 film ends and a 2.0 stream starts. A 5.1 routing keeps every send it had,
and because most decoders DERIVE a centre from 2.0 material, the fronts go on receiving
`L + C(-3 dB)` where C already contains L+R. The stereo image collapses toward mono.

**Why this is a policy and not a measurement.** Deciding from an instantaneous reading would
switch the routing on every quiet passage: a film's surrounds are silent for minutes at a time,
and a 5.1 mix with nothing in the rears right now is still a 5.1 mix. So the two directions are
deliberately NOT symmetric:

* **Widening is immediate.** The moment a channel carries anything, it is part of the programme.
  Being one block late with a surround is a dropped effect; being early costs nothing, because a
  channel that is actually silent contributes silence.
* **Narrowing is slow, and has to be earned.** A channel is only dropped after it has been silent
  continuously for `NARROW_AFTER_S`. That is long enough to sit through a quiet scene and short
  enough that a stereo album does not spend its first track with a phantom centre folded in.

The asymmetry is the whole design. A symmetric threshold with any hysteresis at all still flaps
across a fade, and each flap is a config swap the listener can hear.
"""
from __future__ import annotations

#: Below this, a channel is carrying nothing. Generous on purpose: it only has to separate digital
#: silence from signal, and a threshold near the programme's own level would read a quiet passage
#: as a format change.
SILENT_DBFS = -70.0

#: How long a channel must be CONTINUOUSLY silent before it is dropped from the programme. Films
#: leave surrounds unused for whole scenes, so this is minutes-tolerant by intent rather than
#: seconds-twitchy. It is the only tuning knob that matters here.
#:
#: **It said 20 seconds, which is not minutes, and a film caught it.** 2026-09-06, reported as "the
#: automated 2.1 detection seemed to just misfire in the middle of the movie". Measured on the bus
#: during a dialogue scene of a real AC-3 5.1 film:
#:
#:     in3 LFE  -84.3 dBFS      in4 RL  -80.8 dBFS      in5 RR  -84.3 dBFS
#:
#: all three below SILENT_DBFS. Twenty seconds later the active set was {FL, FR, C},
#: `for_active_inputs` dropped the RL and RR strips, and what remained was two mains plus the sub --
#: which `_programme_state` reports, correctly for what it was given, as "2.1". A discrete 5.1 mix
#: with a quiet dialogue scene had its surrounds switched off underneath the listener.
#:
#: What does the waiting cost? Only a source that DERIVES a centre and then stops: the fronts keep
#: receiving `L + C(-3 dB)` until the timer expires, and if C holds L+R the image collapses toward
#: mono. A source with a genuinely silent C contributes silence and costs nothing, and the first
#: reading takes only what it hears, so a stereo album never starts wide and waits. So the timer is
#: cheap to lengthen and expensive to shorten, and it is set accordingly.
#:
#: **This is a mitigation, not the fix.** A decoded AC-3 stream DECLARES its layout -- ffmpeg reads
#: "5.1(side)" off the bitstream -- so for that source there is nothing to infer from levels at all.
#: See docs/agent-todo.md F14.
NARROW_AFTER_S = 600.0

#: Channels that are never dropped however quiet they get. Losing the fronts because a track
#: faded out would mute the system and then need `NARROW_AFTER_S` to come back.
ALWAYS = (0, 1)


class Tracker:
    """Follows which inputs the programme uses. `update()` returns the set, or None if unchanged.

    Holds only the last-heard time per channel, so it costs nothing to call often -- which it must
    be, since the whole point is to notice a surround the instant it arrives.
    """

    def __init__(self, n_inputs: int, silent_dbfs: float = SILENT_DBFS,
                 narrow_after_s: float = NARROW_AFTER_S, always=ALWAYS):
        self.n = int(n_inputs)
        self.silent_dbfs = float(silent_dbfs)
        self.narrow_after_s = float(narrow_after_s)
        self.always = {int(c) for c in always if int(c) < self.n}
        self._last_heard: dict = {}
        self._active: set | None = None

    def assume(self, active, now: float):
        """Start from a layout the SOURCE declared, rather than from whatever the levels show.

        The declaration is a CEILING and this is how it gets applied without throwing the level
        evidence away. Seeding matters at two moments and for opposite reasons:

        * At startup, `update`'s first reading takes only what it HEARS, and at startup the levels
          can be anything -- on 2026-09-19 they were read off a stream whose servo was stuck, which
          produced "programme is 5.0" three seconds in and two audible reconfigurations after it.
          Starting from the declared set makes that first reading a non-event.
        * On a real format change, the new container's channels have never been heard, and
          `update` discards a channel whose `_last_heard` is unset ON THE VERY NEXT CALL. So the
          timers are seeded too, or a ceiling would narrow itself away immediately.

        `setdefault` rather than assignment: a channel already carrying audio keeps its real
        last-heard time, and only newly declared ones get the full grace period.
        """
        self._active = {int(c) for c in active if int(c) < self.n} | set(self.always)
        for i in self._active:
            self._last_heard.setdefault(i, float(now))
        return set(self._active)

    def update(self, levels_db, now: float):
        """Feed per-channel capture levels. Returns the new active set, or None if it did not move.

        `now` is passed in rather than read from a clock so this stays pure -- a test can walk
        twenty minutes of programme in a millisecond, which is the only practical way to exercise
        a twenty-second timer.
        """
        heard = {i for i, v in enumerate(levels_db or [])
                 if i < self.n and v is not None and float(v) > self.silent_dbfs}
        for i in heard:
            self._last_heard[i] = float(now)
        if self._active is None:
            # First reading: take what is there, plus the channels that are never dropped. Starting
            # from "everything" would fold a derived centre into the fronts until the timer expired.
            self._active = set(heard) | set(self.always)
            return set(self._active)

        active = set(self._active)
        active |= heard                       # widening is immediate; see the module docstring
        for i in list(active):
            if i in self.always or i in heard:
                continue
            last = self._last_heard.get(i)
            if last is None or (float(now) - last) >= self.narrow_after_s:
                active.discard(i)
        if active == self._active:
            return None
        self._active = active
        return set(active)

    @property
    def active(self) -> set:
        return set(self._active or set())


#: Roles that name a real programme channel, as opposed to "-" or an unassigned "in 7".
INPUT_ROLE_SET = frozenset({"FL", "FR", "C", "LFE", "RL", "RR", "SL", "SR"})


#: Where `spdif-ac3` publishes the channel count the AC-3 bitstream DECLARES. tmpfs, so reading it
#: costs no SD access, and the unit clears it on both edges -- so the file existing means "a decoder
#: is running right now and this is what it said", never a leftover from a programme that ended.
DECLARED_LAYOUT_PATH = "/dev/shm/antinode-toslink-layout"


def declared_active(n_inputs: int, path: str | None = None):
    """The layout the SOURCE declared, as a set of input indices, or None to go on guessing.

    An AC-3 stream carries its own layout in `acmod`/`lfeon`, so for this source there is nothing
    to infer. Everything in this module above is a mitigation for not having that fact; this is the
    fact. docs/agent-todo.md F14.

    Returns None rather than raising, and None rather than a partial answer, because the caller's
    fallback is the level-based tracker -- which is where it was before and is never worse than
    acting on a number this could not read. A declared count wider than the routing has inputs is
    refused for the same reason: clamping it would silently invent a layout neither side asked for.
    """
    # Resolved HERE, not as a default argument: a default binds at definition time, so
    # `DECLARED_LAYOUT_PATH` would stop being the owner of this path the moment anything reassigned
    # it -- including the guard that has to point this at a temporary file. Caught by that guard.
    if path is None:
        path = DECLARED_LAYOUT_PATH
    try:
        with open(path, encoding="utf-8") as fh:
            nch = int(fh.read().strip())
    except (OSError, ValueError):
        return None
    if nch < 1 or nch > int(n_inputs):
        return None
    return set(range(nch))


#: Every label `describe()` can give a recognised layout. Keys of `mode.json`'s `width_profiles`
#: must be one of these; a guard asserts `describe()` cannot emit anything else except its plain
#: channel-count fallback, so the two cannot drift apart.
WIDTHS = ("2.0", "2.1", "3.0", "3.1", "4.0", "4.1", "5.0", "5.1")


def describe(active, roles: dict) -> str:
    """"5.1", "2.0", or a plain channel count -- what to SAY the programme is.

    A label rather than a decision: nothing branches on this, so an unrecognised combination is
    reported honestly by its count instead of being forced into a name that would then be wrong in
    a log someone reads six months later.
    """
    names = sorted(str(roles.get(i, "")) for i in active)
    have = {n for n in names if n}
    subs = {"LFE"} & have
    mains = have - subs
    if mains == {"FL", "FR"}:
        return "2.1" if subs else "2.0"
    if mains == {"FL", "FR", "C"}:
        return "3.1" if subs else "3.0"
    if mains == {"FL", "FR", "RL", "RR"}:
        return "4.1" if subs else "4.0"
    if mains == {"FL", "FR", "C", "RL", "RR"}:
        return "5.1" if subs else "5.0"
    return f"{len(active)} channel(s)"
