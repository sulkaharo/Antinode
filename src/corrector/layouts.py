"""Named speaker setups: 2.0, 2.1, 5.1 … as one choice that informs everything else.

The setup used to be smeared across three settings that had to agree by hand: a channel
count, a "route bass to a subwoofer" checkbox, and a sub-channel number. Nothing said "this
is a 2.1 system"; the user assembled it from parts, and every part of the software that
needed to know (measurement groups, bass management, routing strips, channel labels on
graphs) re-derived it separately. Picking a named layout replaces all of that with one fact.

Channel order is **SMPTE/WAV order** (FL FR FC LFE BL BR SL SR), because that is what
multichannel WAV files, most interfaces and every surround source use — so channel 3 of a
5.1 layout is the LFE both here and on the wire. The one deliberate deviation: there is no
attempt to model height/Atmos layouts. Nothing in the correction knows about elevation, and
a named layout implying support we do not have would be worse than absence.

⚠️ NOT in `fingerprint.DESIGN_MODULES`, on purpose: a layout describes the *system*, like
`hardware.py`, and renaming a channel label must not mark every saved profile stale. The
numbers a layout feeds into a design (channel count, sub channel) are stored in the profile
itself, as they always were.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Layout:
    key: str                    # "2.1" — what is stored in settings
    title: str                  # "2.1  stereo + sub" — what the picker shows
    channels: tuple             # ((label, role), ...) in SMPTE order; roles from hardware.ROLES

    @property
    def n_channels(self) -> int:
        return len(self.channels)

    @property
    def sub_channel(self):
        """Index of the first LFE/sub channel, or None. The bass-management default."""
        return next((i for i, (_l, role) in enumerate(self.channels) if role == "sub"), None)

    @property
    def has_sub(self) -> bool:
        return self.sub_channel is not None

    @property
    def bass_managed(self) -> bool:
        """True when the sub is DERIVED from the mains (labelled SUB), not a discrete source
        channel (labelled LFE). A 2.1 music system sums the stereo mains into the sub; a 5.1
        stream carries a real LFE channel. This decides how many input channels the source
        actually provides -- which is the "why is there a third input?" confusion for 2.1."""
        return any(role == "sub" and label != "LFE" for label, role in self.channels)

    @property
    def source_channels(self) -> int:
        """How many channels the incoming stream carries. For a bass-managed layout that is
        just the mains (the sub is made from them); for a discrete layout it is every
        channel."""
        return len(self.mains()) if self.bass_managed else self.n_channels

    def mains(self) -> list[int]:
        return [i for i, (_l, role) in enumerate(self.channels) if role == "main"]

    def label(self, ch: int) -> str:
        if 0 <= ch < len(self.channels):
            return self.channels[ch][0]
        return str(ch)

    def role(self, ch: int) -> str:
        if 0 <= ch < len(self.channels):
            return self.channels[ch][1]
        return "main"

    def measure_groups(self, mixed: bool = False) -> list:
        """Measurement groups: every channel alone, optionally the stereo pair summed.

        Every channel including the sub — a sub radiates into the room and is exactly what
        bass management needs measured. `mixed` adds the FL+FR sum, which the stereo path
        uses for inter-channel checks; it only makes sense when both exist.
        """
        groups = [[c] for c in range(self.n_channels)]
        if mixed and self.n_channels >= 2:
            groups.append([0, 1])
        return groups


def _main(label):
    return (label, "main")


def _sub(label="SUB"):
    return (label, "sub")


#: The registry the picker shows, in the order it shows them. Keys are stable — they land in
#: settings.json — so add, do not rename.
LAYOUTS = {
    "2.0": Layout("2.0", "2.0  stereo", (_main("FL"), _main("FR"))),
    "2.1": Layout("2.1", "2.1  stereo + sub", (_main("FL"), _main("FR"), _sub())),
    "3.1": Layout("3.1", "3.1  stereo + centre + sub",
                  (_main("FL"), _main("FR"), _main("C"), _sub())),
    "4.0": Layout("4.0", "4.0  quad", (_main("FL"), _main("FR"), _main("RL"), _main("RR"))),
    "4.1": Layout("4.1", "4.1  quad + sub",
                  (_main("FL"), _main("FR"), _main("RL"), _main("RR"), _sub())),
    # SMPTE order: the LFE sits at index 3, between the centre and the rears, exactly as a
    # 5.1 WAV or an eARC extractor delivers it.
    "5.1": Layout("5.1", "5.1  surround",
                  (_main("FL"), _main("FR"), _main("C"), _sub("LFE"),
                   _main("RL"), _main("RR"))),
    "7.1": Layout("7.1", "7.1  surround",
                  (_main("FL"), _main("FR"), _main("C"), _sub("LFE"),
                   _main("RL"), _main("RR"), _main("SL"), _main("SR"))),
}

#: The escape hatch: an arbitrary channel count with no named roles, for hardware the list
#: does not describe (the 8-in/8-out HAT with an active crossover lives in the Routing tab,
#: whose strips carry their own roles).
CUSTOM = "custom"


def get(key: str) -> Layout | None:
    return LAYOUTS.get(key)


_BY_COUNT_LAYOUT: dict[int, str] = {
    2: "2.0",
    3: "2.1",
    4: "4.0",
    5: "4.1",
    6: "5.1",
    8: "7.1",
}

# Standard 7-channel full-range surround (7.0) for 7-channel profiles/measurements
# when no matching hardware strip map or explicit layout key is available.
_SEVEN_CH_CHANNELS: tuple[tuple[str, str], ...] = (
    ("FL", "main"), ("FR", "main"), ("C", "main"),
    ("RL", "main"), ("RR", "main"), ("SL", "main"), ("SR", "main"),
)


def resolve_channels(
    channels: list[int],
    *,
    layout_key: str | None = None,
    strips: list | None = None,
) -> list[dict]:
    """Single source of truth for mapping channel indices to (label, role) across all views.

    Priority:
      1. Hardware `strips` whenever they cover EVERY channel in `channels` (exact or superset,
         e.g. an 8-output DAC running a 7-channel or 5-channel profile). Hardware strips are the
         ground truth of physical DAC wiring; a narrower host (e.g. 5-strip local 4.1) is never
         partially spliced onto a wider profile.
      2. Explicit `layout_key` matching `len(channels)`.
      3. Canonical `LAYOUTS` entry for `len(channels)` (plus 7.0 for 7 channels).
      4. Generic `CH{n}` fallback for non-standard counts.
    """
    chans = sorted(set(int(c) for c in channels))
    if not chans:
        return [{"ch": 0, "label": "FL", "role": "main"}, {"ch": 1, "label": "FR", "role": "main"}]

    # 1. Authoritative hardware strips covering every channel in `chans`
    if strips:
        strip_by_out: dict[int, tuple[str, str]] = {}
        for s in strips:
            if isinstance(s, dict):
                out_i = int(s.get("out", -1))
                nm = str(s.get("name") or "").strip().upper()
                rl = str(s.get("role") or "main").lower()
            else:
                out_i = int(getattr(s, "out", -1))
                nm = str(getattr(s, "name", "") or "").strip().upper()
                rl = str(getattr(s, "role", "main") or "main").lower()
            if out_i >= 0:
                strip_by_out[out_i] = (nm or f"CH{out_i + 1}", "sub" if rl in ("sub", "lfe") else "main")
        if all(c in strip_by_out for c in chans):
            return [{"ch": ch, "label": strip_by_out[ch][0], "role": strip_by_out[ch][1]}
                    for ch in chans]

    # 2. Explicit layout key
    if layout_key:
        lay = get(str(layout_key))
        if lay is not None and lay.n_channels == len(chans):
            return [{"ch": ch, "label": lay.label(i).upper(), "role": lay.role(i)}
                    for i, ch in enumerate(chans)]

    # 3. Canonical layout by channel count
    key = _BY_COUNT_LAYOUT.get(len(chans))
    if key is not None:
        lay = LAYOUTS[key]
        return [{"ch": ch, "label": lay.label(i).upper(), "role": lay.role(i)}
                for i, ch in enumerate(chans)]
    if len(chans) == 7:
        return [{"ch": ch, "label": _SEVEN_CH_CHANNELS[i][0], "role": _SEVEN_CH_CHANNELS[i][1]}
                for i, ch in enumerate(chans)]

    # 4. Fallback
    return [{"ch": ch, "label": f"CH{ch + 1}", "role": "main"} for ch in chans]


def keys() -> list[str]:
    return list(LAYOUTS)


def titles() -> list[str]:
    return [lay.title for lay in LAYOUTS.values()] + ["custom  (set a channel count)"]


#: What the PROGRAM's channels are, in the order they arrive: key -> role per input channel.
#:
#: Separate from LAYOUTS, which describes SPEAKERS. The two are routinely different and that is the
#: normal case rather than an edge one -- a 5.1 feed into a 4.1 system has six inputs and five
#: outputs, and the centre has to go somewhere. Conflating them is why an input channel had no
#: identity at all: outputs got roles from the speaker layout and inputs got a number.
#:
#: The order is the standard interleave (WAV/ALSA): L, R, C, LFE, then the surrounds. Getting it
#: wrong is not cosmetic -- it decides which channel the LFE trim and the centre downmix act on.
#: Labels are the SAME vocabulary as LAYOUTS above (FL FR C LFE RL RR SL SR), not a second one.
#: An input labelled FL and an output labelled FL should read as the same kind of thing, because
#: routing one to the other is the ordinary case.
INPUT_FORMATS: dict[str, tuple] = {
    "2.0": ("FL", "FR"),
    "4.0": ("FL", "FR", "RL", "RR"),
    "5.1": ("FL", "FR", "C", "LFE", "RL", "RR"),
    "7.1": ("FL", "FR", "C", "LFE", "RL", "RR", "SL", "SR"),
}

#: Label -> what it is in words. Shown in the picker itself, not only in a tooltip.
#:
#: RL/RR and SL/SR are DIFFERENT speaker positions, not two names for the surrounds: RL/RR is the
#: rear pair -- the surrounds of a 4.0, 4.1 or 5.1 system -- and SL/SR is the extra SIDE pair that
#: only 7.1 has. Offering all eight as bare abbreviations made that unguessable, and someone
#: setting up 5.1 reasonably read "SL" as their surround. The words are the fix; the vocabulary
#: itself is `LAYOUTS`' and is left alone, because it is also what the graphs and the measurement
#: labels say.
INPUT_ROLE_NAMES: dict[str, str] = {
    "-": "not connected",
    "FL": "Front left", "FR": "Front right", "C": "Centre",
    "LFE": "LFE (low-frequency effects)",
    "RL": "Rear left (surround in 4.x / 5.1)", "RR": "Rear right (surround in 4.x / 5.1)",
    "SL": "Side left (7.1 only)", "SR": "Side right (7.1 only)",
}


def input_role_title(role: str) -> str:
    """"RL  Rear left (surround in 4.x / 5.1)" -- what a role picker should actually show."""
    words = INPUT_ROLE_NAMES.get(role, "")
    return f"{role}  {words}" if words else role


#: What an input channel may be ASSIGNED to. "-" is a channel that carries nothing we want.
INPUT_ROLE_CHOICES: tuple = ("-", "FL", "FR", "C", "LFE", "RL", "RR", "SL", "SR")


def input_format_titles() -> list:
    """(key, title) for the input-format picker, plus the discrete fallback."""
    return [(k, f"{k}  {'/'.join(v[:4])}{'...' if len(v) > 4 else ''}")
            for k, v in INPUT_FORMATS.items()] + [(CUSTOM, "discrete  (numbered channels)")]


def infer_input_format(n_channels: int) -> str:
    """The format a source with this many channels most likely is. `custom` when nothing fits.

    A guess, and only ever a default: a 6-channel source is 5.1 far more often than it is six
    unrelated channels, but the user can say otherwise and that choice is what gets stored.
    """
    for key, roles in INPUT_FORMATS.items():
        if len(roles) == n_channels:
            return key
    return CUSTOM


def input_roles(key: str, n_channels: int) -> list:
    """Role per input channel for `key`, padded/truncated to `n_channels`.

    Padded rather than refused: a card opened at its full 8 channels carrying a 5.1 programme has
    two channels that genuinely are nothing, and calling them "in 7"/"in 8" is the honest answer.
    """
    roles = list(INPUT_FORMATS.get(key, ()))
    if len(roles) > n_channels:
        return roles[:n_channels]
    return roles + [f"in {i + 1}" for i in range(len(roles), n_channels)]


def infer(n_channels: int, bass_enabled: bool = False, sub_channel: int = 2) -> str:
    """The layout key a legacy settings file most likely meant.

    Settings older than the picker carry only the three separate values; this maps the
    combinations the old UI could express onto names, so nobody's setup changes meaning on
    upgrade. Anything unrecognisable is `custom`, which preserves the raw count.
    """
    # Asked of the LAYOUTS table rather than hand-written, because the hand-written version listed
    # only 2.0, 2.1, 4.0 and 5.1 -- so 3.1, 4.1 and 7.1 could be PICKED but never recognised. That
    # is not a cosmetic gap: `U.layout` is re-derived from the config every time it loads, so
    # choosing 4.1 showed "custom" again a moment later and looked like the picker refusing the
    # choice. Every layout the picker offers must survive the round trip, and the only way to keep
    # that true as layouts are added is to derive it from the same table the picker reads.
    for key, lay in LAYOUTS.items():
        if lay.n_channels != n_channels or lay.has_sub != bool(bass_enabled):
            continue
        if lay.has_sub and lay.sub_channel is not None and lay.sub_channel != sub_channel:
            continue
        return key
    return CUSTOM


def to_hardware(key: str, fs: int = 48000, crossover: float = 80.0):
    """A HardwareConfig realising a layout: one strip per output, routed from the source.

    The input count is the SOURCE's channel count, not the output count -- a 2.1 system plays
    a stereo source, so it has two inputs and derives the sub, rather than the phantom third
    input the old one-to-one mapping produced. Two shapes:

    * **Discrete** (5.1, 7.1 -- the sub is labelled LFE): the source already has every
      channel, so each output takes its own input one-to-one, including the LFE.
    * **Bass-managed** (2.1, 3.1, 4.1 -- the sub is labelled SUB): the source is the mains
      only. Each main takes its own input and is high-passed; the sub sums all the main
      inputs and is low-passed. A centre with a stereo source is fed from both inputs.
    """
    from .hardware import (Crossover, HardwareConfig, Send, Strip, bass_sum_gain_db,
                           lfe_trim_db)
    lay = get(key)
    if lay is None:
        return HardwareConfig.stereo(fs)
    n_in = lay.source_channels
    cfg = HardwareConfig(inputs=n_in, outputs=lay.n_channels, fs=fs)
    main_idx = lay.mains()                        # output indices that are mains
    # Map each MAIN output to a source input in order; a centre beyond the source width is
    # fed from all inputs (a stereo source has no discrete centre).
    for pos, out in enumerate(main_idx):
        label, role = lay.channels[out]
        if not lay.bass_managed:
            # Discrete source: the channel is at its OWN index in the stream (5.1 RL is input
            # 4, not "the fourth main"), so map by output index, not enumeration position.
            sends = [Send(input=out)]
        elif pos < n_in:
            sends = [Send(input=pos)]
        else:
            # A centre with a narrower (stereo) source: sum the mains, no discrete feed.
            sends = [Send(input=j, gain_db=-3.0) for j in range(n_in)]
        st = Strip(out=out, name=label, role=role, sends=sends)
        if lay.bass_managed:
            st.highpass = Crossover(freq=crossover)
        cfg.strips.append(st)
    for out, (label, role) in enumerate(lay.channels):
        if role != "sub":
            continue
        if lay.bass_managed:
            # Derived: sum every main input, low-passed, at the ONE bass-sum rule --
            # `bass_sum_gain_db`, which is -20*log10(n) and records why. This was a flat -6.0 dB
            # whatever the count: right for the 2.1 it was written against (-6.02 dB), and +3.5 dB
            # on a 3.1, +6.0 dB on a 4.1. `HardwareConfig.bass_manage_sub` had followed the rule
            # all along, so the two paths disagreed about the same routing.
            sends = [Send(input=j, gain_db=bass_sum_gain_db(n_in)) for j in range(n_in)]
            st = Strip(out=out, name=label, role=role, sends=sends,
                       lowpass=Crossover(freq=crossover))
        else:
            # Discrete LFE: its own source channel, already band-limited at the source, and
            # carrying `lfe_trim_db()` -- the standard's +10 dB replay gain, which lives in
            # hardware.py so that this path and `HardwareConfig.bass_manage_sub` cannot disagree.
            # They are the same two places `bass_sum_gain_db` had to be consolidated out of, for
            # the same reason: the copies drifted and two ways of building one routing stopped
            # agreeing. `tests/test_hardware.py` fails if these two ever part again.
            st = Strip(out=out, name=label, role=role,
                       sends=[Send(input=out, gain_db=lfe_trim_db())])
        cfg.strips.append(st)
    cfg.strips.sort(key=lambda s: s.out)
    return cfg.normalise()
