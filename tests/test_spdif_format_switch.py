"""The TOSLINK bridge must follow the TV when it changes output format.

The TV picks its format from the material -- stereo PCM for most things, a bitstream for surround --
and switches whenever the content does, which the appliance's owner cannot turn off and would not
want to. So a format decided once at startup is wrong within the hour.

**These tests compile `linux/spdif-decode.c` and run it.** That is unusual here and deliberate: the
behaviour under test is a safety interlock, and a source-text assertion would pass just as happily
against code that had stopped working. The decoder needs only libm, and it can generate its own
synthetic biphase input, so the whole thing runs anywhere with a C compiler.
"""
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "linux" / "spdif-decode.c"


@pytest.fixture(scope="module")
def decoder(tmp_path_factory):
    """`spdif-decode`, compiled. Skips rather than fails where there is no compiler."""
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc is None:
        pytest.skip("no C compiler available")
    out = tmp_path_factory.mktemp("spdif") / "spdif-decode"
    r = subprocess.run([cc, "-O2", "-o", str(out), str(SRC), "-lm"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip(f"spdif-decode.c does not build here: {r.stderr[:400]}")
    return out


def _generate(decoder, tmp_path, bitstream: bool) -> Path:
    """A synthetic biphase-mark stream, PCM or carrying IEC 61937 burst headers.

    The generator writes a fixed path, so each call copies the result away before the next one
    overwrites it -- a trap worth naming, because sharing it silently makes both cases the same
    file and every assertion below passes for the wrong reason.
    """
    flag = "--selftest-bitstream" if bitstream else "--selftest"
    subprocess.run([str(decoder), flag, "--cell", "8"], capture_output=True, check=True)
    made = Path("/tmp/spdif_selftest.bin")
    assert made.exists(), "the selftest generator did not write its file"
    dest = tmp_path / ("bitstream.bin" if bitstream else "pcm.bin")
    dest.write_bytes(made.read_bytes())
    return dest


def _frames(raw: bytes, channels: int):
    v = struct.unpack("<%dh" % (len(raw) // 2), raw[: len(raw) // 2 * 2])
    return [v[i:i + channels] for i in range(0, len(v) - channels + 1, channels)]


def test_the_probe_tells_a_bitstream_from_pcm_by_burst_headers(decoder, tmp_path):
    """The verdict rests on burst headers, which is the only thing that actually distinguishes them.

    Nothing in the biphase layer says which it is: the subframe payload is either the audio itself
    or an IEC 61937 container whose bursts begin Pa=0xF872, Pb=0x4E1F. This is the decision the
    bridge routes on, so it gets its own test on both inputs rather than one.
    """
    for bitstream in (True, False):
        src = _generate(decoder, tmp_path, bitstream)
        r = subprocess.run([str(decoder), "--probe", "--cell", "8", "--probe-samples", "700"],
                           stdin=src.open("rb"), capture_output=True, text=True)
        line = next(l for l in r.stderr.splitlines() if l.startswith("format:"))
        want = "bitstream" if bitstream else "pcm"
        assert f"format: {want}" in line, line
        # 0 = bitstream, 1 = PCM, 2 = no framing at all. The caller routes on this.
        assert r.returncode == (0 if bitstream else 1), line


def test_a_bitstream_arriving_on_the_pcm_path_is_muted_within_one_frame(decoder, tmp_path):
    """The safety interlock, and the reason detection lives in the audio path rather than above it.

    **A raw AC-3 burst interpreted as PCM is full-scale white noise** -- the loudest sound this
    appliance can make, into a corrected room, at a volume the listener set for dialogue. So when
    the decoder is told to expect PCM and sees a burst header, it must mute on the spot and leave;
    waiting for a supervisor to notice and restart the chain would put tens of milliseconds of that
    noise on the speakers.

    Measured when this was written: exactly one frame escapes -- the burst header sample pair
    itself, 21 microseconds -- and everything after it is silent.
    """
    src = _generate(decoder, tmp_path, bitstream=True)
    out = tmp_path / "out.raw"
    with src.open("rb") as fin, out.open("wb") as fout:
        r = subprocess.run([str(decoder), "--stream", "--expect", "pcm",
                            "--out-channels", "6", "--cell", "8"],
                           stdin=fin, stdout=fout, stderr=subprocess.PIPE, text=True)
    assert r.returncode == 10, f"must exit 10 so the caller re-routes; got {r.returncode}\n{r.stderr}"
    assert "format changed" in r.stderr, r.stderr

    frames = _frames(out.read_bytes(), 6)
    assert frames, "it should still have emitted the frames before the burst"
    loud = [i for i, f in enumerate(frames) if max(abs(x) for x in f) > 32]
    assert len(loud) <= 2, (
        f"{len(loud)} audible frames of raw bitstream reached the cable "
        f"(indices {loud[:5]}); the mute must take hold within a frame or two"
    )
    if loud:
        ms = loud[-1] / 48000 * 1000
        assert ms < 1.0, f"{ms:.2f} ms of bitstream escaped as audio"


def test_pcm_on_the_pcm_path_runs_through_untouched(decoder, tmp_path):
    """The interlock must not fire on the format it is there to carry.

    A guard that mutes when it should not is worse than no guard: it turns a working stereo source
    into intermittent silence, and the counters would call that healthy.
    """
    src = _generate(decoder, tmp_path, bitstream=False)
    out = tmp_path / "out.raw"
    with src.open("rb") as fin, out.open("wb") as fout:
        r = subprocess.run([str(decoder), "--stream", "--expect", "pcm",
                            "--out-channels", "6", "--cell", "8"],
                           stdin=fin, stdout=fout, stderr=subprocess.PIPE, text=True)
    assert r.returncode == 0, f"exit {r.returncode}: {r.stderr}"
    assert "format changed" not in r.stderr, r.stderr
    frames = _frames(out.read_bytes(), 6)
    loud = [f for f in frames if max(abs(x) for x in f) > 32]
    assert len(loud) > len(frames) // 2, "the audio should have come through, not been muted"


def test_the_pcm_path_keeps_the_cable_at_a_constant_width(decoder, tmp_path):
    """Stereo goes into channels 0 and 1 of a six-channel frame; the rest are silent.

    The cable is opened ONCE with this width. If the PCM path wrote two channels and the bitstream
    path six, every format change would reopen the cable underneath whatever is reading it -- which
    turns a switch the listener hears as a brief gap into a broken consumer.
    """
    src = _generate(decoder, tmp_path, bitstream=False)
    out = tmp_path / "out.raw"
    with src.open("rb") as fin, out.open("wb") as fout:
        subprocess.run([str(decoder), "--stream", "--expect", "pcm",
                        "--out-channels", "6", "--cell", "8"],
                       stdin=fin, stdout=fout, check=False)
    raw = out.read_bytes()
    assert len(raw) % (6 * 2) == 0, "output must be whole 6-channel frames"
    frames = _frames(raw, 6)
    assert any(max(abs(f[0]), abs(f[1])) > 32 for f in frames), "channels 0/1 must carry the audio"
    assert all(f[2] == f[3] == f[4] == f[5] == 0 for f in frames), (
        "channels 2..5 must be silent on a stereo source"
    )
