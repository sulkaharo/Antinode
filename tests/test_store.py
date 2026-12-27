"""Round-trip tests for the on-disk project store (measurements + profiles)."""

import os

import numpy as np

from corrector import store
from corrector.design import design_channel
from tests.test_design import make_room

FS = 48_000


def _use_tmp(tmp_path):
    os.environ["CORRECTOR_HOME"] = str(tmp_path)


def test_measurement_roundtrip(tmp_path):
    _use_tmp(tmp_path)
    groups = [[0], [1], [0, 1]]
    positions = [{0: make_room(60, 8, 120), 1: make_room(61, 8, 120),
                  2: make_room(60, 8, 120)} for _ in range(2)]
    arrivals = {0: 1000, 1: 1003}
    store.save_measurement("room-a", positions, groups, arrivals, FS, "/x/umik.txt",
                           latency_s=0.031)
    assert "room-a" in store.list_measurements()

    pos, g, arr, fs, cal, lat = store.load_measurement("room-a")
    assert g == groups and arr == arrivals and fs == FS and cal == "/x/umik.txt"
    assert abs(lat - 0.031) < 1e-6
    assert len(pos) == 2 and np.allclose(pos[0][0], positions[0][0])
    store.delete_measurement("room-a")
    assert "room-a" not in store.list_measurements()


def test_profile_roundtrip(tmp_path):
    _use_tmp(tmp_path)
    corr = {0: design_channel([make_room(60, 8, 120)], FS, taps=4096),
            1: design_channel([make_room(61, 8, 120)], FS, taps=4096)}
    store.save_profile("harman-v1", corr,
                       {"target": "Harman", "delays": {"0": 0.0, "1": 1.2}})
    assert "harman-v1" in store.list_profiles()

    loaded, meta = store.load_profile("harman-v1")
    assert set(loaded) == {0, 1} and meta["target"] == "Harman"
    assert np.allclose(loaded[0].fir, corr[0].fir, atol=1e-6)
    assert abs(loaded[0].level_db - corr[0].level_db) < 1e-3
    store.delete_profile("harman-v1")
    assert "harman-v1" not in store.list_profiles()


def test_profile_carries_lf_modes(tmp_path):
    _use_tmp(tmp_path)
    corr = {0: design_channel([make_room(60, 8, 120)], FS, taps=4096),
            1: design_channel([make_room(61, 8, 120)], FS, taps=4096)}
    firs = {0: np.hanning(2048), 1: np.hanning(2048) * 0.5}
    store.save_profile("lfmodes-v1", corr, {"target": "Harman"},
                       lf_modes={"crossover_hz": 120.0, "firs": firs, "fs": FS,
                                "delay_ms": 3.4, "invert": True})
    _, meta = store.load_profile("lfmodes-v1")
    lm = meta["lf_modes"]
    assert lm["crossover_hz"] == 120.0 and lm["invert"] is True
    assert abs(lm["delay_ms"] - 3.4) < 1e-6
    assert set(lm["firs"]) == {0, 1} and np.allclose(lm["firs"][0], firs[0], atol=1e-6)
