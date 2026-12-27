"""Which source the loopback tee reads -- derived from the routing, not fixed at boot.

The tee is the appliance's single reader of the program: it opens ONE capture and copies every
frame to private fan-out subdevices, so each engine and the live tap get their own clean stream
without sharing a ring (see linux/antinode-tee.c). That part was never in question. What was fixed
at boot was WHICH capture it read -- the service unit named `hw:Loopback,1,0`, the AirPlay loopback
-- so a routing that captured from anything else left the tee copying a silent cable. Reported as
"the playback graphs aren't showing anything when routing input uses the DAC for input": the graphs
read the tap, the tap reads a fan-out, and the fan-outs carried nothing.

It is not only the graphs. A `hw:` capture admits ONE reader, so on a multi-card system the tee is
what makes a non-loopback source work AT ALL: without it the mains engine would hold the DAC's input
and the sub engine would find it busy.

So the source belongs to the routing, and this module is the translation: from what the user picked
in the capture picker to the ALSA string the tee should open. Two rules do most of the work.

* **A display name is resolved.** The picker stores what the target opens, which for a PortAudio
  device is a display name -- `USB HIFI Audio: Audio (hw:3,0)`. The tee is an ALSA program.
* **A loopback always resolves to subdevice 0.** The fan-outs ARE loopback subdevices, so a source
  of `hw:Loopback,1,1` would be the tee reading its own output: a feedback loop that would look like
  a hang. Subdevice 0 is where the program arrives; the rest belong to the tee.

Changing it restarts the tee, which interrupts audio, so `ensure` writes nothing when the source is
already right. The restart needs no privileges: the tee watches the env file this writes and exits
when it changes, and systemd's `Restart=always` brings it straight back with the new value.
"""
from __future__ import annotations

import os
import re

from . import devices as _dev
from .feeder import BUS_READ

#: **Which snd-aloop cable carries what. There is exactly one of these maps, and this is it.**
#:
#: There used to be three, and they disagreed (docs/agent-todo.md G3). `remote_base._FANOUTS` handed
#: engine 2 `hw:Loopback,1,2`; `remote_telemetry.BUS_METER_DEVICE` was `hw:Loopback,1,2` as well,
#: under a docstring asserting the cable had "no consumer at all"; and `_FANOUTS` also named 1,4 and
#: 1,5, which `antinode-tee.service` is never told to write. So a second output card would have put
#: two readers on one `hw:` capture (which admits exactly one) and a third and fourth card would
#: have read cables nobody feeds -- the "DAC dutifully plays an empty cable" failure this project
#: already has a name for. Latent only because this appliance currently has ONE output card.
#:
#: **Two output cards is a configuration this appliance has actually run** -- mains on one USB card
#: and the sub on another, which is what the per-card engine exists for in the first place. So the
#: engine keeps cables 1 and 2 and the BUS METER is the one that moves, to a cable of its own that
#: the unit now writes. Resolving the collision the other way (one engine cable, a second card
#: refused) was tried first and `test_a_secondary_engine_takes_the_buss_parameters_from_the_tee`
#: caught it -- a guard refusing a change, which is what they are for.
FANOUT_ROLES = {
    "engine": (1, 2),    # one per output CARD, in routing order. See TEE_OUTPUTS for the ceiling.
    "tap": (3,),         # the live spectrum tap
    "busmeter": (4,),    # the routing-independent per-input meter (busmeter.py)
}

#: The cables `linux/antinode-tee.service` actually tells the tee to write. A role naming a cable
#: outside this set is a consumer reading silence; `tests/test_tee.py` fails when they diverge.
#:
#: Cable 5 is deliberately NOT here. A third output card is possible -- the budget has room, since
#: 0 is the bus, 6 is AirPlay and 7 is Bluetooth -- but it has never been run, and a cable the unit
#: does not write is worse than a clear refusal. Adding one means a role above AND an output here
#: AND the matching `hw:Loopback,0,5` in the unit; the guard fails until all three agree.
TEE_OUTPUTS = (1, 2, 3, 4)

#: Every cable the tee writes. A tee SOURCE among these would be the tee reading its own output --
#: a feedback loop that looks like a hang.
FANOUT_SUBDEVICES = tuple(sorted(set(sum(FANOUT_ROLES.values(), ()))))


def fanout(role: str, index: int = 0) -> str:
    """The ALSA capture string for one cable of `role`. The only way to name a fan-out.

    Raises rather than falling back. The code this replaces did
    `_FANOUTS[i] if i < len(_FANOUTS) else _FANOUTS[-1]`, so a second output card was silently
    handed the FIRST card's cable -- two engines on one `hw:` capture, which admits one reader.
    That is the deadlock in `bus_params`'s docstring, arrived at from a different direction: an
    output whose DAC plays an empty cable while every component reports success. A loud failure
    when the appliance is asked for more engines than it has cables is strictly better than a
    silent one that takes half the speakers away.
    """
    cables = FANOUT_ROLES[role]
    if index >= len(cables):
        raise ValueError(
            f"the tee has {len(cables)} '{role}' fan-out(s) and something asked for number "
            f"{index + 1}. Supporting another output card means adding a cable to "
            f"tee.FANOUT_ROLES['{role}'] AND another output to linux/antinode-tee.service -- "
            f"reusing an existing one puts two readers on a capture that admits exactly one.")
    return f"hw:Loopback,1,{cables[index]}"

#: What the unit falls back to when nothing has been written: the AirPlay loopback, which is what
#: the appliance is for out of the box.
DEFAULT_SOURCE = "hw:Loopback,1,0"

#: How much audio a fan-out ring holds, in microseconds. **Mirrors `TEE_LATENCY_US` in
#: `linux/antinode-tee.c`**, which is where the tee actually sets it -- and mirrors are exactly the
#: two-owners problem this project keeps paying for, so `tests/test_tee.py` reads the C and fails
#: when they diverge.
#:
#: It is here because a number that lives only in the C still constrains the Python: this ring is
#: the latency the bus adds, and the owner keeps it short for movie lip-sync.
#:
#: ⚠️ **It is NOT the ring CamillaDSP's `target_level` refers to, and this docstring said it was.**
#: The claim -- "ask for more than the ring holds and it can never be reached, so the ring pins
#: full" -- is false. CamillaDSP's servo measures the delay of its PLAYBACK device (the DAC's own
#: 4096-frame ring plus queued chunks), not its capture. `/agent/engine` reporting `level` 2120 on
#: a day this ring was 1920 is the disproof, and it was on screen for hours before anyone read it:
#: a level larger than the ring cannot be a measurement of that ring. See the note in
#: `export.py` beside `target_level`, and docs/agent-todo.md B8.
FANOUT_LATENCY_US = 40000


def fanout_ring_frames(fs: int) -> int:
    """How many frames a fan-out holds at `fs`.

    NOT a ceiling on the engine's queue target, which is what the caller of this used to assume --
    that target is measured on the DAC, not here. This is the bus's latency contribution and the
    space the tee has to write a block into.
    """
    return int(FANOUT_LATENCY_US * fs / 1_000_000)


def env_path() -> str:
    """The file the unit reads its source from, and the tee watches for changes."""
    from .store import home
    return os.path.join(home(), "tee.env")


def source_for(capture: str, devices: list | None = None) -> str:
    """The ALSA capture string the tee should read for a routing that captures `capture`.

    `devices` is the target's device list (as `/agent/devices` reports it), used to resolve a name
    that carries no ALSA address of its own. Returns "" when nothing can be resolved -- the caller
    then leaves the tee alone rather than pointing it at a guess.
    """
    s = (capture or "").strip()
    if not s:
        return ""
    a = _dev.address(s)
    if a is None and devices:
        # A plain name we have to look up ("AirPlay", a CoreAudio name on a Mac target).
        for d in devices:
            if str(d.get("name", "")) == s:
                alt = str(d.get("source_device") or "")
                return source_for(alt, None) if alt and alt != s else ""
        return ""
    if a is None:
        return ""
    card = a.card
    if _dev.is_loopback(card):
        # The program arrives on subdevice 0. Everything else on this card is the tee's own output,
        # and reading that would be the tee feeding itself.
        return f"hw:{_dev.card_id(card)},1,0"
    return f"hw:{_dev.card_id(card)},{a.device}"


#: Everything about a device -- its parameters, its formats, its ranges -- comes from `devices` now.
#: This module used to carry its own copies of all three, which is how "CHANNELS: [1 8]" came to be
#: read as one channel here while three other modules read the same /proc files their own way.
DEFAULT_RATE = _dev.DEFAULT_RATE
DEFAULT_FORMAT = _dev.DEFAULT_FORMAT
FORMAT_PREFERENCE = _dev.FORMAT_PREFERENCE
pick_in_range = _dev.pick_in_range


def probe_params(device: str) -> dict:
    """{rate, format, channels} the tee should open `device` with -- what it actually supports.

    Assuming was not survivable: the mains DAC's capture on this appliance offers S16_LE and S24_3LE
    only, and the tee's default is AirPlay's S32_LE, so the open would have failed outright and every
    fan-out stayed silent. A rate the source is ALREADY streaming at wins, because an S/PDIF receiver
    is locked to what is arriving while its capability range is only what it could lock to.
    """
    return _as_dict(_dev.params(device))


def parse_hw_params(txt: str) -> dict:
    """`arecord --dump-hw-params` output -> {rate, format, channels}. Kept for its callers; the
    parsing, and the rule that a RANGE is never read as a value, live in devices."""
    return _as_dict(_dev.parse_hw_params(txt))


def _as_dict(p) -> dict:
    return {k: v for k, v in (("rate", p.rate), ("format", p.format),
                              ("channels", p.channels)) if v is not None}


def read_source() -> str:
    """The source the tee is currently configured with, or "" if it has never been written."""
    try:
        with open(env_path(), encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.strip().partition("=")
                if k == "ANTINODE_TEE_SOURCE":
                    return v.strip()
    except OSError:
        pass
    return ""


def _write_env(body: list) -> str:
    try:
        os.makedirs(os.path.dirname(env_path()), exist_ok=True)
        with open(env_path(), "w", encoding="utf-8") as fh:
            fh.write("\n".join(body) + "\n")
    except OSError as e:
        return f"could not write {env_path()}: {e}"
    return ""


def _bus_disagrees(wanted: list) -> str:
    """"" when the bus carries what was asked for, or a sentence naming the disagreement.

    `ensure` returns early when the env file already says the right thing, and that early return is
    only safe if the tee actually ACTED on it. It may not have: it starts before anything here runs,
    and if it read an older file it pinned the bus to those parameters instead -- after which the
    file and the bus agree with each other about nothing.

    Reported rather than repaired. Repairing means releasing every holder of a cable in dependency
    order, which is a deliberate interruption of the programme and not something to do from a
    start-up path on a guess. Saying it out loud is what turns a silent outage into a diagnosis.
    """
    if not wanted:
        return ""
    want = {}
    it = iter(wanted)
    for flag in it:
        val = next(it, "")
        want[flag] = val
    live = _dev.running(BUS_READ)
    if not (live.rate and live.format):
        return ""                          # nothing has the bus open: nothing to disagree with
    bad = []
    if want.get("-r") and str(live.rate) != want["-r"]:
        bad.append(f"rate {live.rate} but the source produces {want['-r']}")
    if want.get("-c") and str(live.channels) != want["-c"]:
        bad.append(f"{live.channels} channels but the source produces {want['-c']}")
    if not bad:
        return ""
    # Plain text, no warning sign: this string reaches the desktop's status line, and the built-in
    # ImGui font has no glyph for it -- `test_gui.py` catches a message that would draw as "?".
    return (f"the bus is pinned to the WRONG parameters: {'; '.join(bad)}. The tee started "
            f"before this ran and used a stale {env_path()}. Nothing will play correctly until "
            f"every holder of a loopback cable is released and restarted in order: "
            f"systemctl stop antinode-remote antinode-tee; systemctl start antinode-remote; "
            f"systemctl start antinode-tee")


def ensure(capture: str, devices: list | None = None) -> str:
    """Keep the tee on the BUS, carrying the parameters the program produces. What happened.

    The source no longer follows the routing -- it is always `hw:Loopback,1,0`, and how the program
    reaches that cable is `feeder.py`'s job. That inversion is what decouples everything sharing the
    tee from where the music comes from: measurement in particular used to require changing the
    program source, which is backwards, and switching the tee mid-measurement silenced every output
    because restarting it closes the fan-outs and the engines' capture dies with them.

    What DOES still follow the routing is the bus's parameters. snd-aloop pins a cable to whoever
    opens it first, and the tee opens first, so the tee's pin is what the program has to fit. Pin it
    to what the program source actually produces and nothing has to resample: a 48 kHz S24_3LE
    optical input plays into a 48 kHz S24_3LE bus. AirPlay keeps its own 44.1 kHz S32_LE, which
    shairport cannot vary anyway. Writers reach the bus through the plug layer (shairport does, the
    feeder does), so a mismatch converts rather than fails -- but matching means it does not have to.

    Writing this restarts the tee, so it is written only when the parameters actually change.
    """
    body = [f"ANTINODE_TEE_SOURCE={BUS_READ}"]
    p = _bus_params(capture, devices)
    if p is None:
        return (f"the routing captures {capture!r}, which is a loopback cable this appliance does "
                f"not recognise as one of its program sources, so the bus was LEFT AS IT IS "
                f"rather than re-pinned from a guess. Pick the input again in Routing: a capture "
                f"stored without its subdevice cannot say which cable of that card it means.")
    if p:
        body.append("ANTINODE_TEE_ARGS=" + " ".join(p))
    want = "\n".join(body) + "\n"
    try:
        with open(env_path(), encoding="utf-8") as fh:
            if fh.read() == want:
                # The file already says what we want -- but SAYING it is not CARRYING it. Check.
                #
                # This gap cost a twelve-minute outage on 2026-08-30. A wrong capture device wrote
                # wrong parameters here; the tee starts before this code runs, read them, and
                # pinned the bus to 2ch/44100. Correcting the device then changed nothing, because
                # the file now matched the decision and this returned early -- while the bus stayed
                # pinned wrong, the feeder's plug layer silently converted 8 channels down to 2 to
                # fit it, and the engine could not open its capture at all. Every component
                # reported success and the room was silent.
                #
                # A cache that can be wrong and is never compared against the thing it caches is
                # how a one-boot fault becomes a three-reboot one. So the comparison is against the
                # BUS, not against the file.
                return _bus_disagrees(p)
    except OSError:
        pass
    err = _write_env(body)
    if err:
        return err
    return f"tee bus -> {BUS_READ} ({' '.join(p) if p else 'default parameters'})"


def writer_open(capture: str) -> bool | None:
    """Is anything WRITING the cable this engine CAPTURES? None when the question does not apply.

    The fact that was missing on 2026-09-06, and its absence cost an hour of silence. `tee.env` had
    been pinned to 2 channels while the engine held its fan-out at 8, so `antinode-tee` failed to
    open that fan-out about twice a second -- `Channels count (2) not available for PLAYBACK` -- and
    every other instrument read healthy: the engine was RUNNING, its config was valid, its filters
    were loaded, the tee was up and reporting matched cable clocks. It was reading a cable nobody
    wrote, which no counter on either side is shaped to notice.

    snd-aloop mirrors playback subdevice N to capture subdevice N, so the writer is the SAME
    subdevice on the other half of the card. The direction is passed explicitly: `stream_open` with
    no direction globs both halves and would find the engine's own capture and answer yes on the
    writer's behalf -- which is the mirror-asking mistake this module already has one scar from.
    """
    a = _dev.address(capture)
    if a is None or not a.is_loopback or a.subdevice is None or a.device is None:
        return None
    other = f"hw:{a.card_id or a.card},{1 - int(a.device)},{a.subdevice}"
    return _dev.stream_open(other, "p" if int(a.device) == 1 else "c")


def bus_params() -> "_dev.Params":
    """What the bus CARRIES -- the single owner of that fact, for everyone who reads a fan-out.

    A fan-out has no parameters of its own. snd-aloop pins a subdevice to whoever opens it first and
    reflects that back at the other end, so probing a fan-out to learn what it carries is asking a
    mirror: if an engine gets there before the tee, the cable answers with the engine's own guess,
    the tee's open then FAILS, and that output goes silent while its DAC dutifully plays an empty
    cable. Observed as "the Routing view shows the SUB is not outputting anything and indeed I think
    bass is thin", with `/proc/asound/Loopback/pcm0p/sub2/hw_params` reading `closed` while the sub
    engine held the capture side at 48000/S24_3LE and the tee wanted 44100/S32_LE. Neither side
    yields: the tee retries once a second forever and the engine never restarts, so the deadlock is
    permanent rather than a glitch.

    The answer therefore comes from the tee, in three descending degrees of authority:

    1. **What the tee HAS open on the bus.** Reading `BUS_READ` is not asking a mirror -- the tee is
       the one holding it, and this is the pin every fan-out inherits. It is also the only source
       that survives the tee being overruled: `-r/-f/-c` are PREFERENCES, and shairport-sync holds
       the bus's write side permanently, so a bus already pinned to AirPlay's 44100/S32_LE stays
       there no matter what a hardware source would have preferred. Trusting the decision over the
       hardware put a secondary engine on 48000/S24_3LE against a 44100/S32_LE fan-out, and it
       simply refused to start.
    2. **The decision `ensure` wrote**, for the moment between writing it and the tee coming back.
    3. **A probe**, for a bus this has never configured at all.
    """
    from .feeder import BUS_READ as _bus
    live = _dev.running(_bus)
    if live.rate and live.format:
        return live.or_default()
    args = ""
    try:
        with open(env_path(), encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.strip().partition("=")
                if k == "ANTINODE_TEE_ARGS":
                    args = v.strip()
    except OSError:
        pass
    toks = args.split()
    got = {}
    for flag, key in (("-r", "rate"), ("-f", "format"), ("-c", "channels")):
        if flag in toks:
            i = toks.index(flag)
            if i + 1 < len(toks):
                got[key] = toks[i + 1]
    if not got:
        return _dev.params(BUS_READ).or_default()
    return _dev.Params(int(got["rate"]) if "rate" in got else None,
                       got.get("format"),
                       int(got["channels"]) if "channels" in got else None).or_default()


def program_source(capture: str, devices: list | None = None) -> dict | None:
    """The named program source `capture` selects, or None if it is not one of them.

    Matched on the CABLE -- card, device and subdevice -- because that is the identity. The same
    cable arrives spelled several ways (`hw:`, `plughw:`, a picker label carrying the address in
    brackets, a card by index or by id), and every one of them means the same socket.

    A capture that carries no address at all is matched by LABEL instead ("AirPlay"), and failing
    that is looked up in `devices` the way `source_for` does -- the desktop hands over a display
    name, and a name is how a source is chosen before it is ever an address.

    An address that names a card and a device but NO subdevice matches nothing on purpose. On a
    card carrying UPnP, the optical input and the live tap it names all three, and there is no
    honest way to pick one; see `_bus_params` for what the caller does with that.
    """
    from . import sources as _src
    named = _src.program_sources()
    text = (capture or "").strip()
    if not text:
        return None
    for s in named:
        if text.lower() in (str(s.get("label", "")).lower(), str(s.get("kind", "")).lower()):
            return s
    want = _dev.address(text)
    if want is None:
        for d in devices or []:
            if str(d.get("name", "")) == text:
                alt = str(d.get("source_device") or "")
                return program_source(alt) if alt and alt != text else None
        return None
    if want.subdevice is None:
        return None
    for s in named:
        got = _dev.address(str(s.get("device") or ""))
        if got is None:
            continue
        same_card = (got.card_id or got.card) == (want.card_id or want.card)
        if same_card and got.device == want.device and got.subdevice == want.subdevice:
            return s
    return None


def _bus_params(capture: str, devices: list | None = None) -> list:
    """The `-r/-f/-c` the bus should be pinned to, given what the program source produces.

    A hardware source is ASKED (it dictates: this appliance's DAC capture offers S16_LE and
    S24_3LE only, never the S32_LE default).

    A NAMED source -- AirPlay, Bluetooth, UPnP, the optical input -- declares its own parameters in
    `sources.program_sources()`, and that declaration is the answer. It cannot come from the cable:
    snd-aloop reports whatever its writer last pinned, or its own 32-channel maximum when nobody
    holds it, so the reading changes under you and says nothing at all while the receiver is off.

    ⚠️ **This used to read "a loopback source is AirPlay, whose parameters are policy" and return
    44100/S32_LE/2 for EVERY loopback.** That was true when shairport wrote the bus itself and was
    the only cable. It stopped being true when each source got its own cable and a feeder in
    between -- shairport now writes `plughw:Loopback,0,6`, bluealsa `,0,7`, gmediarender
    `plughw:Loopback2,0,0`, `spdif-out` `plughw:Loopback2,0,1` -- and the stale sentence then
    pinned the bus to AirPlay's 44.1 kHz STEREO whenever the 48 kHz six-channel optical input was
    selected. Nothing reported an error: `put_config` returned success, the tee restarted, and it
    then failed to open the engine's eight-channel fan-out roughly twice a second for an hour
    (`Channels count (2) not available for PLAYBACK`) while the room was silent. Measured on
    2026-09-06; it had already caused a twelve-minute outage on 2026-08-30 from the same root.
    """
    named = program_source(capture, devices)
    if named:
        cable = str(named.get("device") or "")
        # The cable's LIVE parameters when a writer holds it -- a measurement beats a declaration,
        # and it is how a variable source (UPnP plays whatever rate the track is) gets pinned to
        # what is actually arriving rather than to its most common case.
        #
        # Gated on `stream_open`, which asks about THIS cable. `running` alone is the wrong
        # instrument: when the named subdevice is closed it falls back to any subdevice of the
        # card, deliberately -- correct for "what is this card carrying", and wrong here. Measured
        # on the appliance while writing this: a closed AirPlay cable answered with the BUS's
        # 8ch/48000, and every closed cable on Loopback2 answered with the optical bridge's
        # 6ch/S16_LE. Both are the neighbour's parameters, and pinning the bus to a neighbour is
        # the whole fault this function is being fixed for.
        live = _dev.running(cable) if _dev.stream_open(cable) else _dev.Params()
        rate = int(live.rate or named.get("rate") or _dev.PREFERRED_RATE)
        chan = int(live.channels or named.get("channels") or _dev.DEFAULT_CHANNELS)
        # RATE and WIDTH follow the source; FORMAT does not. Every one of these sources reaches the
        # bus through the plug layer, which converts sample formats for free and losslessly into a
        # wider one -- so taking the source's format buys nothing and can only cost. The optical
        # bridge writes its cable S16_LE, and a bus pinned to match would hand the engine's FIR
        # 16 bits of headroom where 32 were available at no price.
        #
        # Rate is different, and is why this is not simply "the appliance's format everywhere": a
        # bus at 48 kHz makes shairport's plug layer resample AirPlay's 44.1, displacing
        # CamillaDSP's AsyncSinc -- the better resampler, and the one the drift servo acts on.
        return ["-r", str(rate), "-f", str(_dev.DEFAULT_FORMAT), "-c", str(chan)]
    src = source_for(capture, devices)
    a = _dev.address(src) if src else None
    if a is not None and a.is_loopback and src != BUS_READ:
        # A loopback cable that is neither the bus nor one of this appliance's program sources.
        # There is no honest answer, and the DISHONEST one is what caused the outage: a guess of
        # 44100/2ch pinned the bus to AirPlay's parameters while the six-channel optical input was
        # selected, and the tee then could not open the engine's fan-out at all.
        #
        # None means "cannot tell". `ensure` leaves the bus exactly as it is and says why -- a bus
        # that keeps working is strictly better than one re-pinned from a guess, and this is
        # reachable from an ordinary routing file: a capture stored before `stable_device` kept the
        # subdevice reads `hw:Loopback2,1`, which names three different cables.
        return None
    # THE BUS ITSELF as the capture device is the legacy spelling of "AirPlay", from when shairport
    # wrote the bus directly instead of its own cable. Its parameters stay policy rather than a
    # measurement -- probing the bus asks the tee what the tee last pinned -- and they stay
    # AirPlay's, because letting the tee choose 48 kHz puts shairport's plug layer in front of
    # CamillaDSP's AsyncSinc, which is the better resampler and the one the drift servo acts on.
    if a is None or a.is_loopback:
        return ["-r", str(_dev.DEFAULT_RATE), "-f", _dev.DEFAULT_FORMAT,
                "-c", str(_dev.DEFAULT_CHANNELS)]
    p = _dev.params(src)
    out = []
    if p.rate:
        out += ["-r", str(int(p.rate))]
    if p.format:
        out += ["-f", str(p.format)]
    # The card's FULL width, not `params`' stereo preference. The bus carries whatever the source
    # produces, and a multichannel source is exactly the case the preference gets wrong: with the
    # program feeder reading the HAT's 5.1 input at 8 channels, a bus pinned to 2 silently
    # downmixed it through `plughw` and then refused the engine's 8-channel capture outright
    # (`snd_pcm_hw_params_set_channels ... Invalid argument`). Narrowing here cannot be undone
    # downstream -- the channels are already summed away -- so the bus takes the wide answer and
    # the routing leaves what it does not use silent.
    a_src = _dev.address(src)
    n = _dev.card_channels(a_src.card_id or a_src.card, capture=True) if a_src else 0
    if n or p.channels:
        out += ["-c", str(int(n or p.channels))]
    return out
