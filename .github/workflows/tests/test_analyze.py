import os
from datetime import datetime

import pytest

from monitor import analyze as A

SAMPLE = os.environ.get("SAMPLE_ZIP", "")
needs_sample = pytest.mark.skipif(not os.path.exists(SAMPLE), reason="set SAMPLE_ZIP to a Khalda export zip")
NOW = datetime(2026, 12, 18, 10, 27, 39)
MISSING = ["Berenice-49", "HER-E05", "NU-39", "SHADOW-NW01"]


@pytest.fixture(scope="module")
def r1():
    files = A.wells_in_zip(SAMPLE)
    return A.analyze(SAMPLE, files + MISSING, {}, A.DEFAULT_LIMITS, NOW)


@needs_sample
def test_wells_in_zip_reads_names():
    w = A.wells_in_zip(SAMPLE)
    assert len(w) == 66 and "AG-29" in w and "KHR-UC 80" in w


@needs_sample
def test_missing_wells(r1):
    assert sorted(r1["missing_wells"]) == sorted(MISSING)


@needs_sample
def test_no_missing_when_expected_matches_files():
    files = A.wells_in_zip(SAMPLE)
    r = A.analyze(SAMPLE, files, {}, A.DEFAULT_LIMITS, NOW)
    assert r["missing_wells"] == []


@needs_sample
def test_menes05_comms_lost(r1):
    assert "MENES-05" in [x["well"] for x in r1["comms_lost"]]
    assert "MENES-05" not in [x["well"] for x in r1["lost"]]  # reported once, as comms loss


@needs_sample
def test_healthy_well_not_flagged(r1):
    assert "AG-29" not in [x["well"] for x in r1["lost"] + r1["comms_lost"] + r1["zero"]]


@needs_sample
def test_tag_without_data_never_reported_lost(r1):
    # HER-E04 has an amps column but no values in it: that is "no drive data", not "lost"
    assert not [x for x in r1["lost"] if x["well"] == "HER-E04" and "Amps" in x["tag"]]


@needs_sample
def test_zero_gauge_on_running_well(r1):
    zero = {(x["well"], x["tag"]) for x in r1["zero"]}
    assert ("KHEBRI-D5", "PIP") in zero


@needs_sample
def test_every_well_has_a_status_line(r1):
    assert len(r1["wells"]) == 70
    assert all(w["status"] for w in r1["wells"])


@needs_sample
def test_new_keys_empty_on_repeat(r1):
    files = A.wells_in_zip(SAMPLE)
    r2 = A.analyze(SAMPLE, files + MISSING, {"keys": r1["keys"]}, A.DEFAULT_LIMITS, NOW)
    assert r2["new_keys"] == []
    assert r1["new_keys"]  # first run: everything is new


# ---- review fixes (no sample needed) ----
import zipfile as _zf

import openpyxl as _ox


def _mk_zip(tmp_path, wells):
    z = tmp_path / "KHALDA_PETROLEUM_COMPANY_12_18_2026_10_00_00_000_Egypt.zip"
    with _zf.ZipFile(z, "w") as zz:
        for name, rows in wells.items():
            wb = _ox.Workbook(); ws = wb.active; ws.title = "Raw"
            ws.append(["Timestamp", "Status-Motor[-]", "Status-Hz[Hz]", "Press-Pump Intake (Pi)[psi]"])
            for r in rows:
                ws.append(r)
            p = tmp_path / f"ESP_{name}_12_18_2026_10_00_00_000_Egypt.xlsx"
            wb.save(p); zz.write(p, f"K/{p.name}")
    return str(z)


def test_empty_zip_raises_value_error_not_exit(tmp_path):
    z = tmp_path / "empty.zip"
    with _zf.ZipFile(z, "w") as zz:
        zz.writestr("readme.txt", "x")
    with pytest.raises(ValueError):
        A.analyze(str(z), [], {}, A.DEFAULT_LIMITS, NOW)


def test_wells_without_any_data_are_flagged(tmp_path):
    ok = [[f"12/18/2026 {h:02d}:{m:02d}:00", "Running", 50.0, 900.0] for h in range(8, 11) for m in range(0, 60, 2)]
    z = _mk_zip(tmp_path, {"GOOD-1": ok, "EMPTY-2": [], "BLANK-3": [["12/18/2026 09:00:00", "", "", ""]]})
    r = A.analyze(z, ["GOOD-1", "EMPTY-2", "BLANK-3"], {}, A.DEFAULT_LIMITS, datetime(2026, 12, 18, 10, 59))
    flagged = {x["well"] for x in r["comms_lost"]}
    assert {"EMPTY-2", "BLANK-3"} <= flagged and "GOOD-1" not in flagged


def test_expected_names_with_esp_prefix_match_files(tmp_path):
    ok = [[f"12/18/2026 10:{m:02d}:00", "Running", 50.0, 900.0] for m in range(0, 59, 2)]
    z = _mk_zip(tmp_path, {"AG-29": ok})
    r = A.analyze(z, ["ESP_AG-29"], {}, A.DEFAULT_LIMITS, datetime(2026, 12, 18, 10, 59))
    assert r["missing_wells"] == [] and len(r["wells"]) == 1
