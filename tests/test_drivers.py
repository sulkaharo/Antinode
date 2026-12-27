"""Driver database: loading, provenance rules, and the user-override path."""
import json
import os
import tempfile

from corrector import drivers
from corrector.excursion import boost_ceiling_db


def test_seed_entries_all_carry_a_verified_manufacturer_source():
    """The whole point of the provenance fields. A wrong Xmax damages a driver, so a
    shipped entry without a source is worse than no entry."""
    recs = drivers.load()
    assert recs, "seed database is empty"
    for r in recs:
        if r.get("user"):
            continue
        name = r.get("name")
        assert r.get("verified") is True, f"{name}: shipped unverified"
        src = str(r.get("source") or "")
        assert src.startswith("http"), f"{name}: no source URL"
        assert r.get("read"), f"{name}: no read date"
        # the two fields that actually drive the ceiling must be present and sane
        assert float(r["sd_cm2"]) > 0, name
        assert 0.5 < float(r["xmax_mm"]) < 40.0, f"{name}: implausible Xmax"


def test_every_entry_builds_a_usable_ceiling():
    for r in drivers.load():
        d = drivers._as_driver(r)
        assert d is not None, f"{r.get('name')}: could not build a Driver"
        c = boost_ceiling_db([30.0, 63.0], d, baffle_m=0.45, ref_spl_db=90.0)
        assert c.shape == (2,) and (c >= 0).all()
        # a small-Xmax driver must be more restricted than a large-Xmax one
    small = drivers._as_driver(drivers.by_name("Eminence Delta 15A"))   # Xmax 2.7 mm
    big = drivers._as_driver(drivers.by_name("SB Audience Bianco-15OB350"))  # 11.02 mm
    cs = boost_ceiling_db([40.0], small, baffle_m=0.45, ref_spl_db=90.0, max_boost_db=12.0)
    cb = boost_ceiling_db([40.0], big, baffle_m=0.45, ref_spl_db=90.0, max_boost_db=12.0)
    assert float(cs[0]) < float(cb[0]), (
        f"2.7 mm Xmax should allow less boost than 11.02 mm: {cs[0]:.1f} vs {cb[0]:.1f}")


def test_a_user_file_cannot_claim_datasheet_verification():
    """A local JSON may override our numbers — that's the point — but it must not be able
    to present itself as datasheet-verified, because nobody checked it."""
    with tempfile.TemporaryDirectory() as td:
        os.makedirs(os.path.join(td, "drivers"), exist_ok=True)
        with open(os.path.join(td, "drivers", "x.json"), "w") as fh:
            json.dump({"drivers": [{"name": "Fake 18", "sd_cm2": 1200.0,
                                    "xmax_mm": 20.0, "verified": True,
                                    "source": "https://example.invalid"}]}, fh)
        real = drivers._user_dir
        drivers._user_dir = lambda: os.path.join(td, "drivers")
        try:
            rec = drivers.by_name("Fake 18")
            assert rec is not None, "user entry not loaded"
            assert rec["user"] is True
            assert rec["verified"] is False, "user file claimed verification"
            assert "(unverified)" in "".join(drivers.names())
        finally:
            drivers._user_dir = real


def test_required_fields_are_only_sd_and_xmax():
    d = drivers._as_driver({"name": "minimal", "sd_cm2": 500.0, "xmax_mm": 6.0})
    assert d is not None
    assert drivers._as_driver({"name": "no xmax", "sd_cm2": 500.0}) is None
    assert drivers._as_driver({"name": "zero", "sd_cm2": 0, "xmax_mm": 6.0}) is None


def test_entries_satisfy_the_vas_physical_identity():
    """Cross-check transcription against physics, not against trust.

        Vas = rho0 * c^2 * Sd^2 * Cms

    is exact for a driver's suspension compliance, and it uses three fields that were
    read off the datasheet independently. A transposed digit or a unit slip in ANY of
    Sd, Cms or Vas breaks it, so agreement to a few percent is real evidence the numbers
    were transcribed correctly. Verified against the one entry read by hand from a PDF:
    the Bianco-15OB350's published 134.8 L comes out at 134.3 from the identity.

    This is the guard that makes bulk-transcribed entries trustworthy. Anything failing
    it must be re-read from the datasheet, not nudged into range.
    """
    rho_c2 = 1.2 * 343.0 ** 2
    checked, failures = 0, []
    for r in drivers.load():
        if r.get("user"):
            continue
        sd, cms, vas = r.get("sd_cm2"), r.get("cms_mm_per_n"), r.get("vas_l")
        if not (sd and cms and vas):
            continue                      # optional fields; nothing to cross-check
        calc_l = rho_c2 * (float(sd) * 1e-4) ** 2 * (float(cms) * 1e-3) * 1000.0
        err = 100.0 * (calc_l - float(vas)) / float(vas)
        checked += 1
        if abs(err) > 12.0:
            failures.append(f"{r['name']}: Vas {vas} L given, {calc_l:.1f} L implied "
                            f"by Sd and Cms ({err:+.0f}%)")
    assert checked >= 5, f"only {checked} entries had enough fields to cross-check"
    assert not failures, ("entries inconsistent with Vas = rho*c^2*Sd^2*Cms — re-read "
                          "the datasheet, do not adjust to fit:\n  " + "\n  ".join(failures))


def test_cone_area_matches_nominal_size():
    """A wrong-page fetch is the other failure mode: one attempt during this work
    returned a 3.5 cm2 micro driver's specs while claiming to be a 15in subwoofer.
    Cone area is the cheapest way to catch that."""
    # Wide bands on purpose. This is a wrong-page detector, not a precision check -
    # surround design moves Sd by 10-15% between real drivers at the same nominal size
    # (measured: SB29NRX75-6 is 312 cm2 at 10in, Rosso-15W400 is 907.9 at 15in, and both
    # are confirmed correct). The Vas identity above is the strong check; this one only
    # has to catch a 3.5 cm2 result claiming to be a 15in woofer.
    band = {5: (60, 105), 6.5: (110, 155), 8: (190, 255), 10: (300, 375),
            12: (460, 560), 15: (780, 930), 18: (1100, 1350), 21: (1550, 1750)}
    for r in drivers.load():
        size, sd = r.get("size_in"), r.get("sd_cm2")
        if not size or not sd or size not in band:
            continue
        lo, hi = band[size]
        assert lo <= float(sd) <= hi, (
            f"{r['name']}: Sd {sd} cm2 is not plausible for a {size}in driver "
            f"(expected {lo}-{hi}) — likely the wrong datasheet")
