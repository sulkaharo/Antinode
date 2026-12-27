"""Room-diagnosis detectors: each finding must carry a graph, and clear defects
must be detected with sensible severity."""

import numpy as np

from corrector.diagnose import diagnose, room_geometry, SEVERITY_RANK

FS = 48_000


def _ir(modes=(), level=1.0, n=12000):
    """Direct impulse plus decaying sinusoids (room modes)."""
    x = np.zeros(n)
    x[50] = 1.0
    t = np.arange(n - 50) / FS
    for f0, amp, tau in modes:
        x[50:] += amp * np.sin(2 * np.pi * f0 * t) * np.exp(-t / tau)
    return x * level


def test_every_finding_has_a_graph():
    groups = [[0], [1]]
    positions = [{0: _ir(modes=[(52, 0.9, 0.25)]), 1: _ir(modes=[(52, 0.9, 0.25)])}
                 for _ in range(2)]
    d = diagnose(positions, groups, FS)
    assert d.findings
    for f in d.findings:
        assert f.plot.get("series"), f"{f.key} carries no graph"
        assert f.severity in SEVERITY_RANK


def test_detects_mode_and_imbalance():
    groups = [[0], [1]]
    positions = [{0: _ir(modes=[(52, 0.9, 0.25)], level=1.0),
                  1: _ir(modes=[(52, 0.9, 0.25)], level=0.6)}     # right quieter
                 for _ in range(3)]
    d = diagnose(positions, groups, FS)
    by = {f.key: f for f in d.findings}
    assert "modes" in by and SEVERITY_RANK[by["modes"].severity] >= 2
    assert by["modes"].metric > 5.0                    # a clear peak height (dB)
    assert "imbalance" in by and by["imbalance"].metric > 2.0   # left louder
    # findings are sorted worst-first
    ranks = [SEVERITY_RANK[f.severity] for f in d.findings]
    assert ranks == sorted(ranks, reverse=True)


def test_detects_reversed_polarity():
    def sig(sign, seed):
        x = np.zeros(24000); x[200] = 1.0 * sign
        x += np.random.default_rng(seed).normal(0, 1e-3, 24000)
        return x
    groups = [[0], [1]]
    positions = [{0: sig(1, k), 1: sig(-1, k + 5)} for k in range(2)]   # R reversed
    d = diagnose(positions, groups, FS)
    by = {f.key: f for f in d.findings}
    assert "polarity" in by and by["polarity"].severity == "severe"
    # matched polarity → good
    ok = diagnose([{0: sig(1, k), 1: sig(1, k + 5)} for k in range(2)], groups, FS)
    assert {f.key: f for f in ok.findings}["polarity"].severity == "good"


def test_clean_room_is_quiet():
    groups = [[0], [1]]
    positions = [{0: _ir(), 1: _ir()} for _ in range(2)]
    d = diagnose(positions, groups, FS)
    assert not any(SEVERITY_RANK[f.severity] >= 2 for f in d.findings
                   if f.key in ("modes", "seat_variance", "imbalance"))


def _delta(direct=50, refl=(), n=8000):
    x = np.zeros(n)
    x[direct] = 1.0
    for d, a in refl:
        x[direct + d] += a
    return x


def test_room_geometry_distances_and_reflections():
    groups = [[0], [1]]
    far = 30                                   # R arrives 30 samples later
    r4 = int(0.004 * FS)
    positions = [{0: _delta(50, refl=[(r4, 0.4)]), 1: _delta(50 + far)}]
    g = room_geometry(positions, groups, FS)
    assert g is not None
    l, r = g["speakers"][0], g["speakers"][1]
    # right speaker is farther by 30 samples ≈ 0.21 m, and nearer one is the anchor
    assert abs(l["rel"]) < 1e-6
    assert abs(r["rel"] - far / FS * 343.0) < 0.01
    assert r["dist"] > l["dist"]
    # the 4 ms reflection on L shows up with the right surplus path length
    refl = g["reflections"][0]
    assert refl and abs(refl[0]["delay_ms"] - 4.0) < 0.3
    assert abs(refl[0]["surplus"] - 0.004 * 343.0) < 0.1


def test_room_geometry_absolute_from_timing():
    from corrector.diagnose import C_SOUND
    lat = 0.030                                # 30 ms buffering delay
    d_l, d_r = 3.7, 3.9                        # true distances
    arr = {0: int((lat + d_l / C_SOUND) * FS), 1: int((lat + d_r / C_SOUND) * FS)}
    positions = [{0: _delta(200), 1: _delta(260)}]
    groups = [[0], [1]]
    g = room_geometry(positions, groups, FS, arrivals=arr, latency_s=lat)
    assert g["absolute"] is True
    assert abs(g["speakers"][0]["dist"] - d_l) < 0.05
    assert abs(g["speakers"][1]["dist"] - d_r) < 0.05
    # without the buffering delay it falls back to the manual anchor (not absolute)
    g2 = room_geometry(positions, groups, FS, listen_m=2.2)
    assert g2["absolute"] is False


def test_room_geometry_uses_arrivals_not_ir_argmax():
    # each IR has a late spike louder than the direct — a naive argmax would put
    # the speaker impossibly far; using `arrivals` keeps distances sane.
    def ir_bad(direct, bad_at):
        x = np.zeros(8000); x[direct] = 1.0; x[bad_at] = 1.5
        return x
    positions = [{0: ir_bad(240, 2400), 1: ir_bad(300, 2500)}]
    groups = [[0], [1]]
    g = room_geometry(positions, groups, FS, listen_m=2.2, arrivals={0: 240, 1: 300})
    rel = g["speakers"][1]["dist"] - g["speakers"][0]["dist"]
    assert 0.3 < rel < 0.6                          # ~0.43 m, not tens of metres


def test_room_geometry_rejects_implausible_timing():
    # a garbage buffering delay (separate device clocks) would imply absurd
    # distances — it must be rejected and fall back to the manual anchor.
    arr = {0: 2000, 1: 2060}
    positions = [{0: _delta(200), 1: _delta(260)}]
    groups = [[0], [1]]
    g = room_geometry(positions, groups, FS, listen_m=2.2, arrivals=arr, latency_s=-7.0)
    assert g["absolute"] is False
    assert all(0.2 <= s["dist"] <= 15.0 for s in g["speakers"])   # sane anchored values


def test_single_point_analyses_use_the_reference_seat():
    """Reported: the reflection distance gets confused by multi-point captures. It did.

    Absolute speaker distances come from `arrivals`, which are only ever captured at the
    FIRST seat, while reflections were taken from `positions[len // 2]` -- so with three or
    more positions the geometry combined distances measured at one chair with reflections
    measured at another, and every reflection surplus was referenced to a direct path that
    did not belong to it.
    """
    import numpy as np
    from corrector.diagnose import _ref_seat

    assert _ref_seat([]) == 0
    assert _ref_seat([1, 2, 3, 4, 5]) == 0, "the reference seat is the first, not the middle"
    assert _ref_seat([1, 2, 3], seat=2) == 2, "an explicit seat must be honoured"
    assert _ref_seat([1, 2, 3], seat=99) == 2, "out of range must clamp, not raise"
    assert _ref_seat([1, 2, 3], seat=-5) == 0

    # no middle-seat picks left anywhere: that pattern is the bug, and it recurred in four
    # separate places, including code written the same day
    import os
    import re
    pkg = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "src", "corrector")
    bad = []
    for fn in sorted(os.listdir(pkg)):
        if not fn.endswith(".py"):
            continue
        body = open(os.path.join(pkg, fn), encoding="utf-8").read()
        for m in re.finditer(r"(irs|positions|pos)\[len\(\1\) // 2\]", body):
            bad.append(f"{fn}: {m.group(0)}")
    assert not bad, ("single-point analyses must use the reference seat, not the middle "
                     f"of the list: {bad}")


def test_room_geometry_reports_which_seat_it_describes():
    """A geometry is a property of ONE point in the room, so a multi-point capture has to
    say which - it is otherwise ambiguous, and it used to be silently inconsistent."""
    import numpy as np
    from corrector.diagnose import room_geometry
    fs = 48000
    groups = [[0], [1]]
    positions = []
    for k in range(4):
        d = {}
        for gi in (0, 1):
            ir = np.zeros(4096)
            ir[300 + gi * 5] = 1.0
            ir[300 + gi * 5 + 60 + 40 * k] = 0.4      # a reflection unique to each seat
            d[gi] = ir
        positions.append(d)
    g = room_geometry(positions, groups, fs)
    assert g is not None
    assert g["n_seats"] == 4
    assert g["seat"] == 0

    # each seat genuinely differs, which is why picking the wrong one mattered
    surpluses = set()
    for seat in range(4):
        gg = room_geometry(positions, groups, fs, seat=seat)
        assert gg["seat"] == seat
        r = gg["reflections"].get(0) or []
        if r:
            surpluses.add(round(r[0]["delay_ms"], 2))
    assert len(surpluses) > 1, surpluses
