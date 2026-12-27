"""Run the gate test that decides the TOSLINK front end.

`docs/backlog.md` states it in one line, and records that it has never been run:

    count 0xF872 / 0x4E1F sync words for ten minutes, expect 31.25/s and zero CRC failures

The thing being tested is NOT the parser -- `tests/test_spdif.py` covers that with synthetic
streams. It is the FRONT END: whether a given capture path delivers IEC 61937 bursts intact, or
whether it mutes, resamples or otherwise mangles non-audio data on the way. `backlog.md` names that
as the one thing that could kill the cheap USB option: *"The one thing that kills it is device
firmware muting or resampling non-audio data. That is a test, not a research project."*

**`hw:`, never `plughw:`.** This is the trap the test exists to avoid falling into by accident.
ALSA's plug layer will happily rate-convert and reformat, and doing that to a bitstream turns
every burst into noise while every component reports success -- the exact failure shape this
project keeps meeting (AGENTS.md section 3). `arecord_source` refuses a `plughw:` device rather
than producing a confident wrong answer.

Read-only, and it writes nothing to disk: the appliance's root is an SD card and this may run for
ten minutes (CLAUDE.md, "Never write to disk from a real-time or input path"). Progress goes to
stdout on a ten-second tick, which is the same cadence `antinode-tee` reports on and for the same
reason -- a per-event line from a loop reading audio is an instrument that becomes the fault.
"""
from __future__ import annotations

import subprocess
import sys
import time

from .spdif import AC3_FRAME_SAMPLES, BurstScanner, GateStats

#: What a healthy 48 kHz AC-3 stream delivers. 48000 / 1536.
EXPECTED_RATE = 48000 / AC3_FRAME_SAMPLES

#: How far off that rate the measured value may sit and still pass. Wide on purpose: the clock is
#: the TV's, the window is wall-clock, and the question here is "is the bitstream intact", not
#: "what is the TV's exact rate". A front end that mangles data misses by a mile, not by a percent.
RATE_TOLERANCE = 0.02

CHUNK = 16384


def arecord_source(device: str, rate: int = 48000, channels: int = 2):
    """Bytes from an ALSA capture, as a generator. Raises rather than guessing.

    S16_LE two-channel is not a choice about content -- it is the frame S/PDIF puts on the wire,
    and the burst payload lives in it whatever the payload actually is.
    """
    if device.startswith("plug"):
        raise ValueError(
            f"refusing {device!r}: the plug layer converts, and converting a bitstream destroys "
            "it silently. Use the hw: device directly.")
    cmd = ["arecord", "-D", device, "-f", "S16_LE", "-r", str(rate),
           "-c", str(channels), "-t", "raw", "-q"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            chunk = proc.stdout.read(CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        proc.kill()
        err = (proc.stderr.read() or b"").decode(errors="replace").strip()
        if err:
            print(f"arecord: {err}", file=sys.stderr)


def file_source(path: str):
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                return
            yield chunk


def stdin_source():
    while True:
        chunk = sys.stdin.buffer.read(CHUNK)
        if not chunk:
            return
        yield chunk


def run(source, seconds: float | None = None, tick: float = 10.0,
        out=sys.stdout) -> tuple[GateStats, float, int]:
    """Feed `source` into a scanner until it ends or `seconds` elapse.

    Returns (stats, wall_clock_elapsed, bytes_read). The byte count is not bookkeeping: the rate
    that decides the gate is derived from it, not from the clock -- see `verdict`.
    """
    scanner, stats = BurstScanner(), GateStats()
    start = last = time.monotonic()
    last_count = 0
    total = 0
    for chunk in source:
        total += len(chunk)
        for burst in scanner.feed(chunk):
            stats.add(burst)
        now = time.monotonic()
        if now - last >= tick:
            span, got = now - last, stats.bursts - last_count
            print(f"[{now - start:6.0f}s] {got:5d} bursts in {span:.1f}s "
                  f"({got / span:6.2f}/s)  crc fail={stats.crc_fail} "
                  f"types={stats.by_type or '{}'}", file=out, flush=True)
            last, last_count = now, stats.bursts
        if seconds is not None and now - start >= seconds:
            break
    return stats, time.monotonic() - start, total


def stream_seconds(total_bytes: int, rate: int = 48000, channels: int = 2) -> float:
    """How much AUDIO those bytes are, which is a property of the format and not of the clock."""
    return total_bytes / float(rate * channels * 2)


def verdict(stats: GateStats, elapsed: float, total_bytes: int) -> tuple[bool, list]:
    """PASS/FAIL plus the reasons, each naming the number it is about.

    **The rate is derived from the BYTE COUNT, not from the wall clock.** The first version of this
    divided by elapsed time and reported 20629/s for a file replayed off an SSD -- correct
    arithmetic, meaningless question. What the gate actually asks is whether there is one burst per
    6144-byte period, and that is a property of the stream that reads the same from a file, a pipe
    or a live card. The clock still has a job, but a different one: for a live capture, wall-clock
    time and stream time should match, and a gap between them means the reader is not keeping up.
    """
    reasons = []
    ok = True
    ac3 = stats.by_type.get("AC3", 0)
    if not stats.bursts:
        return False, ["no IEC 61937 bursts at all -- no sync words found in the whole window"]
    secs = stream_seconds(total_bytes)
    if not ac3:
        ok = False
        reasons.append(f"no AC-3 bursts (saw {stats.by_type}); is the TV set to Bitstream/Dolby "
                       "rather than PCM?")
    if ac3 and secs > 0:
        rate = ac3 / secs
        off = abs(rate - EXPECTED_RATE) / EXPECTED_RATE
        if off > RATE_TOLERANCE:
            ok = False
            reasons.append(f"AC-3 burst rate {rate:.2f}/s of stream is {off * 100:.1f}% off the "
                           f"expected {EXPECTED_RATE:.2f}/s")
        else:
            reasons.append(f"AC-3 burst rate {rate:.2f}/s of stream against {EXPECTED_RATE:.2f}/s "
                           f"expected, over {secs:.1f}s of audio")
    if stats.crc_fail:
        ok = False
        reasons.append(f"{stats.crc_fail} CRC failures of {stats.crc_ok + stats.crc_fail} judged "
                       "-- but check ac3_crc_ok's byte range before blaming the hardware, it has "
                       "never been validated against a real frame")
    else:
        reasons.append(f"{stats.crc_ok} CRC passes, 0 failures")
    if stats.irregular_gaps:
        ok = False
        reasons.append(f"{stats.irregular_gaps} irregular gaps between preambles -- bursts are "
                       "being lost or falsely detected")
    if stats.error_flags:
        reasons.append(f"{stats.error_flags} bursts arrived with Pc's error flag already set "
                       "(the source's own complaint, not ours)")
    if stats.silent_bursts:
        reasons.append(f"{stats.silent_bursts} null/pause bursts -- normal, silence with a clock")
    # Only meaningful live: a file is read as fast as the disk allows and the two never match.
    if elapsed > 2.0 and secs > 0 and secs / elapsed < 0.95 and secs < elapsed:
        reasons.append(f"read {secs:.1f}s of audio in {elapsed:.1f}s of wall clock -- the capture "
                       "is not keeping up, which is a different fault from a mangled bitstream")
    return ok, reasons


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="IEC 61937 sync-word gate test")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--device", help="ALSA capture, e.g. hw:2,0 (never plughw:)")
    src.add_argument("--file", help="a raw S16_LE capture to replay")
    src.add_argument("--stdin", action="store_true", help="read raw bytes from stdin")
    ap.add_argument("--seconds", type=float, default=600.0,
                    help="window length; the gate in backlog.md is 600 (ten minutes)")
    ap.add_argument("--tick", type=float, default=10.0, help="progress interval")
    args = ap.parse_args(argv)

    if args.device:
        source = arecord_source(args.device)
        where = args.device
    elif args.file:
        source, where = file_source(args.file), args.file
    else:
        source, where = stdin_source(), "stdin"

    print(f"gate test on {where}, up to {args.seconds:.0f}s", flush=True)
    try:
        stats, elapsed, total = run(source, seconds=args.seconds, tick=args.tick)
    except KeyboardInterrupt:
        print("\ninterrupted", flush=True)
        return 2
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    ok, reasons = verdict(stats, elapsed, total)
    print(f"\n{stats.summary(stream_seconds(total))}")
    print(f"\n{'PASS' if ok else 'FAIL'} after {elapsed:.1f}s")
    for r in reasons:
        print(f"  - {r}")
    if ok:
        print("\nThis front end delivers IEC 61937 intact.")
    return 0 if ok else 1
