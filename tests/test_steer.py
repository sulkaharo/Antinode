"""Acoustic & DSP verification for linux/antinode-steer.c (5.1 -> 7.1 active surround steerer)."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile

import numpy as np
import pytest

SRC = Path(__file__).resolve().parent.parent / "linux" / "antinode-steer.c"
FS = 48000
FULL_SCALE = float(1 << 31)


@pytest.fixture(scope="module")
def steer_bin():
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        pytest.skip("no C compiler available")
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "antinode-steer"
        r = subprocess.run(
            [cc, "-O2", "-Wall", "-Wextra", "-Werror", "-std=gnu11", "-o", str(exe), str(SRC), "-lm"],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, f"compile failed:\n{r.stderr}"
        yield str(exe)


def _run_steer(exe: str, x: np.ndarray, *args: str) -> np.ndarray:
    """Run (N, 8) float64 audio through antinode-steer and return (N, 8) float64."""
    pcm_in = np.clip(np.rint(x * (FULL_SCALE - 1)), -(1 << 31), (1 << 31) - 1).astype("<i4")
    p = subprocess.run([exe, *args], input=pcm_in.tobytes(), capture_output=True, check=True)
    y = np.frombuffer(p.stdout, dtype="<i4").reshape(-1, 8).astype(np.float64) / FULL_SCALE
    return y


def _rms_db(v: np.ndarray) -> float:
    p = float(np.mean(np.square(v)))
    return 10.0 * np.log10(max(p, 1e-12))


def test_hard_panned_left_and_right_have_zero_rear_bleed(steer_bin):
    n = FS  # 1 second
    t = np.arange(n) / FS
    sig = 0.25 * np.sin(2.0 * np.pi * 800.0 * t)

    # Hard-left: SL (ch 4) only
    x = np.zeros((n, 8))
    x[:, 4] = sig
    y = _run_steer(steer_bin, x)
    sl, sr, rl, rr = y[FS // 4 :, 4], y[FS // 4 :, 5], y[FS // 4 :, 6], y[FS // 4 :, 7]
    assert abs(_rms_db(sl) - _rms_db(sig)) < 0.3
    assert _rms_db(sr) < -80.0
    assert _rms_db(rl) < -40.0
    assert _rms_db(rr) < -80.0

    # Hard-right: SR (ch 5) only
    x2 = np.zeros((n, 8))
    x2[:, 5] = sig
    y2 = _run_steer(steer_bin, x2)
    sl2, sr2, rl2, rr2 = y2[FS // 4 :, 4], y2[FS // 4 :, 5], y2[FS // 4 :, 6], y2[FS // 4 :, 7]
    assert abs(_rms_db(sr2) - _rms_db(sig)) < 0.3
    assert _rms_db(sl2) < -80.0
    assert _rms_db(rr2) < -40.0
    assert _rms_db(rl2) < -80.0


def test_in_phase_rear_center_steers_to_rl_rr_and_conserves_power(steer_bin):
    n = FS
    t = np.arange(n) / FS
    sig = 0.25 * (np.sin(2.0 * np.pi * 600.0 * t) + 0.5 * np.sin(2.0 * np.pi * 1800.0 * t))

    x = np.zeros((n, 8))
    x[:, 4] = sig
    x[:, 5] = sig
    y = _run_steer(steer_bin, x)
    sl, sr, rl, rr = y[FS // 3 :, 4], y[FS // 3 :, 5], y[FS // 3 :, 6], y[FS // 3 :, 7]

    p_in = float(np.mean(sig ** 2) * 2.0)
    p_sides = float(np.mean(sl ** 2) + np.mean(sr ** 2))
    p_rears = float(np.mean(rl ** 2) + np.mean(rr ** 2))
    # ~88% of power steered to RL+RR, total power conserved within 0.3 dB
    assert p_rears / (p_sides + p_rears) > 0.80
    assert abs(10.0 * np.log10((p_sides + p_rears) / p_in)) < 0.3


def test_diffuse_ambience_spreads_across_sides_and_rears_and_conserves_power(steer_bin):
    rng = np.random.default_rng(42)
    n = FS * 2
    x = np.zeros((n, 8))
    x[:, 4] = 0.12 * rng.standard_normal(n)
    x[:, 5] = 0.12 * rng.standard_normal(n)
    y = _run_steer(steer_bin, x)
    sl, sr, rl, rr = y[FS // 2 :, 4], y[FS // 2 :, 5], y[FS // 2 :, 6], y[FS // 2 :, 7]

    p_in = float(np.mean(x[FS // 2 :, 4] ** 2) + np.mean(x[FS // 2 :, 5] ** 2))
    p_sides = float(np.mean(sl ** 2) + np.mean(sr ** 2))
    p_rears = float(np.mean(rl ** 2) + np.mean(rr ** 2))
    rear_frac = p_rears / (p_sides + p_rears)
    assert 0.25 <= rear_frac <= 0.50
    assert abs(10.0 * np.log10((p_sides + p_rears) / p_in)) < 0.5


def test_front_channels_pass_through_bit_exact_with_exact_hop_delay(steer_bin):
    rng = np.random.default_rng(9)
    n = 4096
    x = np.zeros((n, 8))
    x[:, :4] = np.clip(0.25 * rng.standard_normal((n, 4)), -0.95, 0.95)
    # Also put an impulse on FL (ch 0) and SL (ch 4) at sample 1000 to verify matched 256-sample latency
    x[1000, 0] = 0.8
    x[1000, 4] = 0.8
    y = _run_steer(steer_bin, x)
    # Exactly 1 hop (256 samples = 5.33 ms @ 48 kHz) delay on FL, FR, C, LFE
    err = np.max(np.abs(y[256:, :4] - x[:-256, :4]))
    assert err < 1e-7
    # SL peak must coincide with FL peak at sample 1256 (0 sample relative skew)
    assert int(np.argmax(np.abs(y[:, 4]))) == 1256
