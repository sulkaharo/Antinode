"""What is wired to what: inputs, outputs, and a processing strip per output.

This is the miniDSP-shaped half of the app — the part you configure rather than measure. It
exists for three cases the measured path cannot serve:

* **No microphone yet.** Someone should be able to set a crossover, some PEQ and a delay and
  hear their system working before they own a measurement mic.
* **Active crossovers.** A multi-way speaker needs the signal split before it reaches the
  amplifiers, and no amount of room correction substitutes for that.
* **Outputs that are not loudspeakers.** A tactile transducer under the sofa takes a
  low-passed feed and has no business being room-corrected — there is no room in its
  transmission path, so a room-mode notch would be correcting a resonance that is not there.

A separate object from a *profile*, and deliberately so: this describes your system and
changes when you rewire it; a profile describes your room and changes when you measure it.
Conflating them is why a profile currently has to carry channel delays.

Correction and manual EQ are per channel, not global
----------------------------------------------------
`Strip.source` is `corrected` or `manual`, chosen per output. Both run at once in a perfectly
ordinary setup: corrected mains plus a manual low-passed channel driving a bass shaker. A
global switch could not express that. When a strip is corrected its manual PEQ and crossover
are ignored rather than layered underneath — that is the rule the user asked for, and it
keeps "what is this channel doing" answerable by looking at one field.

Where the correction sits
-------------------------
At the **speaker**, never at the driver. The correction is derived from a microphone
measurement of the summed acoustic output at the seat; a woofer and a tweeter were never
measured separately, so correcting them separately corrects against evidence that does not
exist. In the pipeline the routing mixer runs *before* the per-channel correction filters,
which means a manual strip fed from the mixer taps the program signal pre-correction. For a
tactile channel that is not merely convenient, it is the acoustically correct tap.

⚠️ `measure=False` matters more than it looks. Run a bass shaker during a sweep and the
microphone picks up structure-borne energy through the floor and the sofa; the correction
would then design a filter to flatten a resonance that never travelled through the air, and
bake it into the mains. Wrong in a way that sounds bad and is very hard to trace back.
"""
from __future__ import annotations

import json
import os
import dataclasses
from dataclasses import asdict, dataclass, field

#: What an output is FOR. Only `main` and `sub` are acoustic — they are the roles that take
#: part in measurement and correction. `tactile` is a transducer coupled to furniture rather
#: than to air; `aux` is anything else (a headphone feed, a recording send).
ROLES = ("main", "sub", "tactile", "aux")
ACOUSTIC_ROLES = ("main", "sub")

#: Crossover alignments CamillaDSP implements as a BiquadCombo, with the orders each one
#: accepts -- verified against the engine's own --check, not assumed. Butterworth takes odd
#: orders too; Linkwitz-Riley is even-only, because an LR section is two cascaded Butterworth
#: halves. Bessel is deliberately absent: CamillaDSP has no Bessel BiquadCombo, so offering
#: it would be offering something that cannot be built.
XO_TYPES = ("LinkwitzRiley", "Butterworth")
XO_ORDERS = {"LinkwitzRiley": (2, 4, 6, 8), "Butterworth": (1, 2, 3, 4, 6, 8)}

#: Biquad shapes worth exposing for manual EQ. Deliberately a short list: these cover what
#: people actually reach for, and every extra one is another thing to validate and explain.
PEQ_TYPES = ("Peaking", "Lowshelf", "Highshelf", "Notch", "Highpass", "Lowpass")


@dataclass
class PEQ:
    """One parametric band."""
    type: str = "Peaking"
    freq: float = 1000.0
    q: float = 1.0
    gain: float = 0.0
    enabled: bool = True

    def problems(self, fs: int) -> list[str]:
        out = []
        if self.type not in PEQ_TYPES:
            out.append(f"unknown filter type '{self.type}'")
        if not (1.0 <= self.freq < fs / 2):
            out.append(f"{self.freq} Hz is outside 1 Hz - Nyquist ({fs // 2} Hz)")
        if self.q <= 0:
            out.append(f"Q must be positive, not {self.q}")
        if abs(self.gain) > 24.0:
            out.append(f"{self.gain:+.0f} dB is beyond +/-24 dB")
        return out


@dataclass
class Crossover:
    """A high- or low-pass corner on one output.

    `order` is the filter order; the acoustic slope is 6 dB/octave per order, so an order of
    4 is 24 dB/octave. Which orders are legal depends on the type -- see XO_ORDERS.
    """
    freq: float = 80.0
    order: int = 4
    type: str = "LinkwitzRiley"

    def slope_db_oct(self) -> int:
        return 6 * int(self.order)

    def mag_db(self, freqs, kind: str):
        """Analytic magnitude in dB over `freqs`, for kind "highpass" or "lowpass".

        Closed form rather than the biquad cascade: a Butterworth of order N has
        |H_lp|^2 = 1/(1+r^{2N}) with r = f/fc, and a Linkwitz-Riley of order N is a
        Butterworth of order N/2 squared -- which is exactly why LR sits 6 dB down at the
        corner where Butterworth is 3 dB down. This is the curve, not an approximation of it.
        """
        import numpy as np
        r = np.maximum(np.asarray(freqs, dtype=float), 1e-9) / max(1e-9, float(self.freq))
        if self.type == "LinkwitzRiley":
            m = self.order / 2.0                 # each Butterworth half
            lp = 1.0 / (1.0 + r ** (2 * m))      # squared Butterworth-M amplitude
            hp = r ** (2 * m) / (1.0 + r ** (2 * m))
        else:                                    # Butterworth
            n = float(self.order)
            lp = 1.0 / np.sqrt(1.0 + r ** (2 * n))
            hp = r ** n / np.sqrt(1.0 + r ** (2 * n))
        mag = hp if kind == "highpass" else lp
        return 20.0 * np.log10(np.maximum(mag, 1e-6))

    def problems(self, fs: int) -> list[str]:
        out = []
        if self.type not in XO_TYPES:
            out.append(f"unknown crossover type '{self.type}'")
            return out
        if not (1.0 <= self.freq < fs / 2):
            out.append(f"{self.freq} Hz is outside 1 Hz - Nyquist ({fs // 2} Hz)")
        allowed = XO_ORDERS[self.type]
        if self.order not in allowed:
            pretty = {"LinkwitzRiley": "Linkwitz-Riley", "Butterworth": "Butterworth"}
            out.append(f"{pretty[self.type]} order must be one of "
                       f"{', '.join(map(str, allowed))} (this is {self.order})")
        return out


@dataclass
class Send:
    """One input feeding one output, with trim and polarity. A row of the routing matrix."""
    input: int = 0
    gain_db: float = 0.0
    invert: bool = False


@dataclass
class Strip:
    """Everything that happens to one output channel."""
    out: int = 0
    name: str = ""
    role: str = "main"
    #: "corrected" — the measured room correction drives this output.
    #: "manual"    — the PEQ and crossover below drive it, and correction is not applied.
    source: str = "corrected"
    sends: list = field(default_factory=list)      # [Send]; empty = no signal reaches it
    peq: list = field(default_factory=list)        # [PEQ], manual strips only
    highpass: Crossover | None = None
    lowpass: Crossover | None = None
    gain_db: float = 0.0
    delay_ms: float = 0.0
    invert: bool = False
    mute: bool = False
    #: Does this output take part in measurement and correction? False for anything that is
    #: not radiating into the room — see the module docstring on tactile transducers.
    measure: bool = True
    #: The HARDWARE channel this logical channel plays out of, chosen in the Routing UI from a flat
    #: list of every card's individual channels. `device` is the card id ("Audio", "Audio_1"); an
    #: empty device means "the config's single playback_device" (back-compat for pre-patchbay
    #: configs). `device_channel` is the channel index on that card; -1 means "derive from `out`",
    #: the legacy 1:1 mapping. A device with strips pointing at it becomes its own CamillaDSP
    #: engine, so a stereo pair and a sub on separate cards run as separate, drift-safe engines.
    device: str = ""
    device_channel: int = -1
    #: The LOGICAL channel this strip was before a per-card remap rewrote `out` to a position on
    #: that card. -1 means "not remapped", so `out` is still the logical number.
    #:
    #: It exists because everything the DESIGN produces is keyed by the logical channel -- the
    #: correction FIRs, the mode-null drives, and `inter_channel_align`'s level trims and delays --
    #: while `out` is rewritten to a hardware position by the time a compiler sees it. Without
    #: something carrying the original across that remap, a logical-keyed dict gets indexed with a
    #: hardware number, which is how the rears' trims landed on the SUBWOOFER.
    #:
    #: It was smuggled on with `object.__setattr__` in two places before it was a field, because
    #: the dataclass had no slot for it. A convention held in place by two copies of a workaround
    #: is not a design, and this is the smallest thing that makes it one.
    #:
    #: NOT persisted: it is a compile-time artefact, and a derived value stored beside the routing
    #: would be a second answer to "which channel is this" that is free to drift from the first.
    lf_source_channel: int = -1

    @property
    def logical(self) -> int:
        """The channel the DESIGN keys on, whether or not this strip has been remapped."""
        return int(self.lf_source_channel) if int(self.lf_source_channel) >= 0 else int(self.out)

    @property
    def acoustic(self) -> bool:
        return self.role in ACOUSTIC_ROLES

    def label(self) -> str:
        return self.name or f"out {self.out + 1}"

    def problems(self, fs: int, inputs: int) -> list[str]:
        out = []
        if self.role not in ROLES:
            out.append(f"unknown role '{self.role}'")
        if self.source not in ("corrected", "manual"):
            out.append(f"source must be 'corrected' or 'manual', not '{self.source}'")
        if self.source == "corrected" and not self.acoustic:
            out.append(f"a {self.role} output cannot follow the room correction - it was "
                       f"never measured, and nothing about the room applies to it")
        for s in self.sends:
            if not (0 <= s.input < inputs):
                out.append(f"takes input {s.input + 1}, but only {inputs} exist")
        for band in self.peq:
            out += [f"PEQ {band.freq:.0f} Hz: {p}" for p in band.problems(fs)]
        for label, xo in (("high-pass", self.highpass), ("low-pass", self.lowpass)):
            if xo:
                out += [f"{label}: {p}" for p in xo.problems(fs)]
        if self.highpass and self.lowpass and self.highpass.freq >= self.lowpass.freq:
            out.append(f"band-pass is inverted: high-pass at {self.highpass.freq:.0f} Hz is "
                       f"at or above the low-pass at {self.lowpass.freq:.0f} Hz, so nothing "
                       f"gets through")
        if self.delay_ms < 0:
            out.append("delay cannot be negative")
        return out

    def warnings(self) -> list[str]:
        """Non-blocking notices: things worth flagging that are still a VALID config.

        An unrouted output is SILENCE, which CamillaDSP accepts and is a perfectly legal state
        (a sub you have not wired yet, a spare channel). Treating it as a hard problem trapped
        the user: the routing auto-applies only a problem-free config, so a single unrouted sub
        blocked EVERY other edit -- including muting it -- from ever reaching the engine. It is
        a warning now, so edits apply and the channel is simply silent until routed."""
        if not self.sends and not self.mute:
            return ["nothing is routed to it, so it is silent"]
        return []


def lfe_trim_db() -> float:
    """How much gain a DISCRETE LFE input needs on its way to the sub. +10 dB.

    AC-3 stores the LFE channel 10 dB below its intended reproduction level and expects the replay
    chain to add that back; the same convention holds for DTS. A chain that does not add it plays
    the low end of every film 10 dB quiet, which is audible as "the sub is not doing anything" on
    exactly the material that is supposed to show it off.

    **This was 0 dB, and the reason it was 0 is worth keeping.** `bass_manage_sub` recorded that
    most decoders have already applied the gain by the time the signal reaches a LINE INPUT, so
    doubling it is a real risk -- and it is, bass 10 dB hot being no better than bass 10 dB shy.
    That reasoning was right for the appliance it was written for and does not reach this one:
    this appliance decodes AC-3 **itself**, in `spdif-ac3` through ffmpeg, so there is no external
    decoder in the path to have applied anything.

    Measured rather than assumed, because avoiding a guess is why the default was 0 in the first
    place. Six channels at an identical amplitude, encoded to AC-3 at 640 kbps and decoded back
    through ffmpeg 9.0.1, came back with LFE at **+0.00 dB relative to FL** -- no gain applied
    anywhere in the round trip -- and `ffmpeg -h decoder=ac3` offers no option that would change
    that. Then on the appliance, with a 5.1 clip chosen to exercise the LFE, the optical cable
    carried LFE at -52.3 dBFS rms against rears at -41.7: **10.6 dB down**, which is the same
    number arriving by a different road.

    Applied in the ROUTING and deliberately not in `spdif-ac3`, which would be the tidier owner on
    paper. That decoder writes int16 and hard-clamps; LFE stored at -10 dBFS is precisely what the
    convention implies for a full-scale mix, so +10 dB there would clip the loudest bass in the
    programme into a limit. CamillaDSP applies it in float, ahead of the master volume and the
    limiter, where this appliance keeps its headroom.

    An owner whose source IS an external decoder overrides it: `bass_manage_sub(lfe_gain_db=0.0)`.
    """
    return 10.0


def bass_sum_gain_db(n_mains: int) -> float:
    """Per-main gain for summing `n_mains` full-range channels into one sub. THE rule, one copy.

    **-20*log10(n), which is VOLTAGE-preserving**, because below a crossover the channels are
    largely the same signal. The power-preserving -10*log10(n) is correct only for INCOHERENT
    sources: five correlated bass signals summed at -7 dB each do not stay at -7, they land at
    +7. Measured on this appliance's 5.1 that put roughly 14 dB of extra level into the sub,
    which the design then had to buy back as headroom, and it was reported as bass dynamics
    sounding muted.

    Under-summing is a level error the sub's own trim can correct; over-summing clips. So when in
    doubt this errs quiet, and that is the reason the conservative direction is the default.

    **It lives here because there were two of it.** `HardwareConfig.bass_manage_sub` followed this
    rule and `layouts.to_hardware` emitted a flat -6.0 dB whatever the count -- right for the
    stereo case it was written against, and +3.5 dB on a 3.1, +6.0 dB on a 4.1. Same shape as this
    project's recurring class: a constant correct for one configuration and silently wrong for
    every wider one. A routing built from the registry and the same routing built by bass-managing
    a config now agree by construction, and `tests/test_layouts.py` fails if they stop.

    Rounded to 0.1 dB because that is the resolution the routing is stored and displayed at, and an
    unrounded value made two equal routings compare unequal.
    """
    import math

    return round(-20.0 * math.log10(n_mains), 1) if n_mains > 0 else 0.0


def _stable(device) -> str:
    """`devices.stable_device`, imported lazily and never allowed to fail a load.

    `hardware` is imported by everything and `devices` reads /proc, so the import stays inside the
    call; and a routing that will not load is a silent appliance, so any failure here returns the
    string untouched rather than raising. Being unable to improve a device name is not a reason to
    lose the routing that contains it.
    """
    try:
        from .devices import stable_device
        return stable_device(device)
    except Exception:
        return str(device or "")


@dataclass
class HardwareConfig:
    """The whole routing and processing setup for one machine."""
    inputs: int = 2
    outputs: int = 2
    fs: int = 48000
    strips: list = field(default_factory=list)     # [Strip]
    name: str = ""
    #: The capture and playback devices this routing uses, on the machine that PLAYS. Stored
    #: WITH the routing (not as a UI index) so a selection persists on the instance it was made
    #: for -- a desktop index into the desktop's device list reverted the moment the Pi's list,
    #: in a different order, was consulted. `capture_device` holds the ALSA/PortAudio string the
    #: engine opens (e.g. "plughw:Loopback,1,0" for AirPlay); `playback_device` the output name.
    capture_device: str = ""
    #: Which physical input of a multi-input card feeds the ADC ("IEC958 In", "Line", "Mic", ...).
    #: One ADC behind a selector, so this is not derivable from the device string -- and it arrived
    #: on "Mic" with an unconnected analogue input at +11 dB, which read as programme material
    #: with nothing playing. "" leaves whatever the card is set to alone.
    capture_source: str = ""
    playback_device: str = ""
    #: User-facing names for the output cards, keyed by ALSA card id ({"Audio": "Living-room DAC"}).
    #: Prefilled from the hardware name and editable in the Routing UI; used everywhere a device is
    #: shown (the per-channel pickers, the wiring line) so a rack of identical USB DACs is
    #: distinguishable. Purely cosmetic -- the engine always opens the card by its id.
    device_names: dict = field(default_factory=dict)
    #: Which cards may be used for output, keyed by card id ({"Audio": True, "vc4hdmi0": False}).
    #: Only these appear in the per-channel pickers, so the loopback the program arrives on and an
    #: unused HDMI endpoint stay out of the way. An absent entry means "not chosen yet" and falls
    #: back to `default_use_output`, which is on for real sound cards and off for virtual ones.
    device_use: dict = field(default_factory=dict)
    #: Does playback compile from this routing, or from the measured path's own recipe?
    #:
    #: Explicit rather than inferred. The alternative -- "use the routing if it looks
    #: non-default" -- has no honest definition, and guessing wrong means either silently
    #: ignoring what someone configured or silently overriding a correction that works. Off
    #: by default, so an existing setup behaves exactly as it did.
    #:
    #: When on, the strips own crossovers and levels entirely: the measured path's bass
    #: management and LF mode control are NOT also applied, because both express crossovers
    #: and applying both would filter twice.
    enabled: bool = False

    #: What the PROGRAM's channels ARE, as a `layouts.INPUT_FORMATS` key ("5.1"), or "" to infer
    #: from the channel count. Inputs used to have no identity at all -- outputs took roles from
    #: the speaker layout and inputs were bare numbers -- so with a 5.1 feed there was no way to
    #: tell which channel was the centre, and therefore no way to route it anywhere on purpose.
    #: Stored rather than always inferred, because the guess is only a default: eight channels off
    #: a HAT could be 7.1 or eight unrelated feeds, and only the user knows.
    input_format: str = ""
    #: THE ASSIGNMENT: {hardware input index as str: role}. "Port 2 L carries the centre."
    #:
    #: This is the authoritative fact and the user owns it, because it describes how the room is
    #: WIRED and nothing in software can know that. The first version of this got the direction
    #: backwards -- it derived a role from the channel's position in SMPTE order, which silently
    #: turned a description into a requirement: the app decided the centre was input 3 and the
    #: user was expected to move the cable. `input_format` is a PRESET that fills this in, not a
    #: constraint on it.
    input_roles: dict = field(default_factory=dict)
    #: Per-channel overrides, {channel index as str: name}. Beats the format's own label. Keys are
    #: strings because this round-trips through JSON, where an int key would come back as one.
    input_names: dict = field(default_factory=dict)
    #: Real-time 5.1 -> 7.1 subband active surround steering (antinode-steer pipe in analog_direct).
    surround_steer: bool = False

    # -- construction --------------------------------------------------------

    @classmethod
    def stereo(cls, fs: int = 48000) -> "HardwareConfig":
        """The default: two corrected outputs fed one-to-one from two inputs."""
        return cls(inputs=2, outputs=2, fs=fs, strips=[
            Strip(out=0, name="Left", role="main", sends=[Send(input=0)]),
            Strip(out=1, name="Right", role="main", sends=[Send(input=1)])])

    @classmethod
    def stereo_with_sub(cls, fs: int = 48000, crossover: float = 80.0) -> "HardwareConfig":
        """Mains high-passed, a mono sub taking both inputs below the crossover.

        The arrangement `build_config`'s `bass` argument hardcodes, written in the general
        model instead — which is the point of the model.
        """
        cfg = cls.stereo(fs)
        cfg.outputs = 3
        for st in cfg.strips:
            st.highpass = Crossover(freq=crossover)
        cfg.strips.append(Strip(
            out=2, name="Sub", role="sub",
            sends=[Send(input=0, gain_db=-6.0), Send(input=1, gain_db=-6.0)],
            lowpass=Crossover(freq=crossover)))
        return cfg

    def strip(self, out: int) -> Strip | None:
        return next((s for s in self.strips if s.out == out), None)

    # -- input identity ------------------------------------------------------
    #
    # An input channel has TWO facts and they are not the same one. Where it is PLUGGED IN is a
    # property of the card ("Port 2 L"); what the signal IS is a property of the programme ("C").
    # Centre arriving on port 2 L is perfectly ordinary wiring, so conflating them would make the
    # common case unrepresentable.

    def input_role(self, ch: int) -> str:
        """What input `ch` carries -- "C", "LFE", "FL"..., "-" for nothing, "in N" if unassigned.

        The stored ASSIGNMENT wins. Only when nothing has been assigned at all does the declared
        format supply a starting guess, so an unconfigured 5.1 source still reads sensibly on
        first sight without that guess ever hardening into a requirement.
        """
        from . import layouts
        got = str(self.input_roles.get(str(ch)) or "").strip()
        if got:
            return got
        if self.input_roles:
            return "-"                 # some channels assigned, this one deliberately not
        key = self.input_format or layouts.infer_input_format(self.inputs)
        roles = layouts.input_roles(key, max(self.inputs, ch + 1))
        return roles[ch] if 0 <= ch < len(roles) else f"in {ch + 1}"

    def assign_input_preset(self, key: str) -> None:
        """Fill the assignment from a named format, in its channel order. A starting point.

        Explicitly an ACTION rather than a mode: it writes the same per-channel assignment the
        user edits by hand, so applying a preset and then moving the centre to the socket it is
        actually plugged into leaves no second source of truth behind.
        """
        from . import layouts
        roles = layouts.input_roles(key, self.inputs)
        self.input_format = key
        self.input_roles = {str(i): r for i, r in enumerate(roles)
                            if not r.startswith("in ")}

    def front_strips(self) -> list:
        """The two front strips, lowest output first. [] when there are not two."""
        fronts = [st for st in self.strips
                  if st.name in ("FL", "FR", "Left", "Right") or st.out in (0, 1)]
        return sorted(fronts, key=lambda x: x.out)[:2] if len(fronts) >= 2 else []

    def mix_input_into_fronts(self, ch: int, gain_db: float = -3.0) -> int:
        """Route input `ch` into both front strips. How many strips changed.

        IDEMPOTENT, and deliberately so rather than by a guard at the call site: pressing the
        button twice used to keep adding sends, and the reason it could is that this lived inline
        in a render function -- immediate mode, running every frame, with no way to test it. A
        strip may hold at most ONE send per input, which is a property worth enforcing here where
        every caller gets it.

        An existing send from `ch` is left exactly as it is, including a gain the user has since
        edited. Re-pressing must not quietly undo their trim.
        """
        from .hardware import Send                # noqa: F401  (self-import kept explicit)
        changed = 0
        for st in self.front_strips():
            if any(int(x.input) == int(ch) for x in st.sends):
                continue
            st.sends.append(Send(input=int(ch), gain_db=float(gain_db)))
            changed += 1
        return changed

    def dedupe_sends(self) -> int:
        """Collapse repeated sends from one input on a strip, keeping the first. How many went.

        Repairs configs already written by the additive bug -- a saved routing with three sends
        from the centre plays the centre three times, which is +9.5 dB of dialogue, not a cosmetic
        blemish. Called from normalise(), so loading a damaged file is enough to fix it.
        """
        dropped = 0
        for st in self.strips:
            seen, keep = set(), []
            for x in st.sends:
                if int(x.input) in seen:
                    dropped += 1
                    continue
                seen.add(int(x.input))
                keep.append(x)
            st.sends = keep
        return dropped

    #: Input roles that carry full-range programme -- everything a sub should take bass from.
    #: The LFE is deliberately absent: it is already band-limited and gets its own level.
    MAIN_INPUT_ROLES = ("FL", "FR", "C", "RL", "RR", "SL", "SR")

    def matrix_surrounds(self, back_gain_db: float = -6.0,
                         direct: tuple = ("RL", "RR"),
                         derived: tuple = ("SL", "SR")) -> str:
        """Derive the second surround pair by MATRIX instead of copying the first. What changed.

        A 5.1 source carries two surround channels and a 7.1 room has four surround speakers, so
        something has to fill the other pair. Copying is the obvious answer and the wrong one: two
        speakers radiating an identical signal from different positions comb-filter at the seat
        and collapse the surround field to a phantom between them, which is no more information
        than one pair carried. Measured on this appliance before the change, both pairs sat on the
        same send at -3 dB.

        The passive matrix instead gives the derived pair the DIFFERENCE:

            direct  L = Ls                 direct  R = Rs
            derived L = g*(Ls - Rs)        derived R = g*(Rs - Ls)

        which behaves correctly at both ends of the only thing that matters here, how correlated
        the two surround channels are:

        * a hard-panned effect is the same in both, so `Ls - Rs` is ZERO and the derived pair goes
          silent -- the effect stays exactly where a 5.1 system would have put it, at the level a
          5.1 system would have used. Copying instead smeared it across four speakers.
        * diffuse ambience is uncorrelated, so the difference is real signal and the extra pair
          spreads it. Which is the entire reason for owning four surround speakers.

        The two pairs therefore never carry the same waveform, so there is nothing to comb.

        `back_gain_db` is how much of the difference the derived pair gets. It is a taste control
        with a floor and a ceiling rather than a computed optimum: at 0 dB the diffuse field is
        louder than the source mixed it, and below about -12 dB the second pair stops earning its
        place. Left at -6 dB, uncorrelated surround content gains about 1.8 dB overall and
        correlated content gains nothing at all.

        This is a PASSIVE matrix, which is a deliberate limit. An active decoder (Pro Logic IIx,
        Neural:X) measures the correlation continuously and steers the gains, so it can hold total
        power constant as content moves between the two cases. That needs a running analyser in
        the audio path; this needs four sends, expresses the same intent for the two cases that
        bracket it, and cannot misbehave in between because it has no state to get wrong.

        Strips are found by NAME, using the vocabulary in `layouts.py`: RL/RR is the pair a 5.1
        already has and SL/SR is the pair 7.1 adds. Swap `direct` and `derived` to put the
        discrete feed on the side speakers instead, which is a statement about where they are in
        the room and not something this can know.
        """
        by_name = {str(getattr(st, "name", "")).strip().upper(): st for st in self.strips}
        d_l, d_r = (by_name.get(str(n).upper()) for n in direct)
        s_l, s_r = (by_name.get(str(n).upper()) for n in derived)
        if not all((d_l, d_r, s_l, s_r)):
            missing = [n for n, st in zip(tuple(direct) + tuple(derived),
                                          (d_l, d_r, s_l, s_r)) if st is None]
            return (f"no matrix: this routing has no {', '.join(missing)} output(s), so there is "
                    f"no second surround pair to derive")
        # The source channels are whatever the DIRECT pair is fed from today. Read rather than
        # assumed: which input carries the surrounds is `input_roles`' business and it differs
        # between a discrete 5.1 and an analogue capture (see docs/realtime-audio-traps.md).
        src_l = [sd.input for sd in d_l.sends]
        src_r = [sd.input for sd in d_r.sends]
        if len(src_l) != 1 or len(src_r) != 1:
            return ("no matrix: the direct surround outputs are fed from more than one input "
                    "each, so there is no single pair to take a difference of")
        li, ri = int(src_l[0]), int(src_r[0])
        if li == ri:
            return "no matrix: both surround outputs are fed from the same input"
        g = float(back_gain_db)
        d_l.sends = [Send(input=li)]
        d_r.sends = [Send(input=ri)]
        s_l.sends = [Send(input=li, gain_db=g), Send(input=ri, gain_db=g, invert=True)]
        s_r.sends = [Send(input=ri, gain_db=g), Send(input=li, gain_db=g, invert=True)]
        return (f"{direct[0]}/{direct[1]} take inputs {li}/{ri} directly; "
                f"{derived[0]}/{derived[1]} take the difference at {g:+.1f} dB")

    def bass_manage_sub(self, lfe_gain_db: float | None = None,
                        crossover: float | None = None) -> str:
        """Feed every sub from the LFE plus all full-range inputs. What it did, for the UI.

        The sub was taking only whatever single input was assigned to it -- the discrete LFE, in a
        5.1 feed -- so bass in the mains, rears and centre never reached it. That is most of the
        low end in music, which has no LFE channel at all.

        The mains sum at `bass_sum_gain_db(n)`, which owns that rule and records why it is
        -20*log10(n) rather than the power-preserving figure. `layouts.to_hardware` calls the same
        function, so a routing built from the registry and one built by bass-managing a config
        agree by construction.

        The LFE keeps its own trim, and the trim's value is `lfe_trim_db`'s to decide -- +10 dB,
        because the standard records the channel 10 dB down and expects the replay chain to add it.
        That default was 0 dB for as long as an external decoder was assumed to have applied it
        already; this appliance decodes AC-3 itself, so nothing had. Pass `lfe_gain_db=0.0`
        explicitly on a line input whose decoder already rendered it -- doubling is a real risk.

        Idempotent: the sends are REPLACED, not added to.
        """
        from .hardware import Send                # noqa: F401
        subs = [st for st in self.strips if st.role == "sub"]
        if not subs:
            return "no sub output to feed"
        lfe = self.input_channel_for("LFE")
        mains = [i for i in range(self.inputs) if self.input_role(i) in self.MAIN_INPUT_ROLES]
        if not mains and lfe is None:
            return "no inputs are assigned yet, so there is nothing to send to the sub"
        g = bass_sum_gain_db(len(mains))
        trim = lfe_trim_db() if lfe_gain_db is None else float(lfe_gain_db)
        sends = ([Send(input=int(lfe), gain_db=trim)] if lfe is not None else [])
        sends += [Send(input=int(i), gain_db=g) for i in mains]
        for st in subs:
            st.sends = [Send(input=x.input, gain_db=x.gain_db) for x in sends]
            if crossover is not None and st.lowpass is not None:
                st.lowpass = dataclasses.replace(st.lowpass, freq=float(crossover))
        # The mains must lose what the sub is now carrying, or the band is reproduced twice.
        if crossover is not None:
            for st in self.strips:
                if st.role != "sub" and st.highpass is not None:
                    st.highpass = dataclasses.replace(st.highpass, freq=float(crossover))
        names = ", ".join(self.input_role(i) for i in mains)
        return (f"sub takes {'LFE + ' if lfe is not None else ''}{names or 'nothing'}"
                + (f" at {g:+.1f} dB each" if mains else ""))

    def for_active_inputs(self, active) -> "HardwareConfig":
        """A copy routed for the inputs that are ACTUALLY carrying signal. Never mutates self.

        The programme's channel count changes while the system plays -- a 5.1 film ends and a 2.0
        stream starts -- and a routing built for 5.1 keeps every send it had. That is not merely
        redundant: most decoders DERIVE a centre from 2.0 material, so the fronts go on receiving
        `L + C(-3 dB)` where C already contains L+R, and the image collapses toward mono. Reported
        as "when playing a 2.0 signal the front speakers try to route in the center".

        Two things happen here, and the second is the one that is easy to forget:

        * sends from inputs that are silent are dropped, so a derived centre stops being folded
          into the fronts and a rear with nothing on it goes quiet rather than radiating a decode
          artefact;
        * the sub's mains sum is RE-GAINED for the number of mains that remain. Bass management
          sums by voltage (-20*log10(n) -- see bass_manage_sub), so a matrix built for five mains
          and then fed by two is 8 dB shy. Dropping sends without re-deriving the gain trades one
          wrong level for another.

        A strip left with no sends at all is correct and stays: it is a speaker this programme has
        nothing for. `active` is the set of input channel indices that are live.
        """
        import copy
        keep = {int(c) for c in (active or ())}
        out = copy.deepcopy(self)
        lfe = out.input_channel_for("LFE")
        for st in out.strips:
            st.sends = [x for x in st.sends if int(x.input) in keep]
        # Re-derive the bass sum from the mains that survived, so the level is right for the
        # programme actually playing rather than for the one the matrix was built against.
        #
        # Through `bass_sum_gain_db`, never by spelling the formula out here. This WAS an inline
        # `round(-20.0 * math.log10(len(mains)), 1)` -- numerically identical to the owner, which
        # is exactly what made it dangerous: a third copy of a rule that had already been
        # consolidated out of two places, agreeing with the original, invisible to every test that
        # compares values. The previous copy was a flat -6.0 dB in `layouts.to_hardware`, right for
        # the stereo case and +6 dB out on a 4.1, and it survived the same way.
        for st in out.strips:
            if st.role != "sub":
                continue
            mains = [x for x in st.sends if lfe is None or int(x.input) != int(lfe)]
            if not mains:
                continue
            g = bass_sum_gain_db(len(mains))
            for x in mains:
                x.gain_db = g
        return out

    def active_inputs(self, levels_db, floor_db: float = -70.0) -> set:
        """Which input channels are carrying signal, from per-channel capture levels.

        `floor_db` is deliberately generous. A silent channel on a digital feed reads as true
        digital silence, while a live one carrying quiet material can sit well down -- so the
        threshold only has to separate "nothing at all" from "something", and setting it near the
        programme's own level would make quiet passages look like a format change.
        """
        return {i for i, v in enumerate(levels_db or [])
                if v is not None and float(v) > float(floor_db)}

    def input_channel_for(self, role: str) -> int | None:
        """Which hardware input carries `role`, or None. The lookup routing actually needs."""
        for i in range(self.inputs):
            if self.input_role(i) == role:
                return i
        return None

    def input_socket(self, ch: int) -> str:
        """Which physical socket input `ch` is -- "Port 2 L".

        Channels come in pairs on multichannel hardware (the 8xOUT is four stereo jack pairs, and
        it refuses odd channel counts for exactly that reason), so the pair number and the side
        are derivable. This is what you trace a cable to; the role is what the signal is.
        """
        return f"Port {ch // 2 + 1} {'L' if ch % 2 == 0 else 'R'}"

    def input_label(self, ch: int) -> str:
        """What to SHOW for input `ch`: an explicit name, else its role."""
        return str(self.input_names.get(str(ch)) or "").strip() or self.input_role(ch)

    def measured_outputs(self) -> list[int]:
        """Outputs a sweep should drive. Everything else is excluded from measurement."""
        return sorted(s.out for s in self.strips if s.measure and s.acoustic)

    def corrected_outputs(self) -> list[int]:
        return sorted(s.out for s in self.strips
                      if s.source == "corrected" and s.acoustic and not s.mute)

    def normalise(self) -> "HardwareConfig":
        """Force the invariants a non-acoustic output has, in place. Returns self.

        A tactile or aux output is never corrected and never measured. That was enforced by
        the editing UI, which meant it held only for configurations that had been through
        that particular screen -- not for one loaded from disk, arriving over HTTP, or built
        in code. Enforcing it on the model instead makes it true wherever the config came
        from, and it is exactly the invariant with acoustic consequences: a shaker left in
        the measured set puts structure-borne energy into the sweep.
        """
        for st in self.strips:
            if not st.acoustic:
                st.source, st.measure = "manual", False
        # A strip holds at most ONE send per input. Repairs configs already written by the
        # additive centre-downmix bug: three sends from the centre play the centre three times,
        # which is +9.5 dB of dialogue rather than a cosmetic blemish, so loading the file is
        # enough to fix it.
        self.dedupe_sends()
        # The primary output device is DERIVED, not chosen. Once every logical channel names the
        # hardware channel it plays (the patchbay), "which device" is simply the first card the
        # strips point at -- so asking the user for it as well invited the two to disagree. It is
        # still stored, because the resume path, `_output()` and the resolved_output fallback all
        # read it, and a config with no strips (or none assigned yet) keeps whatever it had.
        devs = self.output_devices()
        if devs:
            self.playback_device = devs[0]
        # "Use this routing for playback" is not a choice any more, it is a FACT: the routing is
        # what plays, and it plays as soon as it can. There is no longer any other way to say which
        # device to use, so the old toggle offered "play through something you cannot see or
        # choose" -- worse than not playing. Configured means at least one output is assigned to a
        # hardware channel; anything less is not a quieter setup, it is an unfinished one.
        self.enabled = bool(devs)
        return self

    @property
    def configured(self) -> bool:
        """Is there somewhere for sound to go? Nothing plays until there is."""
        return bool(self.output_devices())

    def why_not_configured(self) -> str:
        """One line saying what is missing, or "" when the routing can play."""
        if self.configured:
            return ""
        if not self.strips:
            return "no output channels are set up yet -- pick a speaker setup first"
        return ("no output channel has been assigned to a hardware channel yet -- open Routing, "
                "tick the sound cards you use under Output devices, then choose a channel on each "
                "output strip")

    # -- validation ----------------------------------------------------------

    def problems(self) -> list[str]:
        """Everything wrong with this configuration, in words the user can act on.

        Returned rather than raised, and complete rather than first-only: a routing screen
        should show every problem at once, not make you fix them one reload at a time.
        """
        out = []
        if self.inputs < 1:
            out.append("there must be at least one input")
        if self.outputs < 1:
            out.append("there must be at least one output")
        seen = set()
        for s in self.strips:
            if not (0 <= s.out < self.outputs):
                out.append(f"{s.label()} is output {s.out + 1}, beyond the {self.outputs} "
                           f"available")
                continue
            if s.out in seen:
                out.append(f"two strips both drive output {s.out + 1}")
            seen.add(s.out)
            out += [f"{s.label()}: {p}" for p in s.problems(self.fs, self.inputs)]
        missing = [i for i in range(self.outputs) if i not in seen]
        if missing:
            out.append("no strip for output(s) "
                       + ", ".join(str(i + 1) for i in missing))
        # Patchbay: two logical channels cannot share one hardware channel (both would drive the
        # same jack). Only checked once devices are assigned -- an all-default config resolves every
        # strip to the one playback_device at its own `out`, which the uniqueness above already covers.
        hw_seen: dict = {}
        for s in self.strips:
            dev, ch = self.resolved_output(s)
            if not dev:
                continue
            if (dev, ch) in hw_seen:
                out.append(f"{s.label()} and {hw_seen[(dev, ch)]} both play {dev} channel {ch + 1}")
            hw_seen[(dev, ch)] = s.label()
        if not self.measured_outputs():
            out.append("no output takes part in measurement, so a sweep would measure "
                       "nothing - at least one main or sub must have 'measure' set")
        return out

    def warnings(self) -> list[str]:
        """Non-blocking notices about a VALID config -- an unrouted (silent) output, for now.
        Kept out of problems() so they never block the routing from auto-applying; the screen
        shows them as hints, not errors."""
        out = []
        for s in self.strips:
            if 0 <= s.out < self.outputs:
                out += [f"{s.label()}: {w}" for w in s.warnings()]
        return out

    @property
    def valid(self) -> bool:
        return not self.problems()

    # -- patchbay: logical channels -> hardware channels ---------------------

    @staticmethod
    def output_assigned(strip) -> bool:
        """Has this strip actually been GIVEN a hardware channel, as opposed to falling back?

        `resolved_output` deliberately answers "where would this play", filling both halves in
        from `playback_device` and the strip's own index. That is the right answer for the engine
        and the wrong one for a picker: shown as the current selection it made an unassigned
        output look exactly like an assigned one, so a 4.1 was measured with two channels that
        only worked by accident -- reported as "I can see them assigned in the UI".
        """
        return bool(strip.device) and strip.device_channel is not None and strip.device_channel >= 0

    def resolved_output(self, strip) -> tuple:
        """(device, hardware_channel) this logical channel plays out of.

        `strip.device` is stored in the form the TARGET machine opens -- "hw:Audio" for an ALSA
        card, "BlackHole 2ch" for a CoreAudio/WASAPI device -- because Routing configures a
        specific instance and the string has to be openable THERE. So this is identity, not a
        translation: the enumeration side (gui_imgui.output_cards) decides the form once.

        An unset device falls back to the single playback_device and an unset channel to the
        strip's own index, which is the plain one-device setup.
        """
        dev = strip.device or self.playback_device
        ch = strip.device_channel if (strip.device_channel is not None
                                      and strip.device_channel >= 0) else strip.out
        return dev, ch

    def output_devices(self) -> list:
        """The distinct output cards this routing drives, in first-seen order. Each becomes its own
        CamillaDSP engine -- one per card, so separate cards run drift-safe on their own clocks."""
        seen: list = []
        for s in self.strips:
            dev = self.resolved_output(s)[0]
            if dev and dev not in seen:
                seen.append(dev)
        return seen

    def remapped_for_device(self, device: str) -> tuple:
        """(strips rewritten onto this card's local channels, {logical: local}).

        THE one place a logical channel becomes a hardware channel. It was two places -- the
        per-card compiler in `export.py` and the playback path in `runtime.py` -- each doing the
        same rewrite with its own copy of the reasoning and its own `object.__setattr__`, which is
        exactly the "if you find yourself fixing the same rule in a second place, consolidate the
        owners first" case in AGENTS.md.

        Each returned strip keeps its logical channel in `lf_source_channel`, so anything the
        design keyed by logical number can still find it after `out` has been rewritten.
        """
        import dataclasses

        local, mapping = [], {}
        for st in self.strips_for_device(device):
            _dev, ch = self.resolved_output(st)
            moved = dataclasses.replace(st, out=int(ch), lf_source_channel=int(st.out))
            local.append(moved)
            mapping[int(st.out)] = int(ch)
        return local, mapping

    def strips_for_device(self, device: str) -> list:
        """The logical channels that play out of `device`, in hardware-channel order."""
        subset = [s for s in self.strips if self.resolved_output(s)[0] == device]
        return sorted(subset, key=lambda s: self.resolved_output(s)[1])

    def device_label(self, card_id: str, hw_name: str = "") -> str:
        """What to SHOW for a card: the user's custom name, else the hardware name, else the id.

        Accepts either a bare card id ("Audio") or a resolved device ("hw:Audio") -- callers have
        one or the other depending on whether they came from the card list or from
        resolved_output(), and showing a raw 'hw:Audio' where a name was set defeats the naming.
        """
        cid = (card_id or "").split(":")[-1].split(",")[0]
        return (self.device_names.get(cid) or self.device_names.get(card_id)
                or hw_name or card_id)

    def use_output(self, card_id: str, hw_name: str = "") -> bool:
        """May this card be picked as an output? The user's explicit choice, else the default for
        its kind (see default_use_output)."""
        # Either id form: callers hold "hw:Audio" (what the engine opens) or "Audio" (the /proc id),
        # and a lookup that only knew one silently lost the user's choice -- the same mismatch that
        # made a renamed card show its factory name again.
        cid = (card_id or "").split(":")[-1].split(",")[0]
        for k in (card_id, cid):
            if k in self.device_use:
                return bool(self.device_use[k])
        return default_use_output(card_id, hw_name)

    # -- serialisation -------------------------------------------------------

    def as_dict(self) -> dict:
        """The routing as stored and as served over the API.

        `lf_source_channel` is dropped: it is a compile-time artefact of the per-card remap, and a
        derived value sitting in the stored routing is a second answer to "which channel is this"
        that is free to drift from the first. `from_dict` does not read it either, so a config that
        somehow carries one is ignored rather than believed.
        """
        d = asdict(self)
        for strip in d.get("strips") or []:
            strip.pop("lf_source_channel", None)
        # Device names are written by CARD NAME, never by index. `hw:3,0` means "whatever card is
        # third today", and what is third changes when anything else registers -- a second loopback
        # card did exactly that on 2026-08-30 and silently repointed the program input at it. Done
        # here rather than at every call site because this is the one place the routing becomes
        # bytes, and a rule enforced in one place is a rule.
        for key in ("capture_device", "playback_device"):
            if d.get(key):
                d[key] = _stable(d[key])
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "HardwareConfig":
        strips = []
        for s in d.get("strips") or []:
            strips.append(Strip(
                out=int(s.get("out", 0)), name=str(s.get("name", "")),
                role=str(s.get("role", "main")), source=str(s.get("source", "corrected")),
                sends=[Send(input=int(x.get("input", 0)),
                            gain_db=float(x.get("gain_db", 0.0)),
                            invert=bool(x.get("invert", False)))
                       for x in (s.get("sends") or [])],
                peq=[PEQ(type=str(b.get("type", "Peaking")),
                         freq=float(b.get("freq", 1000.0)), q=float(b.get("q", 1.0)),
                         gain=float(b.get("gain", 0.0)),
                         enabled=bool(b.get("enabled", True)))
                     for b in (s.get("peq") or [])],
                highpass=_xo(s.get("highpass")), lowpass=_xo(s.get("lowpass")),
                gain_db=float(s.get("gain_db", 0.0)),
                delay_ms=float(s.get("delay_ms", 0.0)),
                invert=bool(s.get("invert", False)), mute=bool(s.get("mute", False)),
                measure=bool(s.get("measure", True)),
                device=str(s.get("device", "")),
                device_channel=int(s.get("device_channel", -1))))
        return cls(inputs=int(d.get("inputs", 2)), outputs=int(d.get("outputs", 2)),
                   fs=int(d.get("fs", 48000)), strips=strips, name=str(d.get("name", "")),
                   # Normalised on the way IN as well as out, so a file written before this
                   # existed converges the first time anything saves -- and so a stale index is
                   # resolved while the mapping is still whatever it is, rather than being carried
                   # forward as a number that means something different next boot.
                   capture_device=_stable(d.get("capture_device", "")),
                   capture_source=str(d.get("capture_source", "")),
                   playback_device=_stable(d.get("playback_device", "")),
                   device_names=dict(d.get("device_names") or {}),
                   device_use={k: bool(v) for k, v in (d.get("device_use") or {}).items()},
                   enabled=bool(d.get("enabled", False)),
                   input_format=str(d.get("input_format", "")),
                   input_roles={str(k): str(v)
                                for k, v in (d.get("input_roles") or {}).items()},
                   input_names={str(k): str(v)
                                for k, v in (d.get("input_names") or {}).items()},
                   surround_steer=bool(d.get("surround_steer", False))).normalise()


#: Devices that are not somewhere to connect a speaker: the virtual cables the PROGRAM arrives on.
#: Offering one as an output invites a feedback loop, and on every platform the program source is
#: exactly such a device -- snd-aloop on Linux, BlackHole/Soundflower on macOS, VB-Audio/Voicemeeter
#: on Windows. dummy/null are placeholders. HDMI is real hardware and stays available (someone may
#: genuinely drive a TV or an AVR with it); it is simply listed for the user to tick.
_VIRTUAL_CARDS = ("loopback", "dummy", "null", "snd-aloop",
                  "blackhole", "soundflower",            # macOS virtual cables
                  "vb-audio", "cable input", "voicemeeter")   # Windows virtual cables


def default_use_output(card_id: str, hw_name: str = "") -> bool:
    """Is this card an output candidate by default? True for real sound cards, False for the
    virtual ones. The user's tick in Routing overrides this either way."""
    blob = f"{card_id} {hw_name}".lower()
    return not any(v in blob for v in _VIRTUAL_CARDS)


def _alsa_card(card_id: str) -> str:
    """A patchbay card id ('Audio') as a device string the engine can open ('hw:Audio').

    The patchbay stores the /proc card ID, which is stable across reboots where the card INDEX is
    not -- but ALSA needs the hw: prefix to open it. Anything already carrying a prefix or a device
    path ('hw:Audio', 'plughw:...', a named PCM with a colon) is passed through untouched.
    """
    c = (card_id or "").strip()
    return c if (not c or ":" in c) else f"hw:{c}"


def _xo(d) -> Crossover | None:
    if not d:
        return None
    return Crossover(freq=float(d.get("freq", 80.0)), order=int(d.get("order", 4)),
                     type=str(d.get("type", "LinkwitzRiley")))


# ---- persistence ------------------------------------------------------------
# On the machine that PLAYS, not in a profile: it describes that machine's wiring, and a
# profile designed on a laptop must not carry the laptop's routing to a Pi with eight outputs.


def _path() -> str:
    from .store import home
    return os.path.join(home(), "hardware.json")


def load() -> HardwareConfig:
    """The saved configuration, or a plain stereo default. Never raises."""
    try:
        with open(_path(), encoding="utf-8") as fh:
            return HardwareConfig.from_dict(json.load(fh))
    except (OSError, ValueError, TypeError, KeyError):
        return HardwareConfig.stereo()


def save(cfg: HardwareConfig) -> str:
    """Write it. Returns "" or why it could not be written."""
    try:
        os.makedirs(os.path.dirname(_path()), exist_ok=True)
        with open(_path(), "w", encoding="utf-8") as fh:
            json.dump(cfg.as_dict(), fh, indent=2)
        return ""
    except (OSError, TypeError, ValueError) as e:
        return str(e)
