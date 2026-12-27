"""A USB volume knob as the appliance's master level control.

An appliance wants a physical volume control. The phone page and the desktop app both work, but
neither is what a hand reaches for, and the alternative -- the amplifier's own knob -- is the one
place a level must NOT be set: attenuating after the correction has spent its digital headroom
means turning the analogue gain up and bringing the noise floor with it. See
`devices.pin_hardware_volume` for the same argument about a card's own mixer.

**What these devices actually are.** A USB knob is an HID keyboard that sends CONSUMER control
keys -- `KEY_VOLUMEUP`, `KEY_VOLUMEDOWN`, `KEY_MUTE` -- one per detent. Some send rotation as a
mouse wheel (`REL_WHEEL`) instead, and a few enumerate as both a keyboard and a mouse and use
either. This appliance's receiver (LiQi 514c:4155) presents both interfaces, so rather than pick
one and be wrong, every source is read and both encodings are accepted.

Anything NOT recognised is logged once with its code, because that is the only way the extra
buttons on a particular knob ever get mapped -- a device that emits `KEY_PLAYPAUSE` from its side
button is indistinguishable from a broken one until someone can see the number.

**Read-only, and never exclusive.** The device is not grabbed (`EVIOCGRAB`), so the knob keeps
working as an ordinary keyboard for anything else on the machine. `sulka` is already in the
`input` group and the nodes are `root:input`, so this needs no root and no udev rule.
"""
from __future__ import annotations

from .swallowed import swallowed

import glob
import os
import select
import struct
import threading

#: One `input_event`: two longs (timeval), then type, code, value. 24 bytes on 64-bit.
_FMT = "llHHi"
_SZ = struct.calcsize(_FMT)

EV_KEY, EV_REL = 0x01, 0x02
KEY_MUTE, KEY_VOLUMEDOWN, KEY_VOLUMEUP = 113, 114, 115
REL_WHEEL = 0x08

#: dB per detent. A knob is turned in handfuls, so a step small enough to feel smooth makes
#: crossing a useful range a chore, and one large enough to be quick is unusable for fine work.
#: 1.5 dB is a little under the ~2 dB most people call "one step louder" and lands 20 dB away in
#: about thirteen clicks.
STEP_DB = 1.5
#: The master fader's range. 0 dB is unity -- the correction's own headroom is already spent
#: below it, so there is nothing above unity to give.
MIN_DB, MAX_DB = -60.0, 0.0


def devices() -> list[str]:
    """Every event node that could be a knob, by STABLE path where one exists.

    `/dev/input/event5` moves when USB enumerates differently after a reboot, which is exactly the
    sort of thing that works until the appliance is power-cycled and then does not. `by-id` names
    the device instead, so it survives.
    """
    found = sorted(glob.glob("/dev/input/by-id/*-event-kbd")
                   + glob.glob("/dev/input/by-id/*-event-mouse"))
    return found or sorted(glob.glob("/dev/input/event*"))


class Knob:
    """Reads the knob and calls back with the level it wants. Start it and forget it.

    `on_step(delta_db)` and `on_mute()` are called from the reader thread. They are expected to be
    cheap and to not raise; the loop keeps going regardless, because a knob that stops working
    silently after one bad callback is worse than one that never worked.
    """

    def __init__(self, on_step, on_mute=None, step_db: float = STEP_DB, log=print):
        self.on_step, self.on_mute, self.step_db, self.log = on_step, on_mute, step_db, log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: set = set()          # codes already reported, so an unknown key logs once

    def start(self) -> str:
        paths = devices()
        if not paths:
            return "no input devices, so no volume knob"
        self._thread = threading.Thread(target=self._run, args=(paths,), daemon=True)
        self._thread.start()
        return f"volume knob: watching {len(paths)} input device(s)"

    def stop(self) -> None:
        self._stop.set()

    def _run(self, paths: list[str]) -> None:
        files = []
        for p in paths:
            try:
                files.append(open(p, "rb", buffering=0))
            except OSError:
                # Deliberately silent, like the broker probe in homeassistant.py: this walks EVERY
                # /dev/input node looking for the knob, so most of them are not ours and not
                # readable. The one line worth printing is the "no readable input device" below,
                # which fires only when NONE of them worked.
                continue
        if not files:
            self.log("  volume knob: no readable input device (is this user in the input group?)")
            return
        try:
            while not self._stop.is_set():
                r, _, _ = select.select(files, [], [], 1.0)
                for f in r:
                    try:
                        data = f.read(_SZ)
                    except OSError as e:
                        # The knob stops working and nothing else notices: there is no periodic
                        # task here to fail, just a reader that quietly returns nothing forever.
                        swallowed("volume knob reader", e)
                        continue
                    if data and len(data) == _SZ:
                        self._event(*struct.unpack(_FMT, data)[2:])
        finally:
            for f in files:
                try:
                    f.close()
                except OSError:
                    # Deliberately silent: this is teardown, in a `finally`. The reader is already
                    # stopping, so a node that will not close changes nothing anyone can act on --
                    # and reporting it would fire on every clean shutdown of a device that was
                    # unplugged, which is the ordinary way this ends.
                    pass

    def _event(self, etype: int, code: int, value: int) -> None:
        try:
            if etype == EV_KEY and value in (1, 2):        # press and auto-repeat, not release
                if code == KEY_VOLUMEUP:
                    return self.on_step(+self.step_db)
                if code == KEY_VOLUMEDOWN:
                    return self.on_step(-self.step_db)
                if code == KEY_MUTE:
                    return self.on_mute() if self.on_mute else None
                self._unknown("key", code)
            elif etype == EV_REL and code == REL_WHEEL and value:
                # A wheel detent carries its direction in the VALUE, and can be more than one
                # when the reader falls behind -- so scale by it rather than treating it as a flag.
                return self.on_step(self.step_db * float(value))
        except Exception as e:
            self.log(f"  volume knob: handler failed ({e})")

    def _unknown(self, kind: str, code: int) -> None:
        """Report an unmapped control ONCE, with its number.

        The only way an extra button gets mapped. A knob with a side button emits some code this
        does not know, and without the number in a log the difference between "unmapped" and
        "broken" cannot be told apart from the outside.
        """
        if code in self._seen:
            return
        self._seen.add(code)
        self.log(f"  volume knob: unmapped {kind} code {code} -- tell Antinode what it should do")


def clamp(db: float) -> float:
    return max(MIN_DB, min(MAX_DB, float(db)))
