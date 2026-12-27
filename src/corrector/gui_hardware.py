"""What the hardware IS, as the desktop reads it: cards, their channels, and what each can take.

The third module out of `gui_imgui.py`. Measured closed before it was moved -- these thirteen call
only each other -- and they are all questions rather than actions: how many channels does this card
have, what is this output called, how much can this driver take.

**`devices.py` owns the device facts; this is the desktop's reading of them.** Nothing here decides
anything about the appliance, and nothing here writes. A card is asked what it has, and the answer
is used to describe, never to reconcile: the routing autodetect once grew the channel count every
frame, so a card wider than the chosen speaker layout silently rewrote the layout.

**A capability RANGE is never a value.** A card that reports 2-8 channels has not said 8, and
reading an endpoint as the answer is a fault this project has already shipped -- see AGENTS.md
section 3, and `tests/test_source_profiles.py::test_a_range_endpoint_is_never_the_answer`.
"""
from __future__ import annotations

from .gui_core import U, engine_out_channels, engine_routing
from .gui_util import _layout
from .gui_widgets import _short_dev

def _card_full(name: str) -> str:
    """An ALSA card name with the bus suffix removed, at its own length.

    'Feixiang USB HIFI Audio at usb-xhci-hcd.1-2, high speed' identifies itself before ' at '; the
    rest is where it happens to be plugged in. Untrimmed, because this is what prefills the name
    you give the card -- a trimmed prefill is not shortened DISPLAY, it is a shortened NAME.
    """
    return str(name).split(" at ")[0].strip()


def _card_short(name: str) -> str:
    """A legible short form of an ALSA card name.

    Card names arrive as 'Feixiang USB HIFI Audio at usb-xhci-hcd.1-2, high speed' -- the part
    that identifies it is before ' at '. Strip the bus suffix, then trim to the strip width.
    """
    return _short_dev(_card_full(name))


def device_card_name(name: str, cfg=None) -> str:
    """The name YOU gave the sound card a PortAudio device belongs to, or "".

    The two device lists come from different enumerations and so called the same box two
    different things: the output panel reads ALSA CARDS ("Feixiang USB HIFI Audio", which the user
    renames to "Mains"), while the capture picker reads PORTAUDIO ("USB HIFI Audio: Audio
    (hw:3,0)"). Same USB DAC, two names, and nothing on screen saying so.

    PortAudio's ALSA names end in the card index it opened -- `(hw:3,0)` -- and `list_cards`
    reports that index, so the two lists can be joined on it. Anything that does not match (macOS,
    Windows, a named PCM like `antinode_out`) returns "" and the caller keeps its own name.
    """
    from .devices import address
    a = address(name)
    if a is None or not a.card.isdigit():
        return ""
    idx = int(a.card)
    card = next((c for c in (U.cards or {}).get("cards", [])
                 if int(c.get("index", -1)) == idx), None)
    if card is None:
        return ""
    full = _card_full(card.get("name") or card.get("id", ""))
    cid = f"hw:{card.get('id', '')}"
    return cfg.device_label(cid, full) if cfg is not None else full


def output_cards(cfg=None) -> list:
    """Output-capable devices of the instance being configured: [{id, name, out, in}].

    `id` is the string that instance's ENGINE will open, decided here so the rest of the app never
    has to translate: an ALSA card becomes "hw:Audio" (the card ID, stable across reboots where the
    device index is not), a CoreAudio/WASAPI device keeps its PortAudio name.

    Two sources, because that is what the platforms offer. A Linux target reports real ALSA CARDS,
    which is the better list -- it is by-name, so it survives a device index moving. Anywhere else
    PortAudio's device list is all there is.
    """
    cards = [c for c in (U.cards or {}).get("cards", []) if int(c.get("out", 0) or 0) > 0]
    if cards:
        return [{"id": f"hw:{c.get('id', '')}", "name": c.get("name") or c.get("id", ""),
                 "out": int(c.get("out", 0)), "in": int(c.get("in", 0))} for c in cards]
    if U.cards is None:
        # NOT scanned yet (or the scan failed) -- which is different from "this target has no
        # cards", and the two must not be conflated. The PortAudio fallback below identifies the
        # same physical card differently: "USB HIFI Audio: Audio (hw:3,0)" where the card path says
        # "hw:Audio". Substituting it means the DAC the routing already uses stops appearing as
        # itself -- reported as "the Pi Routing randomly fails to show some devices. Now the Mains
        # DAC is not listed", and random because it depends on whether the scan won _bg's single
        # slot. An empty list here reads as "still scanning", which is the truth.
        return []
    # PortAudio path (macOS and Windows, which have no ALSA cards to enumerate).
    return [{"id": d.get("name", ""), "name": d.get("name", ""),
             "out": int(d.get("out", 0)), "in": int(d.get("in", 0))}
            for d in (U.hw_devices or [])
            if int(d.get("out", 0) or 0) > 0]


def hw_channels(cfg=None) -> list:
    """Every output card's INDIVIDUAL channels, flattened: [{device, channel, label, card_label}].

    The patchbay picks per logical channel from this flat list -- "Mains DAC - L", "Sub amp - R" --
    rather than assigning whole devices, because matching device shapes to layouts is exactly the
    thing that goes wrong on real setups (a 2.1 across two stereo DACs, an 8-channel HAT that is
    really four pairs). A stereo card labels its channels L/R; anything wider numbers them by pair
    (1L, 1R, 2L, ...) the way multichannel interfaces are actually marked.
    """
    out = []
    for c in output_cards(cfg):
        n = int(c.get("out", 0) or 0)
        cid, hw_name = c.get("id", ""), c.get("name") or ""
        # Only devices ticked "use for output" are offered. Without this the picker also listed the
        # virtual cable the program arrives on (an inviting way to build a feedback loop) and every
        # idle HDMI endpoint, burying the DACs that are actually wired to speakers.
        if cfg is not None and not cfg.use_output(cid, hw_name):
            continue
        # device_label resolves a custom name from either the stored id form or the bare card id,
        # so a name set before/after an id-form change still shows.
        card_label = (cfg.device_label(cid, _card_short(hw_name or cid)) if cfg is not None
                      else _card_short(hw_name or cid))
        for ch in range(n):
            if n == 2:
                side = "L" if ch == 0 else "R"
            elif n == 1:
                side = "mono"
            else:
                side = f"{ch // 2 + 1}{'L' if ch % 2 == 0 else 'R'}"
            out.append({"device": cid, "channel": ch, "card_label": card_label,
                        "label": f"{card_label} - {side}"})
    return out


def _channel_device(cfg, ch: int) -> str:
    """Which PHYSICAL device+channel a logical output plays, e.g. 'Sub amp - L'.

    Reads the patchbay: each strip names its device and channel, so this is a lookup rather than
    a walk through any device grouping. Falls back to the strip's own index on the
    single-device config, and to 'out N' before the card scan has arrived.
    """
    st = next((s for s in cfg.strips if int(s.out) == int(ch)), None)
    if st is None:
        return f"out {ch + 1}"
    dev, hwch = cfg.resolved_output(st)
    if not dev:
        return f"out {ch + 1}  (no output)"
    for e in hw_channels(cfg):
        if e["device"] == dev and e["channel"] == hwch:
            return e["label"]
    return f"{_card_short(dev)} ch {hwch + 1}"


def _hw_input_name() -> str:
    """The capture device label for the instance being CONFIGURED (U.hw_devices), not the
    local engine list. Routing configures a specific machine, so an IN strip must name THAT
    machine's device -- using the shared local list showed the laptop's capture device while
    the Pi was selected. Prefers the receiver label ("AirPlay") over the raw loopback name,
    which is also what the user chose in the picker. Empty until the scan arrives -- better
    blank for a moment than the wrong machine's device."""
    devs = [d for d in (U.hw_devices or []) if d.get("in", 0) > 0]
    if not devs:
        return ""
    want = U.hw.capture_device if U.hw is not None else ""
    d = next((x for x in devs if (x.get("source_device") or x.get("name", "")) == want), devs[0])
    return (d.get("source_label") or device_card_name(d.get("name", ""), U.hw)
            or d.get("name", ""))


def _engine_out_channels() -> int:
    """How many outputs the machine that drives the speakers has. See gui_core.engine_routing."""
    return engine_out_channels(U.n_channels)


def _channels_the_engine_actually_has(measured: list) -> tuple:
    """Narrow a measurement's channels to the outputs the PLAYBACK host really has. (chans, note).

    The design took its channel set from the measurement and nothing else, so it kept producing a
    2.1 correction after the system had been changed to 2.0 -- a filter for a subwoofer that is not
    there, bass management handing over to it, and mode nulling counting it as a source. Reported
    as "I changed playback to 2.0 but Correct failed to notice".

    The measurement says what was MEASURED; the routing says what will PLAY. Where they disagree,
    the routing wins, because it is the thing the correction has to fit -- and the disagreement is
    said out loud rather than silently absorbed, since a channel quietly dropped from a design is
    indistinguishable from one that was never measured.
    """
    cfg = engine_routing()
    try:
        live = sorted({int(st.out) for st in cfg.strips})
    except Exception:
        return measured, ""                 # no routing to consult: the measurement stands
    if not live:
        return measured, ""
    keep = [c for c in measured if c in live]
    if not keep:
        return [], (f"the measurement covers channel(s) {measured} but this system plays "
                    f"{live} -- nothing in common, so there is nothing to design. Re-measure.")
    extra = [c for c in measured if c not in live]
    missing = [c for c in live if c not in measured]
    notes = []
    if extra:
        notes.append(f"ignoring measured channel(s) {extra}: this system now plays {live}")
    if missing:
        notes.append(f"channel(s) {missing} will play UNCORRECTED: they are in the routing but "
                     f"not in this measurement")
    return keep, ("; ".join(notes))


def _driver_ceiling(freqs):
    """Per-frequency boost ceiling from the user's driver data, or None.

    None means "no driver data" and the design falls back to the ERB cap, which is the
    correct default: with no knowledge of the loudspeaker, declining boost on
    sub-critical-band dips is the only protection available. Given Sd, Xmax and the
    baffle width, the physics is strictly better than that proxy.

    Shared: both _design_worker (here) and the Correct panel call it. The GUI split moved it
    into gui_feat_correct, which broke every design whose settings reach the driver-ceiling
    path -- _design_worker calls it by bare name and it was no longer in this namespace, so
    the design raised "name '_driver_ceiling' is not defined" and produced nothing. It lives
    in the shared layer for that reason; gui_feat_correct imports it back.
    """
    from .excursion import boost_ceiling_db, from_user_fields
    drv = from_user_fields(U.driver)
    if drv is None:
        return None
    try:
        baffle_cm = float(U.driver.get("baffle_cm") or 0.0)
        n = max(1, int(float(U.driver.get("n_drivers") or 1)))
        ref = float(U.driver.get("ref_spl") or 90.0)
    except (TypeError, ValueError):
        return None
    return boost_ceiling_db(freqs, drv,
                            baffle_m=(baffle_cm / 100.0) if baffle_cm > 0 else None,
                            ref_spl_db=ref, n_drivers=n,
                            max_boost_db=max(U.max_boost, 12.0))


def lf_source_ceiling(lfmode_xo: float, bass_enabled: bool, bass_hz: float) -> str:
    """A warning when the LF stage is asked to work above where the subwoofer can help. "" if not.

    NOT an override. An earlier version of this forced the mode-null crossover to equal the bass
    management crossover, on the grounds that mains high-passed at 120 Hz beside a sub low-passed
    at 80 would leave a hole. That reasoning was wrong: `_emit_lf_mode` high-passes the mains at
    the mode-null crossover AND gives them an LF branch low-passed at the same frequency, so the
    mains reproduce everything below it whatever the sub is doing. What it did do was silently
    discard a setting the user had chosen -- 100 Hz in the picker, 80 Hz in the design.

    There is a real effect, though, and it is worth saying rather than acting on: above the sub's
    low-pass the subwoofer stops contributing, so a band that looked like it had three sources has
    two. On this system the sub is the strongest coupler to the room's worst mode, so losing it is
    the difference between a null being cheap and being impossible.
    """
    if not (bass_enabled and bass_hz) or float(lfmode_xo) <= float(bass_hz) * 1.05:
        return ""
    return (f"note: above {float(bass_hz):.0f} Hz the subwoofer is low-passed out, so modes "
            f"between {float(bass_hz):.0f} and {float(lfmode_xo):.0f} Hz have only the mains as "
            f"sources -- two sources rarely null anything in a symmetric room")


def _lf_source_channels(chans) -> tuple:
    """Every measured output that radiates below the LF crossover, in channel order.

    These are the sources mode-nulling has to work with, and how many there are decides whether it
    can work at all: two sources give one degree of freedom, three give two. A high-passed satellite
    is NOT a source however loud it is -- it has nothing to contribute down there -- so the routing's
    own crossover settings decide, falling back to the layout's roles when no routing is loaded.
    """
    cand = [int(c) for c in chans]
    # The routing of the machine that DRIVES THE SPEAKERS, not the one the Routing tab happens to
    # be showing. Reading `U.hw` here meant that with this Mac's stereo routing on screen the
    # helper answered (0, 1) for a 2.1 appliance -- two sources, which is precisely the case that
    # nulls nothing -- so the whole stage returned None and the profile saved without lf_modes,
    # for reasons entirely unrelated to the room. `engine_routing` already falls back to `U.hw`
    # when the tab IS the engine's own machine, so nothing is lost in the single-machine case.
    cfg = engine_routing(cached_ok=True)
    if cfg is not None and getattr(cfg, "strips", None):
        from . import passbands
        by_out = {int(s.out): s for s in cfg.strips}
        out = []
        for c in cand:
            st = by_out.get(c)
            if st is None:
                continue
            if getattr(st, "role", "main") == "tactile":
                continue           # never acoustic; see hardware.problems()
            lo, _hi = passbands.strip_passband(st, U.fs)
            if lo <= float(U.lfmode_xo):
                out.append(c)
        if out:
            return tuple(out)
    lay = _layout()
    if lay is not None:
        # Without a routing there are no crossover settings to read, so the roles decide: mains and
        # subs radiate bass, anything else does not.
        return tuple(c for c in cand if lay.role(c) in ("main", "sub"))
    return tuple(cand)


def _cap_sos_for(cap_by_ch: dict, ch: int):
    """The channel's modal sections as scipy SOS, or None. `cap_by_ch` holds the rich form."""
    from .modal import cap_sos
    secs = cap_by_ch.get(ch)
    return cap_sos(secs) if secs else None

