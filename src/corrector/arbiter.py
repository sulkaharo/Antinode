"""Which program source owns the bus right now.

The bus admits exactly one writer (see `feeder.py`), so with a hardware input, AirPlay and Bluetooth
all wanting to play, something has to decide. Today nothing does: shairport-sync writes the bus
directly and the feeder writes the same device, so whoever opens first wins and the other is simply
locked out. That is not a policy, it is a race.

This module is the policy, and only the policy. It takes a description of what each source is doing
and returns the one that should be playing. It opens no devices, starts no processes and reads no
files, so the interesting behaviour -- the hold that stops it flapping between tracks, the rule that
the newest streamer wins -- can be tested by calling it, which is the point.

The rules, and why:

* **A streaming source beats the hardware input.** Someone starting AirPlay has just made an
  unambiguous request; the turntable has not asked for anything.
* **The most recently started streamer wins.** Two people in a room, and the second one to press
  play expects it to work. Ranking AirPlay above Bluetooth (or the reverse) would make the answer
  depend on which app the winner happened to use.
* **A source holds the bus for `HOLD_S` after it stops looking active.** shairport keeps its cable
  open between tracks and for a while after a session; Bluetooth drops briefly on a track change.
  Without the hold, a gap between tracks hands the bus back to the turntable and then takes it away
  again a second later.
* **A hardware input is available but never active.** Nothing can be asked whether anyone is
  listening to a turntable, and a source that always claimed to be active could never be preempted.
"""
from __future__ import annotations

from dataclasses import dataclass

#: How long a streaming source keeps the bus after it stops looking active. Longer than a gap
#: between tracks and than shairport's own linger, shorter than anyone's patience with a turntable
#: that will not come back.
HOLD_S = 6.0

#: The kinds of source, in the order they are described -- not a priority. Priority between two
#: streams is decided by which started most recently; see the module docstring.
STREAM_KINDS = ("airplay", "bluetooth", "upnp", "toslink")


@dataclass(frozen=True)
class Source:
    """One thing that could be playing.

    `device` is what the feeder would copy onto the bus. `active` is whether it is streaming NOW --
    for a cable, whether its writer has it open. `since` is when it last became active, on a
    monotonic clock, and decides between two live streams.
    """

    name: str
    kind: str                  # "airplay" | "bluetooth" | "upnp" | "toslink" | "hardware"
    device: str
    active: bool = False
    since: float = 0.0

    @property
    def is_stream(self) -> bool:
        return self.kind in STREAM_KINDS


@dataclass
class Decision:
    """What should be playing, and why -- the `why` is for the log and the UI, not decoration.

    A source change is audible (the feeder restarts its child), so when someone asks why the music
    stopped there has to be an answer better than "it switched".
    """

    source: Source | None = None
    why: str = ""

    @property
    def device(self) -> str:
        return self.source.device if self.source else ""

    @property
    def name(self) -> str:
        return self.source.name if self.source else ""


def pick(sources, now: float, holding: str = "", held_until: float = 0.0,
         hold_s: float = HOLD_S) -> tuple:
    """(Decision, held_until) -- what should own the bus, and how long its claim survives.

    `holding` is the name of whatever owns it at the moment, and `held_until` that claim's expiry.
    Both are passed in rather than kept here so this stays a function of its arguments: the caller
    owns the state, and a test can put the arbiter in any situation directly.
    """
    live = [s for s in sources if s.is_stream and s.active]
    if live:
        # Most recently started, so the second person to press play in a room is the one heard.
        best = max(live, key=lambda s: (s.since, s.name))
        why = f"{best.name} is streaming"
        if len(live) > 1:
            others = ", ".join(sorted(s.name for s in live if s is not best))
            why += f" (started after {others})"
        return Decision(best, why), now + hold_s

    # Nothing is streaming. Whoever holds the bus keeps it until its claim expires, so a gap
    # between tracks does not hand the room back to the turntable and then snatch it away again.
    if holding and now < held_until:
        held = next((s for s in sources if s.name == holding), None)
        if held is not None and held.is_stream:
            return Decision(held, f"{held.name} paused or between tracks, held for "
                                  f"{held_until - now:.0f}s more"), held_until

    hw = next((s for s in sources if s.kind == "hardware"), None)
    if hw is not None:
        return Decision(hw, f"nothing is streaming, so the selected input ({hw.name})"), 0.0
    return Decision(None, "nothing is streaming and no input is selected"), 0.0
