"""Turn an analyze() result into: a Telegram summary, an HTML email body and an Excel workbook."""
import html
import os
import sys

from datetime import datetime

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from .analyze import key_of

_SDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shiftsds")
if _SDS not in sys.path:
    sys.path.insert(0, _SDS)
import make_xlsx as sds_make_xlsx  # noqa: E402

TG_LIMIT = 3800
NEW = "🆕"


def nice(t):
    """'2026-12-18 10:27' / '2026-12-18T10:27:39' -> '18 Dec 10:27'."""
    if not t:
        return ""
    try:
        return datetime.fromisoformat(str(t).replace(" ", "T")[:19]).strftime("%d %b %H:%M")
    except ValueError:
        return str(t)


def _group(items, keyf):
    out = {}
    for x in items:
        out.setdefault(keyf(x), []).append(x)
    return out


def sections(r):
    """[(emoji, title, [(well, text, is_new)])] — most important first. Shared by all outputs."""
    new = set(r.get("new_keys") or [])
    S = []

    def isnew(sec, items):
        return any(key_of(sec, x) in new for x in items)

    S.append(("❌", "Missing from export", [(w, "not in the downloaded file", key_of("missing", w) in new)
                                             for w in r["missing_wells"]]))
    S.append(("🛑", "Stopped now", [(x["well"], (x["reason"] or "reason not shown")
                                     + (f" (since {nice(x['since'])})" if x["since"] else ""),
                                     isnew("stopped", [x])) for x in r["stopped"]]))
    ev = _group(r["events"], lambda x: x["well"])
    S.append(("🔁", "Stops / starts in the window",
              [(w, ", ".join(f"{x['event']} {nice(x['time'])}" for x in xs), isnew("events", xs))
               for w, xs in ev.items()]))
    S.append(("📡", "No data at all (comms lost?)",
              [(x["well"], (f"last value {nice(x['last_seen'])} ({x['hours']:g} h ago)" if x["last_seen"]
                            else "no readings at all in the export window"), isnew("comms_lost", [x]))
               for x in r["comms_lost"]]))
    lost = _group(r["lost"], lambda x: x["well"])
    S.append(("❓", "Readings lost",
              [(w, ", ".join(f"{x['tag']} (last {nice(x['last_seen'])})" for x in xs), isnew("lost", xs))
               for w, xs in lost.items()]))
    zero = _group(r["zero"], lambda x: x["well"])
    S.append(("0️⃣", "Gauges reading 0 on a running well",
              [(w, ", ".join(x["tag"] for x in xs) + (" — whole window" if all(x["whole_window"] for x in xs)
                                                      else f" — since {nice(min(x['since'] for x in xs))}"),
                isnew("zero", xs)) for w, xs in zero.items()]))
    chg = _group(r["changes"], lambda x: x["well"])
    S.append(("⚡", "Sudden changes",
              [(w, "; ".join(f"{x['tag']} {x['before']} → {x['after']} {x['unit']} ({x['delta']}) {nice(x['time'])}"
                             for x in sorted(xs, key=lambda x: x["time"])), isnew("changes", xs))
               for w, xs in chg.items()]))
    sd = _group(r["sd"], lambda x: x[0])
    S.append(("📋", "Shutdown reason changes",
              [(w, " › ".join(f"{str(x[3]).lstrip(chr(39))} {nice(x[2])}" for x in xs), isnew("sd", xs))
               for w, xs in sd.items()]))
    dt = _group(r["dt"], lambda x: x[0])
    S.append(("⏱", "Downtime indicator changes",
              [(w, " › ".join(f"{x[3]:g} {nice(x[2])}" for x in xs), isnew("dt", xs)) for w, xs in dt.items()]))
    S.append(("📈", "Sensor events (PIP / motor temp / vibration together)",
              [(x[0], f"{nice(x[1])}–{nice(x[2])[-5:]}: PIP {x[3]}; Tm {x[4]}; Vib {x[5]}", isnew("sensor", [x]))
               for x in r["sensor"]]))
    S.append(("↕️", "PIP and vibration start/stop changes",
              [(x[0], f"{x[1]} {str(x[2]).split(' (')[0]}; PIP {x[3]}; Vib {x[4]}", isnew("pipvib", [x]))
               for x in r["pipvib"]]))
    return [s for s in S if s[2]]


def _header(r):
    w = r.get("window") or ("", "")
    return f"Khalda ESP monitor — {nice(r['generated'])}", f"Data {nice(w[0])} → {nice(w[1])}"


def _counts(r):
    n_new = len(r.get("new_keys") or [])
    flagged = {x for _, _, items in sections(r) for x, _, _ in items}
    return n_new, len(flagged), len(r["wells"])


def to_telegram(r):
    title, win = _header(r)
    n_new, n_flag, n_all = _counts(r)
    secs = sections(r)
    lines = [f"<b>🛢 {html.escape(title)}</b>", html.escape(win)]
    if not secs:
        lines.append(f"✅ No issues found on {n_all} wells.")
        return "\n".join(lines)
    lines.append(f"{NEW} {n_new} new item(s) since last report" if n_new else "No new items since last report")
    budget = TG_LIMIT - 200
    for emoji, name, items in secs:
        block = [f"\n<b>{emoji} {html.escape(name)} ({len(items)})</b>"]
        for i, (well, text, isnew) in enumerate(items):
            line = f"{NEW + ' ' if isnew else ''}<b>{html.escape(well)}</b>: {html.escape(text)}"
            if sum(len(x) + 1 for x in lines + block) + len(line) > budget:
                block.append(f"… +{len(items) - i} more (see email)")
                break
            block.append(line)
        if sum(len(x) + 1 for x in lines + block) > budget:
            lines.append("\n… more sections in the email")
            break
        lines += block
    lines.append(f"\n✅ {max(n_all - n_flag, 0)} of {n_all} wells with nothing to flag.")
    out = "\n".join(lines)
    return out[:TG_LIMIT]


def to_html(r):
    title, win = _header(r)
    n_new, n_flag, n_all = _counts(r)
    e = html.escape
    css = ("body{font-family:Segoe UI,Arial,sans-serif;color:#1f2933;font-size:14px}"
           "table{border-collapse:collapse;margin:4px 0 16px}td,th{border:1px solid #d9dee3;padding:4px 8px;"
           "text-align:left;vertical-align:top}th{background:#f3f5f7}.new{color:#b42318;font-weight:600}"
           "h2{font-size:16px;margin:18px 0 4px}")
    parts = [f"<html><head><style>{css}</style></head><body>",
             f"<h1 style='font-size:20px'>🛢 {e(title)}</h1><p>{e(win)}<br>"
             f"{n_new} new item(s) since the last report · {n_flag} well(s) flagged · {n_all} wells in total</p>"]
    secs = sections(r)
    if not secs:
        parts.append("<p>✅ No issues found.</p>")
    for emoji, name, items in secs:
        parts.append(f"<h2>{emoji} {e(name)} ({len(items)})</h2><table><tr><th>Well</th><th>Detail</th><th></th></tr>")
        for well, text, isnew in items:
            parts.append(f"<tr><td><b>{e(well)}</b></td><td>{e(text)}</td>"
                         f"<td class='new'>{'NEW' if isnew else ''}</td></tr>")
        parts.append("</table>")
    parts.append("<h2>All wells</h2><table><tr><th>Well</th><th>Status</th><th>Latest values</th></tr>")
    for w in r["wells"]:
        parts.append(f"<tr><td>{e(w['well'])}</td><td>{e(w['status'])}</td><td>{e(w['values'])}</td></tr>")
    parts.append("</table><p style='color:#6b7785'>Sent automatically by the ESP monitor bot. "
                 "Use /monitor in Telegram to pause, run now or change settings.</p></body></html>")
    return "".join(parts)


def to_xlsx(r, path):
    d = {"sd": r["sd"], "dt": r["dt"], "sensor": r["sensor"], "pipvib": r["pipvib"]}
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        sds_make_xlsx.main(d, path)
    wb = openpyxl.load_workbook(path)
    head = PatternFill("solid", fgColor="F3F3F3")
    bold = Font(bold=True)

    ws = wb.create_sheet("Summary", 0)
    title, win = _header(r)
    ws.append([title]); ws["A1"].font = Font(bold=True, size=13)
    ws.append([win]); ws.append([])
    ws.append(["Section", "Well", "Detail", "New"])
    for c in ws[4]:
        c.fill, c.font = head, bold
    secs = sections(r)
    for emoji, name, items in secs:
        for well, text, isnew in items:
            ws.append([name, well, text, "NEW" if isnew else ""])
    if not secs:
        ws.append(["No issues found", "", "", ""])
    for col, w in zip("ABCD", [34, 18, 90, 6]):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=5):
        row[2].alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A5"

    ws2 = wb.create_sheet("All wells", 1)
    ws2.append(["Well", "Status", "Latest values"])
    for c in ws2[1]:
        c.fill, c.font = head, bold
    for w in r["wells"]:
        ws2.append([w["well"], w["status"], w["values"]])
    for col, w in zip("ABC", [18, 40, 60]):
        ws2.column_dimensions[col].width = w
    ws2.freeze_panes = "A2"
    wb.save(path)
    return path
