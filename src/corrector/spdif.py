"""IEC 61937 burst framing: finding the compressed stream inside an S/PDIF sample stream.

This is the front end of the TV input (`docs/toslink-hardware.md`, `docs/backlog.md` under
*Capturing real 5.1 from a TV*), and the first thing built for it, deliberately.

**Why this module knows nothing about where the bytes came from.** `backlog.md` ranks three front
ends -- a USB card with an optical input, a hardware S/PDIF receiver feeding PIO, and biphase-mark
decode in PIO -- and records that all three deliver the same 32-bit subframes, so about 90% of the
work is identical whichever wins. The ranking is not settled and the hardware is not built. So the
input here is BYTES, and the choice of front end is deferred: this module is fed by a file, an ALSA
capture, or a PIO DMA buffer without knowing the difference. Choosing late is the whole point --
picking a front end first is what would make this code have to be written twice.

**What this is for, concretely.** `backlog.md` defines the gate that decides the front end:

    count 0xF872 / 0x4E1F sync words for ten minutes, expect 31.25/s and zero CRC failures

That test has never been run, because until now there was nothing to run it with. `GateStats`
below is that instrument. 31.25/s is not a magic number: an AC-3 frame is 1536 samples and the
burst period is `AC3_FRAME_SIZE << 2` = 6144 bytes (ffmpeg `spdifdec.c`), so at 48 kHz it is
48000 / 1536 = 31.25 exactly.

## What is verified, and what is transcribed

Everything about the burst layout was read out of FFmpeg's `libavformat/spdif.h` and
`spdifdec.c` at master on 2026-09-05, which `backlog.md` names as the reference to use rather than
writing a burst parser from the spec:

* `Pa = 0xF872`, `Pb = 0x4E1F`, an 8-byte burst header (Pa, Pb, Pc, Pd), `AC3 = 0x01`,
  `EAC3 = 0x15`, and the AC-3 burst period of `1536 << 2` bytes.
* **`Pd` is a length in BITS, not bytes**, for everything except E-AC-3, where
  `spdif_get_pkt_size_bits` shifts it left by 3. Getting this wrong gives an eighth of a frame and
  a parser that resyncs forever.
* **The payload is byte-swapped relative to the codec's own framing.** `ff_spdif_read_packet`
  calls `ff_spdif_bswap_buf16` before handing the packet on, which is why an AC-3 frame reads
  `0x770B` on the wire and `0x0B77` once unswapped -- the case `backlog.md` warns about.

`crc16_ansi` is verified against the published CRC-16/BUYPASS check value (`"123456789"` ->
`0xFEE8`), so the primitive is proven. **Its APPLICATION to AC-3 is transcribed from ffmpeg's
`ac3dec.c` and has NOT been checked against a real AC-3 frame** -- there is no encoder on the
development machine and no captured stream yet. `ac3_crc_ok` says so in its own docstring, and
proving it is part of the first real capture, not of this file.

## What is deliberately not here

Decoding. The clock domain. Channel order. Those are the next modules and each has a trap recorded
in `backlog.md` already -- liba52 interleaves LFE first, dialnorm moves the level between the PCM
and AC-3 paths, and a TV that is on but silent emits valid digital zero all day. This module's job
stops at "here is a burst, here is its type, here is its payload".
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: The preamble, as the two 16-bit words the standard names. Kept in this form because every
#: document and every bug report quotes them this way.
PA = 0xF872
PB = 0x4E1F

#: The same preamble as it appears in a captured BYTE stream. A 16-bit sample is stored
#: little-endian, so `PA` arrives as `72 F8`. ffmpeg scans for exactly this pattern
#: (`AV_BSWAP16C(SYNCWORD1) << 16 | AV_BSWAP16C(SYNCWORD2)` = 0x72F81F4E); it is written out as
#: bytes here so the scan is a substring search rather than a shift register.
WIRE_SYNC = b"\x72\xf8\x1f\x4e"

#: Pa, Pb, Pc, Pd -- four 16-bit words.
BURST_HEADER_BYTES = 8

#: An AC-3 frame is this many samples, and the burst repeats every `AC3_FRAME_SAMPLES << 2` bytes
#: (2 channels x 2 bytes). The gate test's 31.25/s is 48000 / 1536.
AC3_FRAME_SAMPLES = 1536
AC3_PERIOD_BYTES = AC3_FRAME_SAMPLES << 2

#: The AC-3 syncword, AFTER the payload has been unswapped. On the wire it reads 0x770B.
AC3_SYNCWORD = 0x0B77


class DataType:
    """`Pc`'s low byte. Only the ones this appliance can meet are named.

    NULL and PAUSE are here because they are the trap `backlog.md` records: they are silence with a
    valid clock, NOT loss of lock, and a parser that treats them as an error will drop the stream
    every time the TV shows a menu.
    """

    NULL = 0x00
    AC3 = 0x01
    MPEG1_L1 = 0x04
    MPEG1_L2 = 0x05          # also MPEG-2 without extension
    MPEG2_EXT = 0x06
    MPEG2_AAC = 0x07
    MPEG2_L1_LSF = 0x08
    MPEG2_L2_LSF = 0x09
    MPEG2_L3_LSF = 0x0A
    PAUSE = 0x03
    DTS1 = 0x0B
    DTS2 = 0x0C
    DTS3 = 0x0D
    ATRAC = 0x0E
    ATRAC3 = 0x0F
    EAC3 = 0x15
    DTS_HD = 0x11
    WMAPRO = 0x13
    MAT = 0x16               # Dolby TrueHD

    #: Valid framing that carries no codec payload. Not a fault.
    SILENT = (NULL, PAUSE)


_NAMES = {v: k for k, v in vars(DataType).items()
          if isinstance(v, int) and not k.startswith("_")}


def type_name(data_type: int) -> str:
    return _NAMES.get(data_type & 0xFF, f"0x{data_type & 0xFF:02x}")


# ---- what we do with each type, and who decides -------------------------------------------------
#
# ## UPSTREAM IS `toslink-box/decoder/policy.py`, AND THIS IS A KNOWN DUPLICATE
#
# The standalone project carries the canonical table and generates its C header from it, so the C
# decoder and that table cannot drift. This copy exists because corrector is a separate repo and
# cannot import across one. **Two copies of a licensing decision is exactly the second owner this
# project warns about**, and it is recorded here rather than papered over: when toslink-box is
# published, this table is replaced by a generated block or a vendored import, with a drift test.
# Until then, a change here has to be made there too.
#
# ## THIS TABLE IS THE OWNER'S DECLARED DECISION, NOT A TECHNICAL FACT
#
# Whether a codec may be decoded is a licensing question that depends on jurisdiction and on how
# the result is distributed, and it is not one this file can answer. What this file can do is make
# the decision a SINGLE DECLARED LIST with a reason against every entry, so it is reviewable and
# changeable in one place -- rather than a scatter of `if data_type == ...` that nobody can audit.
#
# Notes gathered for that decision, offered as considerations and explicitly NOT as legal advice:
#
#   * **Patents and trademarks are different things**, and conflating them is the usual error. A
#     format whose patents have expired can still carry a live trademark: decoding AC-3 is not the
#     same question as calling a product "Dolby Digital", and only the second needs a brand licence.
#   * **AC-3** was specified 1991-94 and its core patents have run out; ffmpeg's decoder is in the
#     default build with no flags. This is the one everything here actually needs -- it is what an
#     LG sends over optical.
#   * **MPEG-1/2 Layer II** patents expired long ago. It is DVB broadcast audio and a TV normally
#     transcodes it, so it is here for completeness rather than need.
#   * **E-AC-3, TrueHD (MAT), DTS-HD, WMA Pro** are all substantially newer and their patent
#     positions are live or unclear. None of them should reach an optical input anyway -- optical
#     lacks the bandwidth, and backlog.md already says reject `bsid > 10`.
#   * **DTS (Coherent Acoustics)** is the genuinely open question. The original filings are
#     mid-1990s so the core is likely expired, and backlog.md's "patent-encumbered and awkward to
#     ship" note may be stale for plain DTS as distinct from DTS-HD. ffmpeg carries a native
#     decoder. **Defaulted to REJECT and left for the owner**, because guessing wrong in the
#     permissive direction is the expensive mistake and flipping one line is the cheap one.
#
# ## AND THE SAFETY RULE, WHICH IS NOT NEGOTIABLE
#
# Anything not DECODE must be **muted**, never handed to a PCM path. A raw burst interpreted as
# linear PCM is full-scale white noise -- the loudest sound this appliance can make, into a
# corrected room, at a volume the listener set for dialogue (linux/antinode-spdif.sh). So UNKNOWN
# is a rejection and not a fallback: a type nobody has considered gets silence.

class Disposition:
    DECODE = "decode"     # hand the payload to libavcodec
    SILENT = "silent"     # valid framing, no payload: NULL and PAUSE. Not a fault
    REJECT = "reject"     # recognised, deliberately not decoded -> mute
    UNKNOWN = "unknown"   # not recognised -> mute. The fail-safe default


#: Flip to True to decode DTS. See the note above; this is the owner's call, not the code's.
DECODE_DTS = False

_POLICY = {
    DataType.NULL:         Disposition.SILENT,
    DataType.PAUSE:        Disposition.SILENT,

    DataType.AC3:          Disposition.DECODE,   # expired patents; what the TV actually sends
    DataType.MPEG1_L1:     Disposition.DECODE,   # expired
    DataType.MPEG1_L2:     Disposition.DECODE,   # expired
    DataType.MPEG2_L1_LSF: Disposition.DECODE,   # expired
    DataType.MPEG2_L2_LSF: Disposition.DECODE,   # expired
    DataType.MPEG2_L3_LSF: Disposition.DECODE,   # expired

    DataType.MPEG2_EXT:    Disposition.REJECT,   # multichannel MPEG-2; unclear, and never seen here
    DataType.MPEG2_AAC:    Disposition.REJECT,   # pools still active
    DataType.ATRAC:        Disposition.REJECT,   # Sony; obscure, unassessed
    DataType.ATRAC3:       Disposition.REJECT,
    DataType.EAC3:         Disposition.REJECT,   # live patents, and cannot fit down optical
    DataType.DTS_HD:       Disposition.REJECT,   # live patents
    DataType.WMAPRO:       Disposition.REJECT,   # Microsoft
    DataType.MAT:          Disposition.REJECT,   # Dolby TrueHD; live patents
}


def disposition(data_type: int) -> str:
    """What to do with a burst of this type. UNKNOWN for anything not in the table."""
    t = data_type & 0xFF
    if t in (DataType.DTS1, DataType.DTS2, DataType.DTS3):
        return Disposition.DECODE if DECODE_DTS else Disposition.REJECT
    return _POLICY.get(t, Disposition.UNKNOWN)


def decodable_types() -> tuple:
    """The types this build will decode, for logging what a front end may usefully carry."""
    return tuple(sorted(t for t in list(_POLICY) + [DataType.DTS1, DataType.DTS2, DataType.DTS3]
                        if disposition(t) == Disposition.DECODE))


# ---- CRC ---------------------------------------------------------------------------------------

def _crc16_table() -> list:
    """CRC-16 with polynomial 0x8005, MSB-first, no reflection -- ffmpeg's `AV_CRC_16_ANSI`."""
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x8005) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        table.append(crc)
    return table


_CRC_TABLE = _crc16_table()


def crc16_ansi(data: bytes, crc: int = 0) -> int:
    """CRC-16/ANSI (a.k.a. BUYPASS): poly 0x8005, init 0, no reflection, no final xor.

    Proven against the published check value in `tests/test_spdif.py` -- `b"123456789"` gives
    0xFEE8 -- so a failure here is this function, not the caller's byte range.
    """
    for byte in data:
        crc = ((crc << 8) ^ _CRC_TABLE[((crc >> 8) ^ byte) & 0xFF]) & 0xFFFF
    return crc


def ac3_crc_ok(frame: bytes) -> bool | None:
    """Whether an unswapped AC-3 frame passes its own CRC. `None` when it cannot be judged.

    ffmpeg's `ac3dec.c` runs `av_crc(AV_CRC_16_ANSI, 0, buf + 2, frame_size - 2)` and treats a
    non-zero result as a mismatch, i.e. the CRC covers everything from just after the syncword to
    the end of the frame and the stored check bytes make the running remainder come out zero.

    **Transcribed, not validated.** There is no AC-3 encoder on the development machine and no
    captured stream yet, so this range has never been run against a frame known to be good. The
    primitive it uses IS proven (see `crc16_ansi`). Validating this is part of the first real
    capture -- if the gate test reports every burst failing CRC while the sync rate is a clean
    31.25/s, suspect this function before suspecting the hardware.

    Returns None rather than False for a frame too short to judge, so "could not check" never
    counts as "corrupt" -- the distinction this project keeps having to relearn (AGENTS.md
    section 3: "said nothing" and "said things, none usable" are different answers).
    """
    if len(frame) < 8 or int.from_bytes(frame[:2], "big") != AC3_SYNCWORD:
        return None
    return crc16_ansi(frame[2:]) == 0


def swap16(data: bytes) -> bytes:
    """Swap every 16-bit word. An odd trailing byte is passed through rather than dropped."""
    n = len(data) & ~1
    out = bytearray(data)
    out[0:n:2], out[1:n:2] = data[1:n:2], data[0:n:2]
    return bytes(out)


# ---- bursts ------------------------------------------------------------------------------------

@dataclass
class Burst:
    """One IEC 61937 burst, located in the stream it came from."""

    data_type: int                 # Pc & 0xFF
    pc: int                        # the whole Pc word: flags and bitstream number live in the top
    payload_bits: int              # Pd, already corrected for the E-AC-3 shift
    payload: bytes                 # unswapped, so an AC-3 frame starts 0x0B77
    offset: int                    # byte position of Pa within the stream fed to the scanner
    truncated: bool = False        # the stream ended before the payload did

    @property
    def name(self) -> str:
        return type_name(self.data_type)

    @property
    def is_silent(self) -> bool:
        """Valid framing carrying no codec data. Not a fault -- see `DataType`."""
        return (self.data_type & 0xFF) in DataType.SILENT

    @property
    def disposition(self) -> str:
        """DECODE / SILENT / REJECT / UNKNOWN -- see the policy table above."""
        return disposition(self.data_type)

    @property
    def decodable(self) -> bool:
        """True only for DECODE. Everything else -- including UNKNOWN -- must be muted, never
        passed to a PCM path: a raw burst read as linear PCM is full-scale noise."""
        return self.disposition == Disposition.DECODE

    @property
    def error_flag(self) -> bool:
        """Pc bit 7: the source saying this burst is already damaged.

        From the IEC 61937 Pc layout (data type in bits 0-4, dependent info 5-6, error flag 7,
        bitstream number 13-15), NOT from ffmpeg -- its demuxer ignores this bit entirely, so it is
        the one field here with no reference implementation behind it. Counted, never acted on.
        """
        return bool(self.pc & 0x80)


def _payload_bits(data_type: int, pd: int) -> int:
    """`Pd` is in bits for everything except E-AC-3, where ffmpeg shifts it left by 3."""
    return pd << 3 if (data_type & 0xFF) == DataType.EAC3 else pd


def find_bursts(buf: bytes, start: int = 0):
    """Yield every `Burst` in `buf`. A whole-buffer scan; `BurstScanner` is the streaming form.

    Payloads are unswapped on the way out, so callers see codec framing rather than wire order.
    """
    pos = buf.find(WIRE_SYNC, start)
    while pos != -1:
        head = pos + BURST_HEADER_BYTES
        if head > len(buf):
            return
        pc = int.from_bytes(buf[pos + 4:pos + 6], "little")
        pd = int.from_bytes(buf[pos + 6:pos + 8], "little")
        bits = _payload_bits(pc, pd)
        # Round up to a whole 16-bit word, exactly as ffmpeg's FFALIGN(pkt_size_bits, 16) >> 3.
        nbytes = ((bits + 15) // 16) * 2
        raw = buf[head:head + nbytes]
        yield Burst(data_type=pc & 0xFF, pc=pc, payload_bits=bits,
                    payload=swap16(raw), offset=pos, truncated=len(raw) < nbytes)
        pos = buf.find(WIRE_SYNC, head)


class BurstScanner:
    """`find_bursts` for a stream arriving in chunks, which is every real capture.

    Holds back a tail so a preamble or a payload split across a chunk boundary is not lost -- the
    failure that would otherwise show up as a sync rate slightly below 31.25/s and be misread as
    the hardware dropping frames.
    """

    def __init__(self) -> None:
        self._buf = b""
        #: Bytes consumed and discarded, so `Burst.offset` stays absolute over the whole stream.
        self._base = 0

    def feed(self, chunk: bytes) -> list:
        """Add bytes; return the bursts that are now complete."""
        self._buf += chunk
        out = []
        cut = 0
        for burst in find_bursts(self._buf):
            if burst.truncated:
                break              # keep it buffered; it will complete on a later chunk
            burst.offset += self._base
            out.append(burst)
            cut = (burst.offset - self._base) + BURST_HEADER_BYTES + len(burst.payload)
        if cut:
            self._buf = self._buf[cut:]
            self._base += cut
        # A partial preamble can only be 3 bytes long, but a partial PAYLOAD can be nearly a whole
        # period. Cap the retained buffer so a stream of pure noise cannot grow it without bound.
        elif len(self._buf) > 4 * AC3_PERIOD_BYTES:
            keep = len(WIRE_SYNC) - 1
            self._base += len(self._buf) - keep
            self._buf = self._buf[-keep:]
        return out


# ---- the gate test -----------------------------------------------------------------------------

@dataclass
class GateStats:
    """The measurement `backlog.md` defines as the front-end decision, and nothing more.

    Counters are monotonic so a caller can sample them on a slow tick and take deltas, which is how
    every other counter in this appliance is read (CLAUDE.md, "A throttled report is not the event
    rate"). Rate is NOT computed here: this object does not know what a second is, and a rate
    derived from a wall clock inside a parser is how you get a number that silently measures the
    reader's scheduling instead of the stream.
    """

    bursts: int = 0
    by_type: dict = field(default_factory=dict)
    crc_ok: int = 0
    crc_fail: int = 0
    crc_unknown: int = 0
    error_flags: int = 0
    silent_bursts: int = 0
    #: Gaps between consecutive preambles that were not the expected period. A clean AC-3 stream
    #: has every gap equal to AC3_PERIOD_BYTES; anything else is a lost burst or a false sync.
    irregular_gaps: int = 0
    last_offset: int | None = None

    def add(self, burst: Burst) -> None:
        self.bursts += 1
        self.by_type[burst.name] = self.by_type.get(burst.name, 0) + 1
        if burst.error_flag:
            self.error_flags += 1
        if burst.is_silent:
            self.silent_bursts += 1
        if self.last_offset is not None:
            gap = burst.offset - self.last_offset
            if gap != AC3_PERIOD_BYTES:
                self.irregular_gaps += 1
        self.last_offset = burst.offset
        if (burst.data_type & 0xFF) == DataType.AC3 and not burst.truncated:
            ok = ac3_crc_ok(burst.payload)
            if ok is None:
                self.crc_unknown += 1
            elif ok:
                self.crc_ok += 1
            else:
                self.crc_fail += 1

    def summary(self, seconds: float | None = None) -> str:
        parts = [f"{self.bursts} bursts"]
        if seconds:
            parts.append(f"{self.bursts / seconds:.2f}/s (expect {48000 / AC3_FRAME_SAMPLES:.2f})")
        if self.by_type:
            parts.append("types " + ", ".join(f"{k}={v}" for k, v in sorted(self.by_type.items())))
        parts.append(f"crc ok={self.crc_ok} fail={self.crc_fail} unknown={self.crc_unknown}")
        if self.error_flags:
            parts.append(f"error-flagged {self.error_flags}")
        if self.silent_bursts:
            parts.append(f"null/pause {self.silent_bursts}")
        if self.irregular_gaps:
            parts.append(f"irregular gaps {self.irregular_gaps}")
        return "; ".join(parts)


def build_burst(data_type: int, payload: bytes, period: int = AC3_PERIOD_BYTES,
                pc_flags: int = 0) -> bytes:
    """One burst as it would appear on the wire, padded to `period`. For tests and for a synthetic
    source, so the parser can be exercised with no hardware at all.

    Takes an UNSWAPPED payload (codec order) and swaps it, which is the direction a real encoder
    writes -- so a round trip through `find_bursts` returns exactly what was passed in.
    """
    bits = len(payload) * 8
    pd = bits >> 3 if (data_type & 0xFF) == DataType.EAC3 else bits
    head = (PA.to_bytes(2, "little") + PB.to_bytes(2, "little")
            + ((pc_flags | (data_type & 0xFF)) & 0xFFFF).to_bytes(2, "little")
            + pd.to_bytes(2, "little"))
    body = swap16(payload)
    out = head + body
    if period and len(out) < period:
        out += b"\x00" * (period - len(out))
    return out
