"""Name the program sources, so "where does AirPlay come in?" has a visible answer.

AirPlay is not a playback device -- it is where the *signal* enters. shairport-sync writes
the AirPlay stream into one side of an ALSA loopback and CamillaDSP captures the other side,
so to the routing the AirPlay source is a *capture* device: `plughw:Loopback,1,0`, which the
device picker shows as the meaningless "Loopback: PCM (hw:3,1)". Nothing said that cryptic
loopback IS the AirPlay input, which is exactly the confusion this removes.

This detects the receivers running on the host and maps each to the capture endpoint it
feeds, so the picker can label it "AirPlay" and the UI can explain the path. Detection only --
the loopback and the receiver are set up by pi-setup / by hand; this just recognises them.

Bluetooth (bluez-alsa) will slot in here the same way once it exists: another receiver
writing a loopback, another named capture source.
"""
from __future__ import annotations

import os
import re


#: Format spellings live in devices.FORMATS now -- one table, because the ALSA and CamillaDSP
#: names differ by an underscore and the byte width is derivable from neither. Aliased here for the
#: modules that already import these names.
from .devices import camilla_format as _to_camilla_fmt  # noqa: E402


def loopback_native(device: str):
    """(rate, camilla_format) a snd-aloop loopback is actually running at, or None.

    Thin wrapper over `devices.running`, kept because half the codebase calls it by this name. What it
    adds is the loopback GUARD: the answer is only meaningful for a cable whose parameters are set by
    whoever writes it. For a hardware capture the caller wants `devices.params`, which asks the driver
    rather than reading a stream that may not be running.

    An AirPlay loopback is fed by shairport at 44.1 kHz -- shairport CANNOT emit 48 kHz -- so the
    engine captures at THAT rate and resamples up internally, rather than demanding 48 kHz of a
    44.1 kHz device and failing snd_pcm_hw_params.
    """
    from . import devices
    a = devices.address(device)
    if a is None or not (a.is_loopback or "loopback" in (device or "").lower()):
        return None
    p = devices.running(device)
    return (p.rate, p.camilla) if (p.rate and p.format) else None


def _loopback_mirror(output_device: str) -> str | None:
    """The CAPTURE endpoint that hears what a receiver PLAYS to `output_device`.

    snd-aloop is two halves: whatever is written to `hw:Loopback,0,N` appears on
    `hw:Loopback,1,N`, and vice versa. A receiver plays to side 0; the correction captures
    side 1 of the same subdevice. Returns a `plughw:` string (format-tolerant, which the
    capture side needs) or None if the output is not a loopback.
    """
    m = re.search(r"Loopback,\s*(\d+)\s*,\s*(\d+)", output_device or "")
    if not m:
        return None
    dev, sub = int(m.group(1)), int(m.group(2))
    mirror = 1 - dev if dev in (0, 1) else 0
    return f"plughw:Loopback,{mirror},{sub}"


def _shairport_output() -> str | None:
    """The output_device shairport-sync is configured with, or None if it is not set up."""
    for path in ("/etc/shairport-sync.conf", os.path.expanduser("~/.config/shairport-sync.conf")):
        try:
            with open(path, encoding="utf-8") as fh:
                txt = fh.read()
        except OSError:
            continue
        m = re.search(r'^\s*output_device\s*=\s*"([^"]+)"', txt, re.M)
        if m:
            return m.group(1)
    return None


def _running(unit: str) -> bool:
    import subprocess
    try:
        r = subprocess.run(["systemctl", "is-active", unit],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return False


def program_sources() -> list[dict]:
    """Named receivers on this host: [{kind, label, device, active}].

    `device` is the ALSA capture string to hand the engine; `label` is what to show. `active`
    says the receiver is actually running, so the UI can distinguish "set up but off" from
    "playing".

    `channels` and `rate` are what the SOURCE produces, which is not what the cable reports. A
    snd-aloop cable answers with whatever its writer last pinned it to -- or with snd-aloop's own
    32-channel maximum when nobody holds it -- so asking the cable gives an answer that changes
    under you and is meaningless while the receiver is off. These two numbers are the single owner
    of "what does this program source produce", and `tee._bus_params` pins the bus from them:
    getting them from anywhere else is what pinned the bus to AirPlay's 44100/2ch while the
    optical input was selected, and silenced the appliance for an hour on 2026-09-06.
    """
    from . import feeder, plat
    out: list[dict] = []
    if not plat.IS_LINUX:
        return out                       # snd-aloop / shairport is the Linux appliance path
    sp_out = _shairport_output()
    if sp_out:
        cap = _loopback_mirror(sp_out)
        if cap:
            # channels=2: shairport-sync always outputs stereo. The loopback DEVICE reports 32
            # (snd-aloop's default max), but only two of them ever carry signal -- so the
            # source, not the device, defines the real input width. Without this, picking
            # AirPlay in Routing drew 32 input strips.
            out.append({"kind": "airplay", "label": "AirPlay", "device": cap,
                        "channels": 2, "rate": 44100,
                        "active": _running("shairport-sync")})

    # The other three, whose cables `feeder.py` owns. **They were missing entirely until
    # 2026-09-06**, and the consequence was not an error anywhere: this list is what
    # `annotate()` labels capture devices from, so UPnP, Bluetooth and the optical input each
    # appeared in the picker as a raw `Loopback: PCM (hw:10,1)` with thirty-two input strips,
    # while `feeder.sources()` -- the list the arbiter actually plays from -- had all of them.
    # Two lists enumerating the same fact and disagreeing is the invariant this repo has a rule
    # about, so the cable strings come from feeder rather than being spelled again here.
    #
    # `active` means "the receiver that writes this cable is running", which is what lets the UI
    # say "set up but off" rather than showing nothing. It is deliberately NOT the arbiter's
    # sense of active ("a writer is streaming AND making sound") -- that one decides the bus,
    # this one decides a label.
    for kind, label, device, channels, rate, unit in (
        ("bluetooth", "Bluetooth", feeder.BLUETOOTH_READ, 2, 44100,
         "antinode-bluealsa-aplay"),
        ("upnp", "UPnP", feeder.UPNP_READ, 2, 44100, "antinode-upnp"),
        # Six, because `spdif-out` opens the cable at a constant six channels whatever the TV is
        # sending -- stereo PCM goes in 0 and 1 with the rest silent, so the width never changes
        # under a reader. Clamping to 2 here would hide four real channels of a 5.1 film.
        #
        # 48000 for the same reason: `spdif-out` is OURS and is run with `--rate 48000`
        # (linux/antinode-spdif.sh), resampling the TV's clock onto the appliance's. So this is a
        # statement of how we configured the bridge, not a guess about the television.
        ("toslink", "TOSLINK (optical)", feeder.TOSLINK_READ, 6, 48000, "antinode-spdif"),
    ):
        out.append({"kind": kind, "label": label, "device": device, "channels": channels,
                    "rate": rate, "active": _running(unit)})
    return out


def annotate(devices: list[dict]) -> list[dict]:
    """Tag any capture device that is a named source with `source_label` and `source_kind`.

    Mutates and returns the list. The device's real `name` is left alone -- it is what opens
    the ALSA device -- so a picker can show the friendly label while still handing the engine
    the string that works.
    """
    srcs = program_sources()
    if not srcs:
        return devices

    def _label(s):
        return s["label"] + ("" if s["active"] else " (not playing)")

    def _apply(d, s):
        d["source_label"] = _label(s)
        d["source_kind"] = s["kind"]
        d["source_device"] = s["device"]
        # The loopback device reports 32 channels; the source may be stereo. Clamp the input
        # width to the source's real channel count so Routing draws two input strips, not
        # thirty-two -- and note the optical input is SIX, so this is a clamp and not a
        # constant. Keep the device's own count if it is somehow smaller.
        sc = int(s.get("channels", 0) or 0)
        if sc and int(d.get("in", 0) or 0) > sc:
            d["in"] = sc
        return d

    # A PortAudio device is one (card, DEV) pair, but snd-aloop puts EIGHT cables on each --
    # so several sources can land on one device entry and only one of them can be named. That
    # is not a labelling nicety: `source_device` is the string the Routing tab hands the engine,
    # so a shared entry silently selects one particular cable.
    #
    # Where a device carries exactly one source, tag it as before. Where it carries several,
    # leave it unlabelled and add ONE ENTRY PER SOURCE instead, each with its own full ALSA
    # string. That is the only way the picker can address `hw:Loopback2,1,1` (the optical input)
    # separately from `hw:Loopback2,1,0` (UPnP), because a PortAudio device name carries the
    # card and the half but never the subdevice.
    extra: list[dict] = []
    for d in devices:
        nm = str(d.get("name", ""))
        here = [s for s in srcs if _same_loopback(nm, s["device"])]
        if len(here) == 1:
            _apply(d, here[0])
        elif len(here) > 1:
            for s in here:
                # A deliberately invalid PortAudio index: nothing may open these by index, and a
                # negative one fails loudly instead of opening some unrelated device. Everything
                # that consumes these entries uses `source_device`, which is an ALSA string.
                extra.append(_apply({"index": -1 - len(extra),
                                     "name": f'{s["label"]} ({s["device"]})',
                                     "in": int(d.get("in", 0) or 0), "out": 0}, s))
    devices.extend(extra)
    return devices


def _card_index(card_id: str) -> int | None:
    """ALSA card INDEX for a card id like "Loopback2", or None if it cannot be resolved.

    query_devices names a device by index (`hw:10,1`); a source names it by id
    (`hw:Loopback2,1,1`). Comparing them needs this mapping, and there is no way around it --
    the index is assigned at module load and is not derivable from the name.
    """
    try:
        from . import devices as _dev
        for c in _dev.list_cards():
            if str(c.get("id", "")) == card_id:
                return int(c["index"])
    except Exception:
        pass
    return None


def _same_loopback(device_name: str, source_device: str) -> bool:
    r"""Do a query_devices name and a source's ALSA string point at the same loopback *half*?

    snd-aloop has two halves, DEV 0 and DEV 1: what is written to one is read on the other.
    shairport writes DEV 0, so the CAPTURE source is DEV 1 -- and only that half must be
    labelled, or the label lands on the side the engine does not read.

    In `hw:3,1` from query_devices the second number is the DEV (the half); in
    `plughw:Loopback,1,0` the FIRST number after Loopback is the DEV.

    **The CARD is compared too, and it was not until 2026-09-06.** The old regex was
    `Loopback,\s*(\d+)`, which cannot match `Loopback2,1,1` at all and ignored the card
    entirely -- so with a second snd-aloop card in the machine it tagged BOTH cards' capture
    halves from whichever source matched on DEV alone. Seen live on the appliance:

        "Loopback: PCM (hw:2,1)"  -> AirPlay, plughw:Loopback,1,6     (right)
        "Loopback: PCM (hw:10,1)" -> AirPlay, plughw:Loopback,1,6     (WRONG -- that is Loopback2,
                                                                       which carries UPnP and the
                                                                       optical input)

    and `source_device` is what the Routing tab hands the engine, so choosing that entry pointed
    it at a cable on a different card, with the input width clamped to the wrong source's two
    channels.
    """
    if "loopback" not in device_name.lower():
        return False
    dn = re.search(r"hw:(\d+),\s*(\d+)", device_name)            # CARD index, DEV
    sd = re.search(r"(Loopback\d*),\s*(\d+)", source_device)      # CARD id, DEV
    if not (dn and sd):
        return False
    if dn.group(2) != sd.group(2):                                # different half
        return False
    want = _card_index(sd.group(1))
    if want is None:
        # Cannot resolve the card (no ALSA, a stubbed test). Fall back to the old DEV-only
        # comparison rather than losing the label entirely -- but only when there is a single
        # loopback card in play, which is what the fallback silently assumed before.
        return True
    return int(dn.group(1)) == want
