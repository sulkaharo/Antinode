"""Importing driver libraries from other tools' local files."""
import json
import os
import tempfile

from corrector.import_drivers import from_speakerbench_json, from_tabular

VT_HEADER = ("Name\tBrand\tFs [Hz]\tQts\tRe [ohm]\tSd [cm2]\tXmax [mm]\t"
             "Bl [Tm]\tCms [mm/N]\tVas [l]\tMms [g]\tPe [W]\n")


def _write(tmp, text, name="drivers.txt"):
    p = os.path.join(tmp, name)
    with open(p, "w") as fh:
        fh.write(text)
    return p


def test_vituixcad_style_table_with_comma_decimals():
    """European decimal commas are the default in VituixCAD's own file, and a naive
    float() on '41,0' throws. Getting this wrong would drop every row."""
    with tempfile.TemporaryDirectory() as td:
        p = _write(td, VT_HEADER +
                   "Bianco-15OB350\tSB Audience\t41,0\t0,70\t7,2\t855,3\t11,02\t"
                   "16,9\t0,13\t134,8\t114,3\t350\n")
        recs, rep = from_tabular(p)
        assert rep["imported"] == 1, rep
        r = recs[0]
        assert r["name"] == "SB Audience Bianco-15OB350"
        assert abs(r["sd_cm2"] - 855.3) < 1e-6
        assert abs(r["xmax_mm"] - 11.02) < 1e-6
        assert abs(r["fs_hz"] - 41.0) < 1e-6
        assert r["verified"] is False, "imported data must never claim verification"


def test_square_metre_cone_area_is_converted():
    """Sd is published in m² by several manufacturers and tools. 0.0855 m² recorded as
    cm² would be 0.0855 cm², which would make the excursion ceiling nonsense."""
    with tempfile.TemporaryDirectory() as td:
        p = _write(td, VT_HEADER.replace("Sd [cm2]", "Sd [m2]") +
                   "X\tY\t28,5\t0,52\t6,4\t0,0855\t4,5\t12,1\t0,00021\t210\t95\t400\n")
        recs, rep = from_tabular(p)
        assert rep["imported"] == 1
        assert abs(recs[0]["sd_cm2"] - 855.0) < 1.0, recs[0]["sd_cm2"]


def test_rows_without_sd_or_xmax_are_dropped_and_named():
    """Silently importing a driver with no Xmax would hand the design a default and
    pretend it was data. Drop it, and report which."""
    with tempfile.TemporaryDirectory() as td:
        p = _write(td, VT_HEADER +
                   "Fine\tB\t35\t0,6\t6\t500\t5\t12\t0,2\t100\t90\t200\n"
                   "NoSd\tB\t35\t0,6\t6\t\t5\t12\t0,2\t100\t90\t200\n"
                   "NoXmax\tB\t35\t0,6\t6\t500\t\t12\t0,2\t100\t90\t200\n")
        recs, rep = from_tabular(p)
        assert rep["imported"] == 1 and rep["dropped"] == 2, rep
        assert "NoSd" in rep["dropped_examples"] and "NoXmax" in rep["dropped_examples"]


def test_a_table_without_sd_or_xmax_columns_errors_rather_than_guessing():
    with tempfile.TemporaryDirectory() as td:
        p = _write(td, "Name\tFs\tQts\nA\t40\t0.6\n")
        recs, rep = from_tabular(p)
        assert recs == [] and "could not find" in rep["error"]
        assert rep["headers"] == ["Name", "Fs", "Qts"]


def test_unmapped_columns_are_reported_not_hidden():
    """A column we don't understand must be visible, so a mis-map can be spotted."""
    with tempfile.TemporaryDirectory() as td:
        p = _write(td, "Name\tSd [cm2]\tXmax [mm]\tSomethingOdd\nA\t500\t5\t9\n")
        _recs, rep = from_tabular(p)
        assert "SomethingOdd" in rep["unmapped_columns"]


def test_speakerbench_json_nested_fields():
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "d.json")
        with open(p, "w") as fh:
            json.dump({"name": "PTT10", "brand": "Purifi",
                       "params": {"Sd": 0.0335, "Xmax": 12.0, "fs": 21.5, "Qts": 0.42}}, fh)
        recs, rep = from_speakerbench_json(p)
        assert rep["imported"] == 1, rep
        assert abs(recs[0]["sd_cm2"] - 335.0) < 1.0
        assert abs(recs[0]["xmax_mm"] - 12.0) < 1e-6
