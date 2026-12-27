"""What an audio device IS -- its address, its card, and the parameters it runs at.

One place, because five was the bug. This question -- "what rate, format and channel count does this
device have?" -- had four independent implementations (`sources.loopback_native`,
`capshare._slave_params`, `monitor._device_format`, `tee.probe_params`) and its address-parsing half
had a dozen regexes spread across as many modules. Each of them was written for the source the
appliance happened to have at the time, and on 2026-07-31, when the program source became a 48 kHz
S24_3LE optical input instead of a 44.1 kHz S32_LE AirPlay loopback, three of the four were still
answering for the loopback. The appliance went silent from both cards, and the fix had to be applied
in each place separately -- which is the definition of the wrong number of places.

The rule this module exists to enforce: **nothing outside here parses an ALSA device string or reads
/proc/asound.** Everything that needs to know about a device asks here, so a device that behaves
unexpectedly is one function to fix rather than a search.

Three distinct questions, deliberately named apart, because conflating the first two is its own bug:

* `running(dev)` -- what it is doing RIGHT NOW, from /proc/asound. Empty when idle.
* `capabilities(dev)` -- what it COULD do, from `--dump-hw-params`. Answers in RANGES.
* `params(dev)` -- the practical answer: running if it is, else capabilities.

`capabilities` returning ranges is the second trap. An idle snd-aloop reports "CHANNELS: [1 8]", and
reading the first number as the answer opened a stereo programme as mono -- which snd-aloop then
PINNED into the cable, so shairport adapted to it and the mistake outlived the code fix. Every range
here goes through `pick_in_range`, and no caller sees an endpoint.
"""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass

#: The chain's sample formats: ALSA's spelling -> (CamillaDSP's spelling, bytes per sample).
#:
#: One table because the spellings differ by one underscore (`S24_3LE` vs `S24_3_LE`) and the byte
#: width is not derivable from either -- S24_3LE is three bytes, S24_LE is 24 bits inside four. It is
#: also the definition of what the WHOLE chain can carry: the tee opens a source with one of these,
#: the engines read it, the tap decodes it. A format missing from any consumer does not belong here,
#: because the tee would then create a cable something downstream cannot read (S24_LE was exactly
#: that: neither CamillaDSP's ALSA vocabulary nor the tap has it).
FORMATS: dict[str, tuple[str, int]] = {
    "S32_LE": ("S32_LE", 4),
    "S24_3LE": ("S24_3_LE", 3),
    "S16_LE": ("S16_LE", 2),
}
#: Preference order when a device offers several. Widest first: the chain only ever copies, so there
#: is nothing to gain from narrowing, and nothing wider than 32-bit fits the tee's buffer.
FORMAT_PREFERENCE = tuple(FORMATS)

#: What the appliance's original source runs at, and so what to assume when nothing can be read:
#: AirPlay's own, since shairport cannot emit anything else.
DEFAULT_RATE = 44100
DEFAULT_FORMAT = "S32_LE"
DEFAULT_CHANNELS = 2

#: The correction's rate. Preferred when a device offers a range, so the engines resample nothing.
PREFERRED_RATE = 48000


def camilla_format(alsa: str) -> str:
    """ALSA's spelling of a format -> CamillaDSP's. Unknown names pass through unchanged."""
    return FORMATS.get(alsa, (alsa, 0))[0]


def alsa_format(camilla: str) -> str:
    """CamillaDSP's spelling -> ALSA's. Unknown names pass through unchanged."""
    for a, (c, _w) in FORMATS.items():
        if c == camilla:
            return a
    return camilla


def width(fmt: str) -> int:
    """Bytes per sample of a format in either spelling, or 0 if it is not one we carry."""
    if fmt in FORMATS:
        return FORMATS[fmt][1]
    return FORMATS.get(alsa_format(fmt), ("", 0))[1]


def pick_in_range(lo: int, hi: int, prefer: int, *fallbacks: int) -> int:
    """`prefer` if [lo, hi] allows it, else the first fallback that does, else `lo`.

    A driver asked what it CAN do answers with a range. Reading the first number as the answer chose
    one channel and 8 kHz from an idle loopback's "[1 8]" and "[8000 192000]" -- so no parser here is
    allowed to reach for an endpoint directly.
    """
    for want in (prefer,) + fallbacks:
        if lo <= want <= hi:
            return int(want)
    return int(lo)


# ---- addresses ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Addr:
    """A parsed ALSA address: which card, which device on it, which subdevice.

    `card` is as written -- an index ("2") or a /proc id ("Loopback") -- because both forms are in
    use and which one a caller holds is not something to guess at. `card_id` resolves the first to
    the second.
    """

    card: str
    device: int = 0
    subdevice: int | None = None
    plug: bool = False

    @property
    def card_id(self) -> str:
        return card_id(self.card)

    @property
    def is_loopback(self) -> bool:
        return is_loopback(self.card)

    @property
    def proc_dir(self) -> str:
        c = self.card
        return f"/proc/asound/card{c}" if c.isdigit() else f"/proc/asound/{c}"

    def hw(self, by_name: bool = True) -> str:
        """The `hw:` string an ALSA program can open. By card NAME by default: indices are assigned
        in probe order, so a re-plugged USB DAC can renumber and the old index is another card."""
        card = self.card_id if by_name else self.card
        tail = f",{self.device}" + (f",{self.subdevice}" if self.subdevice is not None else "")
        return f"hw:{card}{tail}"


#: Every spelling a device arrives in. The PortAudio display name carries its address in brackets
#: ("USB HIFI Audio: Audio (hw:3,0)"); ALSA's own is bare, optionally through the plug layer, and
#: optionally with CARD=/DEV= keywords.
_ADDR_RE = re.compile(r"(?:^|\()(?P<plug>plug)?hw:(?:CARD=)?(?P<card>[A-Za-z0-9_]+)"
                      r"(?:\s*,\s*(?:DEV=)?(?P<dev>\d+))?(?:\s*,\s*(?P<sub>\d+))?")


def address(device) -> Addr | None:
    """Parse any spelling of an ALSA device into an `Addr`, or None if there is no address in it.

    None is the honest answer for a CoreAudio/WASAPI name, a named PCM ("antinode_out") or an empty
    string -- none of which HAS a card. Callers that then reach for /proc get nothing, which is
    correct: those platforms answer these questions another way.
    """
    m = _ADDR_RE.search(str(device or ""))
    if not m:
        return None
    return Addr(card=m.group("card"),
                device=int(m.group("dev") or 0),
                subdevice=int(m.group("sub")) if m.group("sub") is not None else None,
                plug=bool(m.group("plug")))


def stable_device(device) -> str:
    """A device string that survives the kernel renumbering its cards. "" for nothing addressable.

    **An index is not a name.** `hw:3,0` means "whatever card is third today", and what is third
    changes the moment anything else registers — a second snd-aloop card, a USB DAC plugged in
    before boot, a HAT that probes a little slower. `hw:sndrpihifiberry,0` means the same card
    forever.

    This is not hypothetical. `hardware.json` stored the routing's program input as the ALSA
    listing string `'... HiFi snd-soc-dummy-dai-0 (hw:3,0)'`, and adding a loopback card on
    2026-08-30 moved the HiFiBerry from 3 to 4. The input silently repointed at the new loopback:
    the bus went to digital silence, the signal path started resolving 44100/2 from the wrong
    device, and the wrong parameters were then cached in `tee.env` — so the damage outlived the
    cause and survived a reboot.

    `card_id` has existed the whole time for exactly this. This is the function that makes using it
    the default rather than something each caller has to remember.

    Anything with no ALSA address — a CoreAudio name, a named PCM like `antinode_out`, an empty
    string — comes back UNCHANGED rather than emptied: those are already stable, and rewriting them
    would be this function inventing a device.
    """
    text = str(device or "")
    a = address(text)
    if a is None:
        return text                      # no address in it: already as stable as it gets
    if not a.card.isdigit():
        if text.startswith(("hw:", "plughw:")):
            return text
        # The SUBDEVICE comes along, exactly as it does in the by-index branch below. Dropping it
        # here made a routing that had been picked from a display label -- which is how the desktop
        # picker hands one over -- unable to say WHICH cable it meant: "Loopback: PCM
        # (hw:Loopback2,1,1)" was stored as "hw:Loopback2,1", and on a card carrying UPnP on
        # cable 0, the optical input on cable 1 and the live tap on cable 2, that names all three.
        # `tee._bus_params` then could not tell the 48 kHz six-channel optical feed from the
        # stereo one, and pinned the bus to the wrong parameters with the room silent.
        return f"hw:{a.card},{a.device}" + (f",{a.subdevice}" if a.subdevice is not None else "")
    name = card_id(a.card)
    if not name or name == a.card:
        return text                      # /proc could not name it; an index beats a guess
    prefix = "plughw" if a.plug else "hw"
    tail = f",{a.subdevice}" if a.subdevice is not None else ""
    return f"{prefix}:{name},{a.device}{tail}"


def alsa_name(device) -> str:
    """A device string the ALSA backend can actually open.

    PortAudio hands the desktop DISPLAY names, and the Alsa backend cannot open one: picking a remote
    engine's device by its display name failed at snd_pcm_open. A string that is already an ALSA or
    named PCM is returned UNCHANGED -- including `plughw:`, which must stay plug so it can resample a
    44.1 kHz loopback, and a merged PCM name, which has no hw: form at all.
    """
    s = str(device or "")
    m = re.search(r"\((?:plug)?hw:(\d+),(\d+)\)", s)     # the bracketed PortAudio suffix only
    return f"hw:{m.group(1)},{m.group(2)}" if m else s


def card_id(card: str) -> str:
    """A card's stable /proc id from its index, or the argument unchanged if it is already a name."""
    c = str(card or "")
    if not c.isdigit():
        return c
    try:
        with open(f"/proc/asound/card{c}/id", encoding="utf-8") as fh:
            return fh.read().strip() or c
    except OSError:
        return c


def is_loopback(card: str) -> bool:
    """Whether a card id or index is snd-aloop.

    By the card's /proc id, not by the string containing "loopback": a device usually arrives already
    resolved to `hw:2,1`, where the name is the only thing that would have said so and no longer does.
    """
    c = str(card or "")
    if not c:
        return False
    if not c.isdigit() and "loopback" in c.lower():
        return True
    # Built as a plain string, like `card_id` above and NOT with `os.path.join`: /proc is Linux
    # only, so the join buys nothing, and on Windows it produces `/proc/asound/card2\id` -- which
    # slipped past `tests/test_tee.py`'s `open` double (it matches on the `/` prefix) and made the
    # loopback resolve to `hw:Loopback,1` instead of `hw:Loopback,1,0`. A path that is a constant
    # on the only platform that has it should be spelled as one.
    d = f"/proc/asound/card{c}" if c.isdigit() else f"/proc/asound/{c}"
    try:
        with open(f"{d}/id", encoding="utf-8") as fh:
            return "loopback" in fh.read().strip().lower()
    except OSError:
        return False


# ---- parameters -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Params:
    """What a device runs at. Any field may be None: "not known" is a real answer and must not be
    silently replaced by a plausible number, because a plausible number is what this module exists to
    stop being assumed."""

    rate: int | None = None
    format: str | None = None          # ALSA's spelling; use .camilla for the engine's
    channels: int | None = None

    def __bool__(self) -> bool:
        return any(v is not None for v in (self.rate, self.format, self.channels))

    @property
    def camilla(self) -> str | None:
        return camilla_format(self.format) if self.format else None

    @property
    def width(self) -> int:
        return width(self.format) if self.format else 0

    def merge(self, other: Params) -> Params:
        """`other`'s known fields laid over this one's."""
        return Params(rate=other.rate if other.rate is not None else self.rate,
                      format=other.format if other.format is not None else self.format,
                      channels=other.channels if other.channels is not None else self.channels)

    def or_default(self) -> Params:
        return Params(self.rate or DEFAULT_RATE, self.format or DEFAULT_FORMAT,
                      self.channels or DEFAULT_CHANNELS)


def running(device, direction: str = "") -> Params:
    """What `device` is doing right now, from /proc/asound. Empty `Params` when it is idle.

    When the address names a SUBDEVICE, only that subdevice is looked at. With the loopback tee
    several subdevices of one card are open at once and they need not share a rate -- a 48 kHz tap
    beside a 44.1 kHz engine feed -- so scanning the whole card would answer about the wrong stream.
    snd-aloop mirrors playback sub N to capture sub N, so the pair is read whichever end is open.

    `direction` is "c", "p" or "" for either; a loopback's parameters are set by whichever side
    opened first, so "either" is usually what a caller wants.
    """
    a = address(device)
    if a is None:
        return Params()
    d = a.proc_dir
    pcm = f"pcm{a.device}{direction}" if direction else f"pcm*"
    subs = [f"sub{a.subdevice}"] if a.subdevice is not None else ["sub*"]
    for sub in subs:
        got = _scan(f"{d}/{pcm}/{sub}/hw_params")
        if got:
            return got
    # A named subdevice that is not up yet: fall back to any of them, which for a single-stream card
    # is the same answer and for a loopback is at least the same cable.
    return _scan(f"{d}/{('pcm*' if not direction else pcm)}/sub*/hw_params") or Params()


def stream_open(device, direction: str = "") -> bool:
    """Is THIS exact subdevice being streamed right now?

    Deliberately not `running()`, which falls back to any subdevice of the card when the named one
    is closed -- correct when the question is "what parameters is this card carrying", and exactly
    wrong when the question is "is anyone writing cable 6", because the tee's own fan-outs would
    answer yes on its behalf forever.

    Reads `status` rather than `hw_params`: a stream that has been opened but not started reads
    `SETUP`, and only `RUNNING` means samples are moving. This is the activity signal the source
    arbiter runs on -- a streaming daemon opens its cable when a session starts and closes it when
    the session ends, which is a fact about the kernel rather than about shairport's or bluez's
    private interfaces, so nothing here breaks when either is upgraded.
    """
    import glob
    a = address(device)
    if a is None or a.subdevice is None:
        return False
    pcm = f"pcm{a.device}{direction}" if direction else "pcm*"
    for path in glob.glob(f"{a.proc_dir}/{pcm}/sub{a.subdevice}/status"):
        try:
            with open(path, encoding="utf-8") as fh:
                if "RUNNING" in fh.readline():
                    return True
        except OSError:
            continue
    return False


#: Anything below this is digital silence or dither, not programme. A connected-but-idle phone
#: streams exact zeros; music does not, even in a quiet passage.
SILENCE_DBFS = -90.0


def peak_dbfs(device, frames: int = 8820, rate: int = 44100, fmt: str = "S16_LE") -> float:
    """Loudest sample on `device` over a short listen, dBFS. -200.0 when it cannot be read.

    Needed because "the cable is open" is NOT the same as "audio is playing". shairport opens its
    cable when a session starts, but bluealsa-aplay opens its cable when a phone CONNECTS -- and
    macOS keeps an A2DP link up streaming digital silence for as long as the Mac is paired to it.
    Treating that as activity handed the bus to an idle laptop permanently, and the selected
    hardware input never played again: "Bluetooth being connected should not capture the audio --
    only if audio is actually being played to the device".

    A short listen through `arecord` rather than a permanent reader: the point is to sample a cable
    we are NOT feeding, briefly, without taking it away from whoever might want it next.
    """
    import subprocess
    try:
        # -t raw is NOT optional. arecord writes a WAV when its output is stdout, and the 44-byte
        # RIFF header read as int16 peaks at -1.4 dBFS -- so every cable measured as loud, including
        # one nothing was writing, and "is this stream making sound" answered yes for silence.
        #
        # plughw, NOT hw. A probe wants a LEVEL, not bit-exactness, and snd-aloop pins each cable to
        # whatever its writer opened: AirPlay's is S32_LE and Bluetooth's is S16_LE. Asking hw: for
        # a fixed S16_LE therefore succeeded on one and failed on the other with "Sample format non
        # available", so AirPlay could never look active and a stream that started there was never
        # switched to -- while Bluetooth, which happened to match, worked. Reported exactly that
        # way: "Bluetooth played, hot switch to AirPlay not working".
        dev = str(device)
        if dev.startswith("hw:"):
            dev = "plug" + dev
        r = subprocess.run(["arecord", "-D", dev, "-f", fmt, "-r", str(int(rate)),
                            "-c", "2", "-t", "raw", "-s", str(int(frames)), "-q", "-"],
                           capture_output=True, timeout=4.0)
        raw = r.stdout or b""
    except Exception:
        return -200.0
    if len(raw) < 4:
        return -200.0
    import numpy as np
    v = np.frombuffer(raw[: (len(raw) // 2) * 2], dtype="<i2")
    # Throw away the first half. The period delivered immediately after a capture opens carries
    # whatever was left in the ring -- stale frames from earlier real audio, or an opening
    # transient. Measuring it made an idle Bluetooth cable read as loud once every couple of
    # seconds, so the arbiter switched to it, found silence, switched back, and switched again:
    # 47 source changes and 26 opens of the DAC in one boot, which is the churn most likely to
    # have wedged that DAC's capture endpoint in the first place.
    v = v[v.size // 2:]
    if not v.size:
        return -200.0
    pk = float(np.max(np.abs(v.astype("float64")))) / 32768.0
    return 20.0 * float(np.log10(pk)) if pk > 0 else -200.0


def _scan(pattern: str) -> Params | None:
    for hp in sorted(glob.glob(pattern)):
        try:
            with open(hp, encoding="utf-8") as fh:
                txt = fh.read()
        except OSError:
            continue
        if "closed" in txt:
            continue
        r = re.search(r"^rate:\s*(\d+)", txt, re.M)
        f = re.search(r"^format:\s*(\S+)", txt, re.M)
        c = re.search(r"^channels:\s*(\d+)", txt, re.M)
        p = Params(int(r.group(1)) if r else None,
                   f.group(1) if f else None,
                   int(c.group(1)) if c else None)
        if p:
            return p
    return None


def capabilities(device, capture: bool = True) -> Params:
    """What `device` COULD do, asked of the driver with `--dump-hw-params` (which captures nothing).

    Assuming instead of asking was not survivable: the mains DAC's capture on this appliance offers
    S16_LE and S24_3LE only, so the tee's AirPlay default of S32_LE failed to open it outright and
    every consumer downstream saw silence with no error of its own. Ranges are resolved here, once.
    """
    return parse_hw_params(_hw_params_text(device, capture))


@dataclass(frozen=True)
class Offer:
    """Everything a device will ACCEPT, rather than the one value we would pick from it.

    `capabilities()` answers "what should this device use", which is the right question for one
    device on its own and the wrong one for a chain. Deciding each link separately is how the tee
    came to want 48000/S24_3LE from the optical input while the bus was pinned to AirPlay's
    44100/S32_LE: two correct local answers, incompatible as a system. Intersecting needs the SETS,
    so this keeps them.

    `rates` is (lo, hi) because ALSA reports a range and a range is never a value -- the rule
    `pick_in_range` exists for. `formats` is the offered names in the device's own order.
    """

    rates: tuple = ()                  # (lo, hi), empty when the device did not say
    formats: tuple = ()                # offered AND usable by the whole chain
    channels: tuple = ()               # (lo, hi)
    #: Everything the device listed, before the chain's own vocabulary was applied. Kept because
    #: "said nothing" and "said things, none of them usable" are different answers and only the
    #: second is a fault: a device offering S24_LE alone has a real problem, a device that could not
    #: be asked has not. Collapsing them is the mistake this whole module exists to stop.
    formats_offered: tuple = ()

    def accepts_rate(self, r: int) -> bool:
        return not self.rates or self.rates[0] <= int(r) <= self.rates[1]

    def accepts_format(self, f: str) -> bool:
        return not self.formats or f in self.formats

    def accepts_channels(self, c: int) -> bool:
        return not self.channels or self.channels[0] <= int(c) <= self.channels[1]

    def __bool__(self) -> bool:
        return bool(self.rates or self.formats_offered or self.channels)


def offers(device, capture: bool = True) -> Offer:
    """What `device` will accept, as sets. See `Offer` for why this is not `capabilities()`.

    A device that is IN USE cannot be asked -- `--dump-hw-params` needs to open it, and an engine
    already holds every DAC the appliance is playing through. Falling back to nothing there would be
    a plain error of reasoning: a device that is open is demonstrably accepting what it has open, so
    that is the answer. Without this the planner asked two busy DACs, heard nothing, and planned
    them for its default format when both were sitting there running S24_3LE.
    """
    o = parse_offer(_hw_params_text(device, capture))
    if o:
        return o
    live = running(device)
    if not live:
        return o
    return Offer(rates=(live.rate, live.rate) if live.rate else (),
                 formats=(live.format,) if live.format in FORMATS else (),
                 channels=(live.channels, live.channels) if live.channels else (),
                 formats_offered=(live.format,) if live.format else ())


def parse_offer(txt: str) -> Offer:
    """`--dump-hw-params` output -> Offer, keeping the ranges rather than resolving them."""
    def _range(key):
        m = re.search(rf"^{key}:\s*\[?(\d+)(?:\s+(\d+))?", txt, re.M)
        return (int(m.group(1)), int(m.group(2) or m.group(1))) if m else ()
    m = re.search(r"^FORMAT:(.*)$", txt, re.M)
    said = tuple(m.group(1).split()) if m else ()
    # Only formats the whole chain can carry: the tee's buffer is sized for 32-bit, and a name
    # CamillaDSP does not know cannot be written into its config whatever ALSA thinks of it.
    fmts = tuple(f for f in said if f in FORMATS)
    return Offer(rates=_range("RATE"), formats=fmts, channels=_range("CHANNELS"),
                 formats_offered=said)


def _hw_params_text(device, capture: bool = True) -> str:
    a = address(device)
    if a is None:
        return ""
    import subprocess
    tool = "arecord" if capture else "aplay"
    target = "/dev/null" if capture else "/dev/zero"
    try:
        r = subprocess.run([tool, "-D", str(device), "--dump-hw-params", "-d", "0", target],
                           capture_output=True, text=True, timeout=10.0)
        return (r.stderr or "") + (r.stdout or "")
    except Exception:
        return ""


def parse_hw_params(txt: str) -> Params:
    """`--dump-hw-params` output -> Params. Unmentioned fields stay None."""
    fmt = None
    m = re.search(r"^FORMAT:(.*)$", txt, re.M)
    if m:
        offered = m.group(1).split()
        fmt = next((f for f in FORMAT_PREFERENCE if f in offered), None)
    rate = None
    m = re.search(r"^RATE:\s*\[?(\d+)(?:\s+(\d+))?", txt, re.M)
    if m:
        rate = pick_in_range(int(m.group(1)), int(m.group(2) or m.group(1)),
                             PREFERRED_RATE, DEFAULT_RATE)
    ch = None
    m = re.search(r"^CHANNELS:\s*\[?(\d+)(?:\s+(\d+))?", txt, re.M)
    if m:
        ch = pick_in_range(int(m.group(1)), int(m.group(2) or m.group(1)), DEFAULT_CHANNELS)
    return Params(rate, fmt, ch)


def params(device, capture: bool = True) -> Params:
    """The practical answer: what it is doing, else what it can do.

    Running wins because for an S/PDIF receiver the capability range is only what the hardware could
    lock to, while the rate it HAS locked to is the one arriving.
    """
    live = running(device)
    if live.rate and live.format and live.channels:
        return live
    return capabilities(device, capture).merge(live)


def pin_hardware_volume(device) -> str:
    """Set an ALSA output card's own mixer to 0 dB. "" or why not. Best-effort by design.

    Antinode's master is a digital fader; a card that also has an analogue one gives the system two
    volume controls, and the second is invisible from the app. This appliance's DAC has an 8-step
    `PCM` control, and switching it off and on again came back at step 4 of 7 -- exactly -18 dB of
    silent attenuation, reported as "audio returned but volume dropped a lot". Worse than the level
    itself: attenuating in the ANALOGUE domain after the correction has already used its digital
    headroom means the listener turns the amplifier up and brings the noise floor with them.

    macOS has done this since the beginning (coreaudio_vol.set_output_volume(out, 1.0), "so
    Antinode's master is the single authoritative level control"). ALSA never did, so the same
    reasoning simply did not apply on the appliance that actually needs it.

    Failure is not an error: plenty of cards have no playback mixer at all, which is the ideal case.
    """
    import subprocess          # module-local: this file imports it per-function elsewhere, and
                               # relying on a name that was never imported is how this function
                               # came to fail every single time it was called (NameError, eaten
                               # by the caller's except Exception: pass) while looking installed.
    a = address(device)
    if not a:
        return "not an ALSA device"
    card = a.card_id or a.card
    done, tried = [], []
    for control in ("PCM", "Master", "Speaker", "Digital", "Headphone", "Line Out"):
        r = subprocess.run(["amixer", "-c", str(card), "sset", control, "100%", "unmute"],
                           capture_output=True, text=True, timeout=6)
        tried.append(control)
        if r.returncode == 0:
            done.append(control)
    # EVERY playback control, not the first that answers. This card has both `PCM` and `Speaker`
    # and only one of them was being set, so 24 dB of attenuation sat downstream of the one that
    # had just been pinned to unity.
    return "" if done else f"no playback mixer on {card} (tried {', '.join(tried)})"


def capture_sources(device) -> tuple:
    """(options, current) for a card's capture-source selector. ([], "") when it has none.

    A multi-input USB card has one ADC behind a selector, so which physical socket is live is a
    property of the card that nothing in the software could see. It cannot be guessed either:
    "the optical one" is usually right but a user may want Line deliberately, so this reports the
    choice and the UI makes it.
    """
    import subprocess
    a = address(device)
    if not a:
        return ([], "")
    card = a.card_id or a.card
    r = subprocess.run(["amixer", "-c", str(card), "sget", "PCM Capture Source"],
                       capture_output=True, text=True, timeout=6)
    if r.returncode != 0 or "Items:" not in r.stdout:
        return ([], "")
    items = re.findall(r"'([^']+)'", r.stdout.split("Items:", 1)[1].split("\n")[0])
    cur = re.search(r"Item0:\s*'([^']+)'", r.stdout)
    return (items, cur.group(1) if cur else "")


def select_capture_source(device, want: str) -> str:
    """Point a card's capture-source selector at `want` (e.g. "IEC958"). "" or why not.

    A multi-input USB card has one ADC behind a selector, and nothing in this project ever set it.
    A new optical input arrived selected to **Mic**, with the mic capture gain at 100% and +11 dB
    of boost, switched on -- so the appliance was recording an unconnected analogue input at full
    gain and the level meters showed programme material with nothing playing. Reported as "the
    input registers as if something is playing all the time".

    The unselected analogue inputs are muted as well. Leaving a floating mic input live behind the
    selector is asking for it to come back the next time something touches the mixer.
    """
    import subprocess
    a = address(device)
    if not a:
        return "not an ALSA device"
    card = a.card_id or a.card
    sel = subprocess.run(["amixer", "-c", str(card), "sget", "PCM Capture Source"],
                         capture_output=True, text=True, timeout=6)
    if sel.returncode != 0:
        return ""                      # no selector: single-input card, nothing to choose
    items = re.findall(r"'([^']+)'", sel.stdout.split("Items:", 1)[-1].split("\n")[0]) \
        if "Items:" in sel.stdout else []
    match = next((i for i in items if want.lower() in i.lower()), "")
    if not match:
        return f"{card} has no {want!r} input (offers {', '.join(items) or 'nothing'})"
    r = subprocess.run(["amixer", "-c", str(card), "sset", "PCM Capture Source", match],
                       capture_output=True, text=True, timeout=6)
    if r.returncode != 0:
        return f"could not select {match!r} on {card}"
    for dead in ("Mic", "Line"):
        if dead.lower() in match.lower():
            continue
        subprocess.run(["amixer", "-c", str(card), "sset", dead, "0%", "nocap", "mute"],
                       capture_output=True, text=True, timeout=6)
    return ""


# ---- cards -------------------------------------------------------------------------------------
#
# Card-level facts, as opposed to the per-PCM ones above. These lived in `alsamerge.py` until the
# card-merging feature was removed; they were never about merging, and this is where the rule at
# the top of this file says they belong.

#: The widest each card has EVER been seen to offer: {(card_id, "p"|"c"): channels}.
#:
#: Necessary because a card is only honest about its width while nothing holds it. ALSA reports the
#: OPEN parameters to everyone once a stream exists -- `--dump-hw-params` included -- so a card the
#: appliance is itself using answers with whatever it was opened at. On the 8xOUT HAT, whose capture
#: and playback share one DAI, our own program feeder opening capture at 2 channels made a 8-channel
#: card report "CHANNELS: 2" in both directions, and the Routing tab showed L and R for a card with
#: eight outputs.
#:
#: WIDEST-ever rather than most-recent, because the two answers are not symmetric: a narrower answer
#: is always a pin and never a capability, since hardware does not lose channels. Process-lifetime,
#: so swapping in a genuinely narrower card on the same id needs a restart -- worth it against
#: silently under-reporting a card the user is looking straight at.
_CARD_WIDTH: dict[tuple[str, str], int] = {}


def card_channels(card_id: str, capture: bool = False) -> int:
    """How many channels a card really has, playback by default. 0 when it has no such stream.

    Asked with `--dump-hw-params` and taking the TOP of the range, which is the one number here
    that means "the card's width". The old implementation read `pcmNx/sub0/hw_params` -- the
    RUNNING value -- and fell back to a literal `return 2  # assume stereo` when the device was
    idle, because a card's `sub0/info` carries no channel count at all. Neither source is a
    maximum, so for the 8xOUT it answered 2 whether the card was busy or free, and could not have
    answered 8 by either path. A running value is not a capability, exactly as a range is not a
    value.
    """
    cid = (card_id or "").split(":")[-1].split(",")[0]
    if not cid:
        return 0
    kind = "c" if capture else "p"
    # No stream of that direction at all -- HDMI-only, capture-only, or gone. Checked before
    # asking, so a card with no capture side costs nothing and never reaches the cache.
    if not os.path.isdir(os.path.join("/proc/asound", f"card{card_index(cid)}", f"pcm0{kind}")):
        return 0
    o = offers(f"hw:{cid}", capture=capture)
    n = int(o.channels[1]) if o.channels else 0
    key = (cid, kind)
    if n > _CARD_WIDTH.get(key, 0):
        _CARD_WIDTH[key] = n
    return _CARD_WIDTH.get(key, 0)


def card_index(card_id: str) -> str:
    """A card's /proc index as a string, or the id unchanged when it is already one."""
    cid = (card_id or "").strip()
    if cid.isdigit():
        return cid
    try:
        for name in os.listdir("/proc/asound"):
            if name.startswith("card") and name[4:].isdigit():
                with open(os.path.join("/proc/asound", name, "id"), encoding="utf-8") as fh:
                    if fh.read().strip() == cid:
                        return name[4:]
    except OSError:
        pass
    return cid


def list_cards() -> list[dict]:
    """The ALSA cards on this machine: [{id, index, name, out, in}].

    Read from /proc/asound rather than by parsing `aplay -l`, because the id (the short name used
    in `hw:Audio`) is what a config must reference and /proc has it directly. Channel counts come
    from `card_channels`, which asks the driver -- see there for why /proc cannot answer it.
    """
    out: list[dict] = []
    base = "/proc/asound"
    try:
        cards = sorted(
            (int(n[4:]), n) for n in os.listdir(base)
            if n.startswith("card") and n[4:].isdigit())
    except OSError:
        return out
    for idx, dirname in cards:
        cid = name = ""
        try:
            with open(os.path.join(base, dirname, "id"), encoding="utf-8") as fh:
                cid = fh.read().strip()
        except OSError:
            continue
        try:
            with open(os.path.join(base, "cards"), encoding="utf-8") as fh:
                txt = fh.read()
            m = re.search(rf"^\s*{idx}\s+\[{re.escape(cid)}\s*\][^\n]*\n\s+(.+)$", txt, re.M)
            name = m.group(1).strip() if m else cid
        except OSError:
            name = cid
        out.append({"id": cid, "index": idx, "name": name,
                    "out": card_channels(cid, capture=False),
                    "in": card_channels(cid, capture=True)})
    return out


def card_attenuation(card_id: str) -> dict | None:
    """The card's own hardware playback volume, or None when it has none / cannot be read.

    Returns {"control", "db", "percent"}. This is attenuation Antinode cannot see any other way:
    the engine's fader and the routing's trims can all be at 0 dB while the USB card quietly throws
    away 18 dB in its own mixer. It shows up as "everything is too quiet" with no explanation, and
    the usual response is to turn the amplifier up -- which leaves the whole system running with the
    digital signal attenuated and the analog gain compensating, the worst way round for noise.
    """
    import subprocess
    cid = (card_id or "").split(":")[-1].split(",")[0]
    if not cid:
        return None
    try:
        r = subprocess.run(["amixer", "-c", cid, "scontents"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    block, name = [], ""
    for line in r.stdout.splitlines():
        m = re.match(r"Simple mixer control '([^']+)'", line)
        if m:
            if block and any("pvolume" in b for b in block):
                break
            name, block = m.group(1), []
        block.append(line)
    if not name or not any("pvolume" in b for b in block):
        return None
    m = re.search(r"Playback \d+ \[(\d+)%\] \[(-?[\d.]+)dB\]", "\n".join(block))
    if not m:
        return None
    return {"control": name, "percent": int(m.group(1)), "db": float(m.group(2))}


def set_card_volume(card_id: str, percent: int = 100, control: str | None = None) -> str:
    """Set a card's own hardware playback volume. '' on success, else why not.

    Antinode wants this at maximum and the LEVEL set by the amplifier: attenuating in the card
    throws away digital resolution and then needs analog gain to make it back, which is the worst
    order for noise. `control` defaults to whatever playback control the card actually exposes --
    'PCM' on one USB card here, 'Headphones' on another -- so it is read rather than assumed.

    ⚠️ Raising this makes everything through the card louder by however much it was down. Callers
    must have told the user before using it.
    """
    import subprocess
    cid = (card_id or "").split(":")[-1].split(",")[0]
    if not cid:
        return "no card"
    if control is None:
        cur = card_attenuation(card_id)
        if not cur:
            return f"{cid} has no readable playback volume control"
        control = cur["control"]
    try:
        r = subprocess.run(["amixer", "-q", "-c", cid, "sset", control, f"{int(percent)}%"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    if r.returncode != 0:
        return (r.stderr or r.stdout).strip()[:200]
    # Persist it, or alsa-restore puts the old value back at the next boot -- which would silently
    # undo this and leave the system quiet again with no visible cause. Best-effort: writing
    # /var/lib/alsa/asound.state needs root, and failing to persist must not fail the change.
    try:
        subprocess.run(["alsactl", "store", cid], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    return ""
