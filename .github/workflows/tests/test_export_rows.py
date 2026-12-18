from datetime import datetime

from monitor.export_flow import parse_count, pick_status_row

P = "KHALDA_PETROLEUM_COMPANY_"
ROWS = [
    {"name": "ESP_FARAH_WS01_12_18_2026_10_40_09_057_Egypt", "time": "12/18/2026 10:40:09", "type": "xlsx", "status": "Success"},
    {"name": "KHALDA_PETROLEUM_COMPANY_12_18_2026_10_39_00_000_Egypt", "time": "12/18/2026 10:39:00", "type": "xlsx", "status": "In Progress"},
    {"name": "KHALDA_PETROLEUM_COMPANY_12_18_2026_10_27_39_818_Egypt", "time": "12/18/2026 10:27:39", "type": "xlsx", "status": "Success"},
]


def test_waits_while_fresh_export_in_progress():
    assert pick_status_row(ROWS, P, datetime(2026, 12, 18, 10, 38)) is None


def test_picks_fresh_success_row():
    rows = [dict(r) for r in ROWS]
    rows[1]["status"] = "Success"
    assert pick_status_row(rows, P, datetime(2026, 12, 18, 10, 38)) == 1


def test_ignores_old_and_other_company_rows():
    assert pick_status_row(ROWS[:1] + ROWS[2:], P, datetime(2026, 12, 18, 10, 38)) is None


def test_failed_export_is_reported():
    rows = [dict(r) for r in ROWS]
    rows[1]["status"] = "Failed"
    assert pick_status_row(rows, P, datetime(2026, 12, 18, 10, 38)) == "failed"


def test_parse_count():
    assert parse_count("70/70") == (70, 70)
    assert parse_count(" 19/1665 ") == (19, 1665)
    assert parse_count("") == (None, None)


def test_known_names_pick_the_new_row_regardless_of_clock():
    known = {ROWS[0]["name"], ROWS[2]["name"]}
    rows = [dict(r) for r in ROWS]
    rows[1]["status"] = "Success"
    # clock says 'not before 13:00' (2 h skew) but the row is new -> still picked
    assert pick_status_row(rows, P, datetime(2026, 12, 18, 13, 0), known_names=known) == 1
    assert pick_status_row(ROWS, P, datetime(2026, 12, 18, 13, 0), known_names=known) is None
