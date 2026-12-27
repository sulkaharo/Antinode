"""Guards on the IEC 61937 burst parser, written before any hardware exists.

Each of these is a fault that `docs/backlog.md` predicts by name, and each is cheap to get wrong in
a way that still *looks* like it works -- which is why they are written now rather than after the
first capture. A parser that mistakes `Pd` for a byte count still finds every preamble and still
reports a plausible sync rate; it just hands a decoder an eighth of a frame.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import spdif


def _ac3_frame(nbytes: int = 384, fill: int = 0xA5) -> bytes:
    """A frame shaped like AC-3 with a CRC that closes to zero, for exercising the plumbing.

    NOT a real AC-3 frame -- the bit fields are filler. It exists to test the parser's byte
    handling, and the CRC closes because a non-reflected CRC-16 with no final xor has the property
    that `crc(body || crc_be(body)) == 0`. See `spdif.ac3_crc_ok`: the RANGE is transcribed from
    ffmpeg and still unvalidated against a real stream, and no test here can change that.
    """
    body = spdif.AC3_SYNCWORD.to_bytes(2, "big") + bytes([fill]) * (nbytes - 4)
    return body + spdif.crc16_ansi(body[2:]).to_bytes(2, "big")


def test_the_crc_primitive_matches_the_published_check_value():
    """CRC-16/BUYPASS (poly 0x8005, init 0, no reflection) over b"123456789" is 0xFEE8.

    The one thing in this module that can be proven without hardware or a captured stream. If the
    gate test ever reports every burst failing CRC, this passing narrows it to the byte RANGE in
    `ac3_crc_ok` rather than the arithmetic.
    """
    assert spdif.crc16_ansi(b"123456789") == 0xFEE8


def test_pd_is_a_length_in_bits_and_not_in_bytes():
    """The error that yields an eighth of a frame and a parser that resyncs forever.

    ffmpeg's `spdif_get_pkt_size_bits` returns the raw code for AC-3, and
    `FFALIGN(pkt_size_bits, 16) >> 3` turns it into bytes -- so a burst declaring a 384-byte
    payload carries `Pd = 3072`.
    """
    payload = _ac3_frame(384)
    wire = spdif.build_burst(spdif.DataType.AC3, payload)
    assert int.from_bytes(wire[6:8], "little") == 384 * 8, "Pd must be written in bits"
    got = list(spdif.find_bursts(wire))
    assert len(got) == 1
    assert got[0].payload_bits == 3072
    assert len(got[0].payload) == 384, "a byte-count reading would give 48"


def test_eac3_is_the_one_type_whose_length_is_shifted():
    """`spdif_get_pkt_size_bits` special-cases E-AC-3 as `code << 3`; everything else is raw."""
    payload = bytes(512)
    wire = spdif.build_burst(spdif.DataType.EAC3, payload)
    assert int.from_bytes(wire[6:8], "little") == 512, "E-AC-3 Pd is a byte count"
    burst = next(spdif.find_bursts(wire))
    assert burst.payload_bits == 512 * 8
    assert len(burst.payload) == 512


def test_the_payload_is_byte_swapped_relative_to_the_wire():
    """0x770B on the wire, 0x0B77 to a decoder -- the case backlog.md warns about by name."""
    payload = _ac3_frame(64)
    wire = spdif.build_burst(spdif.DataType.AC3, payload)
    body = wire[spdif.BURST_HEADER_BYTES:spdif.BURST_HEADER_BYTES + 2]
    assert body == b"\x77\x0b", "the wire carries the swapped syncword"
    burst = next(spdif.find_bursts(wire))
    assert burst.payload[:2] == b"\x0b\x77", "the parser must hand on codec byte order"
    assert spdif.ac3_crc_ok(burst.payload) is True


def test_the_preamble_is_scanned_for_in_wire_order():
    """Pa is 0xF872 but a captured little-endian stream carries `72 F8`.

    Searching for the words in the order they are WRITTEN in the standard finds nothing at all in a
    real capture, which presents as "the hardware is dead" rather than as a parser bug.
    """
    assert spdif.WIRE_SYNC == b"\x72\xf8\x1f\x4e"
    wire = spdif.build_burst(spdif.DataType.AC3, _ac3_frame(64))
    assert wire[:4] == spdif.WIRE_SYNC


def test_null_and_pause_are_silence_with_a_clock_and_not_lock_loss():
    """The TV emits these for menus and gaps. Treating them as an error drops the stream."""
    for dt in (spdif.DataType.NULL, spdif.DataType.PAUSE):
        burst = next(spdif.find_bursts(spdif.build_burst(dt, b"")))
        assert burst.is_silent, f"{burst.name} must not read as a fault"
        assert burst.data_type == dt


def test_a_burst_split_across_chunk_boundaries_is_not_lost():
    """A real capture arrives in periods, not in whole bursts.

    Losing the straddling burst would show up as a sync rate a little under 31.25/s -- readable as
    the hardware dropping frames, which is the wrong thing to go and investigate.
    """
    stream = b"".join(spdif.build_burst(spdif.DataType.AC3, _ac3_frame(384)) for _ in range(4))
    whole = list(spdif.find_bursts(stream))
    assert len(whole) == 4

    scanner = spdif.BurstScanner()
    got = []
    step = 1000                       # deliberately not a divisor of the 6144-byte period
    for i in range(0, len(stream), step):
        got.extend(scanner.feed(stream[i:i + step]))
    assert len(got) == 4, "a burst straddling a chunk boundary was dropped"
    assert [b.offset for b in got] == [b.offset for b in whole], "offsets must stay absolute"


def test_a_clean_stream_has_no_irregular_gaps_and_a_lost_burst_shows_up():
    """The gap check is what separates "found sync words" from "the stream is intact"."""
    good = b"".join(spdif.build_burst(spdif.DataType.AC3, _ac3_frame(384)) for _ in range(5))
    stats = spdif.GateStats()
    for burst in spdif.find_bursts(good):
        stats.add(burst)
    assert stats.bursts == 5
    assert stats.crc_ok == 5 and stats.crc_fail == 0
    assert stats.irregular_gaps == 0, "a synthetic stream is exactly one period apart"

    # Lose ONE burst the way a bit error does: the bytes stay, the preamble stops matching, so the
    # preambles either side end up two periods apart. Deleting the period instead would just close
    # the gap and prove nothing -- which is how this test was first written, and it passed.
    p = spdif.AC3_PERIOD_BYTES
    damaged = bytearray(good)
    damaged[2 * p:2 * p + 4] = b"\x00\x00\x00\x00"
    damaged = bytes(damaged)
    stats2 = spdif.GateStats()
    for burst in spdif.find_bursts(damaged):
        stats2.add(burst)
    assert stats2.bursts == 4
    assert stats2.irregular_gaps == 1, "a missing burst must be visible as a gap, not as a count"


def test_a_payload_that_cannot_be_judged_is_unknown_rather_than_corrupt():
    """"Said nothing" and "said something unusable" are different answers (AGENTS.md section 3).

    Counting an unjudgeable frame as a CRC failure would make the gate test report a broken link
    for a stream that is merely truncated at the buffer edge.
    """
    assert spdif.ac3_crc_ok(b"\x0b\x77") is None, "too short to judge"
    assert spdif.ac3_crc_ok(b"\xde\xad" + bytes(64)) is None, "not an AC-3 syncword"
    bad = bytearray(_ac3_frame(128))
    bad[-1] ^= 0xFF
    assert spdif.ac3_crc_ok(bytes(bad)) is False, "a real corruption must read as False"


def test_the_error_flag_in_pc_is_surfaced():
    """Pc bit 7 is the source saying the burst is already damaged. Worth counting separately."""
    wire = spdif.build_burst(spdif.DataType.AC3, _ac3_frame(64), pc_flags=0x80)
    burst = next(spdif.find_bursts(wire))
    assert burst.error_flag is True
    stats = spdif.GateStats()
    stats.add(burst)
    assert stats.error_flags == 1


def test_the_scanner_does_not_grow_without_bound_on_noise():
    """A permanently-lit source that never syncs must not become a memory leak."""
    scanner = spdif.BurstScanner()
    for _ in range(40):
        scanner.feed(b"\x00" * 4096)
    assert len(scanner._buf) <= 4 * spdif.AC3_PERIOD_BYTES


def test_the_gate_rate_comes_from_the_stream_and_not_from_the_wall_clock():
    """Written because the first version of `verdict` divided by elapsed time.

    Replaying a 5-second synthetic capture off an SSD, it reported **20629 bursts/s** and FAILed a
    stream that was byte-for-byte perfect. The arithmetic was right and the question was wrong: the
    gate asks whether there is one burst per 6144-byte period, which is a property of the stream and
    reads identically from a file, a pipe or a live card.
    """
    from corrector import spdifgate

    stream = b"".join(spdif.build_burst(spdif.DataType.AC3, _ac3_frame(384))
                      for _ in range(int(5 * 31.25)))
    stats = spdif.GateStats()
    for burst in spdif.find_bursts(stream):
        stats.add(burst)

    # The same bytes, "read" in wildly different wall-clock times, must give the same verdict.
    for elapsed in (0.01, 5.0, 60.0):
        ok, reasons = spdifgate.verdict(stats, elapsed, len(stream))
        assert ok, f"elapsed={elapsed}: {reasons}"
        assert any("31.25/s of stream" in r for r in reasons), reasons
    assert abs(spdifgate.stream_seconds(len(stream)) - 5.0) < 0.01


def test_the_gate_fails_a_stream_whose_period_is_wrong():
    """A front end that resamples still produces sync words -- at the wrong spacing.

    This is the failure `backlog.md` says would kill the cheap USB option, so the gate has to catch
    it rather than counting preambles and declaring success.
    """
    from corrector import spdifgate

    # Half the period: twice as many bursts per second of audio as a real AC-3 stream.
    stream = b"".join(spdif.build_burst(spdif.DataType.AC3, _ac3_frame(384),
                                        period=spdif.AC3_PERIOD_BYTES // 2)
                      for _ in range(100))
    stats = spdif.GateStats()
    for burst in spdif.find_bursts(stream):
        stats.add(burst)
    ok, reasons = spdifgate.verdict(stats, 5.0, len(stream))
    assert not ok, reasons
    assert any("off the expected" in r for r in reasons), reasons


def test_the_gate_refuses_a_plug_device():
    """`plughw:` converts, and converting a bitstream destroys it while everything reports success.

    Refusing is better than measuring: the run would produce a confident FAIL and send someone to
    look at the hardware.
    """
    import pytest

    from corrector import spdifgate

    with pytest.raises(ValueError, match="plug layer converts"):
        next(spdifgate.arecord_source("plughw:2,0"))


# ---- the disposition policy -------------------------------------------------------------------
#
# The policy table is the owner's declared licensing decision. These guards are not about which
# answer is right -- that is not the code's call -- but about the two ways the MECHANISM can fail
# silently: a type nobody considered defaulting to permissive, and the table drifting out of step
# with the enum it is keyed on.

def test_an_unconsidered_type_is_rejected_not_decoded():
    """The fail-safe direction. A type absent from the table must never be decodable.

    Getting this backwards is the expensive mistake in both directions at once: a licensing
    exposure, and a raw burst handed to a PCM path, which is full-scale white noise into a
    corrected room at a volume set for dialogue.
    """
    assert spdif.disposition(0x1E) == spdif.Disposition.UNKNOWN
    assert not spdif.Burst(data_type=0x1E, pc=0x1E, payload_bits=0,
                           payload=b"", offset=0).decodable


def test_live_patent_types_are_rejected():
    for t in (spdif.DataType.EAC3, spdif.DataType.MAT,
              spdif.DataType.DTS_HD, spdif.DataType.WMAPRO):
        assert spdif.disposition(t) == spdif.Disposition.REJECT, spdif.type_name(t)


def test_ac3_decodes_because_it_is_the_one_the_tv_sends():
    assert spdif.disposition(spdif.DataType.AC3) == spdif.Disposition.DECODE
    assert spdif.DataType.AC3 in spdif.decodable_types()


def test_silence_is_not_a_fault_and_is_not_decodable():
    """NULL and PAUSE are valid framing with no payload -- backlog.md's recorded trap. They must be
    neither an error nor something handed to a decoder."""
    for t in (spdif.DataType.NULL, spdif.DataType.PAUSE):
        assert spdif.disposition(t) == spdif.Disposition.SILENT
        burst = spdif.Burst(data_type=t, pc=t, payload_bits=0, payload=b"", offset=0)
        assert burst.is_silent and not burst.decodable


def test_dts_follows_the_declared_flag_both_ways():
    """DTS is the open question, so the flag has to actually work in both directions -- a switch
    that only reads one way is worse than no switch."""
    was = spdif.DECODE_DTS
    try:
        for flag, expected in ((False, spdif.Disposition.REJECT),
                               (True, spdif.Disposition.DECODE)):
            spdif.DECODE_DTS = flag
            for t in (spdif.DataType.DTS1, spdif.DataType.DTS2, spdif.DataType.DTS3):
                assert spdif.disposition(t) == expected, (flag, spdif.type_name(t))
    finally:
        spdif.DECODE_DTS = was


def test_every_named_type_has_an_explicit_disposition():
    """Drift guard. Adding a name to `DataType` without a policy entry would make it UNKNOWN --
    safe, but silently unconsidered, which is how a table stops being a decision."""
    named = {v for k, v in vars(spdif.DataType).items()
             if isinstance(v, int) and not k.startswith("_")}
    unconsidered = {spdif.type_name(t) for t in named
                    if spdif.disposition(t) == spdif.Disposition.UNKNOWN}
    assert not unconsidered, f"named but no policy entry: {sorted(unconsidered)}"
