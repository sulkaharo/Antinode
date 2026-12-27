"""One negotiation over the whole signal path, instead of a decision at every link.

`devices.py` fixed the READING problem: there is now one answer to "what can this device do", and
no module parses `/proc` or `--dump-hw-params` on its own any more. That was necessary and it was
not sufficient, because every rate/format failure since has been a DECIDING problem, and deciding
was still local:

* `camilla.start` took the capture format from whatever CamillaDSP listed first, then probed the
  cable for a rate.
* `tee._bus_params` took the bus's parameters from the program source's capabilities.
* `remote._group_reconcile` took a secondary engine's capture from its own fan-out.
* `export.build_device_config` defaulted to `capture_format="S32_LE"`, `playback_format="F32_LE"`.

Nine independent deciders on ONE chain. The thing that makes local decisions unsound here is that
the links are COUPLED: snd-aloop fixes a cable's parameters to whoever opens it first, and holds
them for as long as either end is open, so a choice at one link becomes a constraint on every other.
The subwoofer failure is the clean example -- the tee correctly read the optical input (48000,
S24_3LE), the engine correctly read its fan-out (its own stale pin), and both were right about the
device they asked and wrong about the system. No amount of asking devices more carefully fixes that.
The chain has to be solved once, as a chain.

So this module does two things, and they are different jobs:

**`build()` plans.** From the routing plus each device's `Offer`, it assigns a rate, format and
channel count to every link, and says why. Its rules are the ones the project learned by breaking:

1. A range is never a value (`devices.pick_in_range`).
2. An already-pinned cable is a CONSTRAINT, not a preference. shairport-sync holds the bus's write
   side permanently, so a bus pinned to AirPlay's 44100/S32_LE stays there whatever a hardware
   source would have preferred -- and every fan-out inherits it.
3. A fan-out carries the bus exactly, and an engine's capture equals its fan-out exactly. These are
   raw `hw:` opens: nothing converts, so a mismatch is a failed open, not a quiet resample.
4. An engine's playback must be in its DAC's offer AND in CamillaDSP's own format vocabulary.
5. The correction's rate is the one free choice, so spend it on making the DACs resample nothing.

**`verify()` checks the plan against reality.** Every link is compared with what the device actually
has open. This is the part that was missing entirely: the subwoofer played an empty cable for a
whole session while every component reported success, because nobody ever asked whether the system
as a whole matched what was intended. A mismatch here names the link, the plan and the fact.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import devices as _dev

#: Formats CamillaDSP will accept in a config, in the same preference order the rest of the chain
#: uses. Narrower than ALSA's vocabulary: S24_LE is offered by real hardware and rejected by
#: CamillaDSP 4.1.3, which is why a format is never taken from the device alone.
ENGINE_FORMATS = tuple(_dev.FORMATS)


@dataclass(frozen=True)
class Link:
    """One hop in the path, with the reason it carries what it carries.

    `why` is not decoration. When a link ends up somewhere surprising the question is always "who
    decided this", and before this existed the answer took a session of reading /proc by hand.
    """

    name: str                       # "the bus", "fan-out 2", "sub engine capture", "sub DAC"
    device: str
    params: _dev.Params
    why: str = ""
    #: False for a link nothing can be done about -- a cable another process pinned first. Recorded
    #: so `verify` reports a divergence there as a constraint we mis-read, not a setting to change.
    chosen: bool = True


@dataclass
class Plan:
    fs: int = _dev.PREFERRED_RATE
    links: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    #: Things the plan DID that the user did not ask for and would otherwise not see. Distinct
    #: from `problems`, which block: a note is a silent adjustment that worked, and the reason it
    #: is recorded at all is that a silent adjustment which works is the kind that gets rediscovered
    #: the hard way six months later.
    notes: list = field(default_factory=list)

    def link(self, name: str):
        return next((l for l in self.links if l.name == name), None)

    def describe(self) -> list:
        return [f"{l.name}: {l.device} @ {l.params.rate} Hz {l.params.format} "
                f"x{l.params.channels} ({l.why})" for l in self.links]


def choose_fs(out_offers: dict, prefer: int = _dev.PREFERRED_RATE) -> tuple:
    """The correction's rate, and why. `out_offers` is {device: Offer} for the output DACs.

    The one genuinely free choice in the chain, so it is spent on making the DACs resample nothing:
    a rate every output accepts costs no conversion at the last hop, which is the hop where a
    conversion is least welcome. Falls back to the preferred rate when nothing can be asked -- an
    unanswerable device is not evidence of anything, and refusing to plan would be worse.
    """
    usable = [o for o in out_offers.values() if o and o.rates]
    if not usable:
        return int(prefer), "nothing could be asked, so the correction's usual rate"
    if all(o.accepts_rate(prefer) for o in usable):
        return int(prefer), f"every output accepts {prefer} Hz, so nothing resamples at the DACs"
    # The highest rate they can all do. Highest rather than lowest: the correction is designed at
    # this rate and its top octave is what a low rate would cost.
    hi = min(o.rates[1] for o in usable)
    lo = max(o.rates[0] for o in usable)
    if lo > hi:
        return int(prefer), "the outputs share no rate; see problems"
    return int(hi), f"the highest rate all outputs share ({lo}-{hi} Hz)"


def choose_format(offer, prefer: str = "") -> str:
    """The widest format the device offers that the engine can also name.

    Widest because the chain only ever copies -- there is nothing to gain from narrowing, and
    nothing wider than 32-bit fits the tee's buffer.
    """
    allowed = [f for f in _dev.FORMAT_PREFERENCE if f in ENGINE_FORMATS]
    if prefer and (not offer or offer.accepts_format(prefer)) and prefer in allowed:
        return prefer
    if not offer or not offer.formats:
        return _dev.DEFAULT_FORMAT
    return next((f for f in allowed if f in offer.formats), _dev.DEFAULT_FORMAT)


def build(*, source: str = "", source_offer=None, bus_pinned=None, fanouts: list | None = None,
          outputs: dict | None = None, out_channels: dict | None = None,
          bus_channels: int = _dev.DEFAULT_CHANNELS) -> Plan:
    """Solve the whole path at once.

    `bus_pinned` is what the bus ALREADY carries, when something holds it -- shairport-sync does,
    permanently, on the appliance. It is passed in rather than assumed because it is the one input
    that overrules everything else: rule 2 above, and the reason the subwoofer's engine was
    configured for a rate the bus was never going to have.

    `outputs` is {device: Offer} for the DACs, `out_channels` {device: n} for how many channels each
    engine drives. `fanouts` are the cable names the tee writes.
    """
    outputs = outputs or {}
    out_channels = out_channels or {}
    p = Plan()
    p.fs, why_fs = choose_fs(outputs)

    # -- the bus, which everything upstream of the engines inherits ---------------------------
    if bus_pinned and bus_pinned.rate and bus_pinned.format:
        bus = bus_pinned.or_default()
        bus_why, chosen = ("already open at these parameters, so this is a constraint rather "
                           "than a choice"), False
    elif source_offer:
        # A hardware source dictates: it is the only link with no say in what arrives at it.
        rate = source_offer.rates[1] if source_offer.rates else _dev.DEFAULT_RATE
        if source_offer.accepts_rate(p.fs):
            rate = p.fs
        bus = _dev.Params(int(rate), choose_format(source_offer), bus_channels).or_default()
        bus_why, chosen = f"what {source or 'the program source'} produces", True
    else:
        bus = _dev.Params(_dev.DEFAULT_RATE, _dev.DEFAULT_FORMAT, bus_channels)
        bus_why, chosen = "AirPlay writes the bus itself, and shairport emits nothing else", True
    # Named, not left blank. `describe()` printed "the bus:  @ 48000 Hz S32_LE x8" with a hole where
    # the device belongs, which reads as a missing value -- and "which cable IS the bus" is exactly
    # the question a link exists to answer. Both ends, because the bus is a snd-aloop cable PAIR and
    # naming only one of them is how "is this the read side or the write side" gets guessed.
    from .feeder import BUS_READ, BUS_WRITE
    p.links.append(Link("the bus", f"{BUS_WRITE} -> {BUS_READ}", bus, bus_why, chosen))

    # -- fan-outs and engine captures: the bus, exactly ---------------------------------------
    for i, fan in enumerate(fanouts or []):
        p.links.append(Link(f"fan-out {i}", fan, bus,
                            "a fan-out carries the bus exactly; nothing converts on a hw: open"))

    # -- the DACs -----------------------------------------------------------------------------
    for dev, offer in outputs.items():
        n = int(out_channels.get(dev) or _dev.DEFAULT_CHANNELS)
        # Size to what the CARD accepts, not to how many channels the routing happens to drive. A
        # sub alone on a stereo DAC is one strip and still needs a 2-channel stream: cheap USB cards
        # accept EXACTLY their channel count and reject anything narrower. The route mixer leaves
        # the unused channels silent.
        if offer and offer.channels and n < offer.channels[0]:
            n = int(offer.channels[0])
        # Channels come in PAIRS on real hardware, and an ALSA range does not say so. "CHANNELS:
        # [2 8]" on the 8xOUT HAT means 2, 4, 6 or 8 -- odd counts are refused outright, because
        # the card is four stereo I2S data lines rather than an eight-slot TDM frame. So a 2.1
        # routing, which drives 3 outputs, could NEVER open this card: `snd_pcm_hw_params_set_
        # channels ... Invalid argument (22)`, with the range alone giving no hint why. Round an
        # odd count up to the next pair and leave the spare channel silent, exactly as the clamp
        # above leaves a stereo card's unused half silent. Capped at the card's own maximum, so
        # this can never invent a channel the hardware does not have.
        if n % 2 and offer and offer.channels and n < offer.channels[1]:
            n += 1
            p.notes.append(f"{dev} is driven with {n} channels rather than {n - 1}: audio cards "
                           f"take channels in pairs, so the odd one out is left silent")
        fmt = choose_format(offer)
        rate = p.fs if (not offer or offer.accepts_rate(p.fs)) else None
        if rate is None:
            p.problems.append(
                f"{dev} does not accept {p.fs} Hz"
                + (f" (it offers {offer.rates[0]}-{offer.rates[1]})" if offer.rates else ""))
            rate = offer.rates[1] if offer.rates else p.fs
        if offer and offer.formats_offered and not offer.formats:
            # It ANSWERED, and nothing it named is usable -- a real fault, unlike a device that
            # could not be asked at all. S24_LE alone is the case that happens: real hardware
            # offers it and CamillaDSP will not name it.
            p.problems.append(f"{dev} offers no format the engine can use "
                              f"(it offers {' '.join(offer.formats_offered)})")
        if offer and not offer.accepts_channels(n):
            p.problems.append(f"{dev} does not accept {n} channels"
                              + (f" (it offers {offer.channels[0]}-{offer.channels[1]})"
                                 if offer.channels else ""))
        p.links.append(Link(f"{dev} playback", dev, _dev.Params(int(rate), fmt, n),
                            f"the correction's rate -- {why_fs}"))
    return p


def verify(plan: Plan, running=None) -> list:
    """What the machine is actually doing, where it differs from the plan. [] when it agrees.

    The check that did not exist. Every component reported success while the subwoofer played an
    empty cable, because success was only ever measured per component: the tee retried an open that
    could not succeed, the engine read a cable nobody was writing, and both were "fine". A plan is
    only worth having if something compares it with the world.

    A link that is simply CLOSED is not reported -- an engine that has not started yet is a normal
    moment, not a fault. What is reported is a link that is open carrying something else.
    """
    look = running or _dev.running
    out = []
    for l in plan.links:
        if not l.device:
            continue
        try:
            live = look(l.device)
        except Exception:
            continue
        if not live:
            continue                      # closed: nothing is claimed about it
        for field_, label in (("rate", "rate"), ("format", "format"), ("channels", "channels")):
            want, got = getattr(l.params, field_), getattr(live, field_)
            if want is None or got is None or want == got:
                continue
            out.append(
                f"{l.name} ({l.device}) is open at {label} {got}, but the path is planned for "
                f"{want} -- {l.why}"
                + ("" if l.chosen else " [this link is pinned by another process]"))
    return out
