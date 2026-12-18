import openpyxl
import pytest

from monitor import report


def fake(n_wells=70, new_all=True):
    r = {
        "generated": "2026-12-18 10:27", "window": ("2026-12-17T00:00:00", "2026-12-18T10:26:46"),
        "missing_wells": ["Berenice-49", "HER-E05"],
        "stopped": [{"well": "KHR-SB03", "since": "2026-12-18 03:58", "reason": "Underload Shutdown"}],
        "events": [{"well": "KHR-SB03", "time": "2026-12-18 03:58", "event": "Stopped"}],
        "comms_lost": [{"well": "MENES-05", "last_seen": "2026-12-17 16:27", "hours": 18.0}],
        "lost": [{"well": "NU-5", "tag": "Hz", "last_seen": "2026-12-18 08:00", "hours": 2.4}],
        "zero": [{"well": "Berenice-76", "tag": t, "since": "2026-12-17 00:00", "whole_window": True}
                 for t in ("PIP", "Pd", "Vib X")] +
                [{"well": "KHEBRI-D5", "tag": "PIP", "since": "2026-12-18 10:17", "whole_window": False}],
        "changes": [{"well": "Berenice-25", "tag": "Vib X", "time": "2026-12-17 10:50", "before": "0.79",
                     "after": "1.09", "unit": "G", "delta": "+0.30 G", "direction": "up"}],
        "sd": [["Berenice-39", 1, "2026-12-17T00:00:49", "'0.0"], ["Berenice-39", 2, "2026-12-17T15:40:18", "'5600.0"]],
        "dt": [], "sensor": [], "pipvib": [], "unreadable": [],
        "wells": [{"well": f"W-{i:02d}", "status": "Running", "values": "50 Hz, 40 A, 900 psi", "running": True}
                  for i in range(n_wells)],
    }
    from monitor.analyze import key_of
    keys = []
    for sec in ("stopped", "events", "comms_lost", "lost", "zero", "changes", "sd"):
        keys += [key_of(sec, x) for x in r[sec]]
    keys += [key_of("missing", w) for w in r["missing_wells"]]
    r["keys"] = keys
    r["new_keys"] = keys if new_all else []
    return r


def test_telegram_sections_in_order_and_new_marks():
    t = report.to_telegram(fake())
    heads = ["Missing from export", "Stopped now", "No data at all", "Readings lost",
             "Gauges reading 0", "Sudden changes", "Shutdown reason changes"]
    pos = [t.index(h) for h in heads]
    assert pos == sorted(pos)
    assert "🆕" in t and "MENES-05" in t and "KHEBRI-D5" in t


def test_telegram_no_new_marks_on_repeat():
    t = report.to_telegram(fake(new_all=False))
    assert "🆕" not in t


def test_telegram_fits_one_message():
    r = fake()
    r["changes"] = r["changes"] * 200
    assert len(report.to_telegram(r)) <= 3800


def test_all_clear_message():
    r = fake()
    for k in ("missing_wells", "stopped", "events", "comms_lost", "lost", "zero", "changes", "sd"):
        r[k] = []
    assert "No issues found" in report.to_telegram(r)


def test_html_has_all_wells_table():
    h = report.to_html(fake())
    assert "<table" in h and "W-69" in h and "MENES-05" in h


def test_xlsx_sheets(tmp_path):
    p = report.to_xlsx(fake(), str(tmp_path / "r.xlsx"))
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames[:3] == ["Summary", "All wells", "Last SD changes"]
    assert wb["Summary"].max_row > 5


def test_send_email_needs_settings(monkeypatch):
    from monitor import mailer
    monkeypatch.delenv("SMTP_USER", raising=False)
    with pytest.raises(RuntimeError):
        mailer.send_email("s", "<p>x</p>", [])


def test_empty_report_to_falls_back_to_default(monkeypatch):
    from monitor import mailer
    monkeypatch.setenv("REPORT_TO", "")
    assert mailer.recipients() == ["amgad.saeed@tamoilfield.com"]
    monkeypatch.setenv("REPORT_TO", "a@x.com, b@y.com")
    assert mailer.recipients() == ["a@x.com", "b@y.com"]
