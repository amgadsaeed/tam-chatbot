"""Turn an analyze() result into: a Telegram summary, an HTML email body and an Excel workbook."""
import html
import os
import sys

from datetime import datetime, timedelta

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from .analyze import key_of

_SDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shiftsds")
if _SDS not in sys.path:
    sys.path.insert(0, _SDS)
import make_xlsx as sds_make_xlsx  # noqa: E402

TG_LIMIT = 3800
NEW = "🆕"


def _dt(t):
    try:
        return datetime.fromisoformat(str(t).replace(" ", "T")[:19])
    except ValueError:
        return None


def nice(t):
    """'2026-12-18 10:27' / '2026-12-18T10:27:39' -> '18 Dec 10:27'."""
    if not t:
        return ""
    d = _dt(t)
    return d.strftime("%d %b %H:%M") if d else str(t)


def _short(t, ref):
    """Time only when it is on the report's day, otherwise '17 Dec 23:25'."""
    d = _dt(t)
    if not d:
        return str(t or "")
    return d.strftime("%H:%M") if ref and d.date() == ref.date() else d.strftime("%d %b %H:%M")


def dur(hours):
    """'(2 min)' under an hour, otherwise '(6.2 h)'."""
    return f"({max(1, round(hours * 60))} min)" if hours < 1 else f"({hours:.1f} h)"


def _group(items, keyf):
    out = {}
    for x in items:
        out.setdefault(keyf(x), []).append(x)
    return out


POWER_TAGS = {"Hz", "Motor Amps", "Output Amps"}
ALL_GAUGES = {"PIP", "Pd", "Motor Temp", "Intake Temp", "Vib X", "Vib Y"}


def sections(r):
    """[(emoji, title, [(well, summary, [detail lines], is_new)])] — most important first."""
    new = set(r.get("new_keys") or [])
    ref = _dt(r.get("generated"))
    t = lambda x: _short(x, ref)  # noqa: E731
    S = []

    def isnew(sec, items):
        return any(key_of(sec, x, r) in new for x in items)

    S.append(("❌", "Missing from export", [(w, "", [], key_of("missing", w, r) in new) for w in r["missing_wells"]]))
    long_stop = {e["well"]: e["hours"] for e in r.get("shutdowns", []) if e["ongoing"] and e.get("long")}
    S.append(("🛑", "Stopped now", [(x["well"], (f"⏰ stopped {long_stop[x['well']]:.1f} h — " if x["well"] in long_stop else "")
                                     + (x["reason"] or "reason not shown")
                                     + (f", since {t(x['since'])}" if x["since"] else ""), [],
                                     isnew("stopped", [x])) for x in r["stopped"]]))
    def tg(times):
        """Time formatter for one list: dates on every line if any line is not from the report's day."""
        days = {d.date() for d in map(_dt, times) if d}
        if ref and days and days != {ref.date()}:
            return nice
        return t

    sdrows = []
    freq, suspect = r.get("frequent_trips") or {}, set(r.get("power_suspect") or [])
    no_power_wells = set(r.get("no_power_wells") or [])
    for w, xs in _group(r.get("shutdowns", []), lambda x: x["well"]).items():
        times = [y["start"] for y in xs] + [y["end"] for y in xs if y["end"]] + [y.get("data_end") for y in xs] + \
            [a["start"] for y in xs for a in y.get("attempts", [])]
        f = tg([x for x in times if x])
        keys = [(x, key_of("shutdowns", x, r)) for x in xs] + \
            [(a, key_of("attempts", {"well": w, **a}, r)) for x in xs for a in x.get("attempts", [])]
        n_new = sum(k in new for _, k in keys)
        mark = lambda k: f" {NEW}" if k in new and n_new < len(keys) else ""  # noqa: E731  (which line is new)
        summary = []
        tried = [x for x in xs if len(x.get("attempts", [])) >= 2]
        if tried:
            x = tried[-1]
            n = len(x["attempts"])
            summary.append(f"🔁 {n} restart attempts, all failed" if x["ongoing"]
                           else f"🔁 {n} failed restart attempts before it restarted")
        if w in freq:
            summary.append(f"⚠️ frequent trips ({freq[w]})")
        if w in suspect:
            summary.append("⚠️ power data suspect (it did not show a stop)")
        if w in no_power_wells or (xs and all(x["method"] == "vibration + PIP" for x in xs) and w not in suspect):
            summary.append("from vibration + PIP (no power data)")
        details = []
        for x in xs:
            line = (f"⏹ already stopped at {f(x['start'])} → " if x.get("from_start") else f"⏹ {f(x['start'])} → ")
            if x["ongoing"]:
                line += "still stopped" + (f" (data ends {f(x['data_end'])})" if x.get("data_end") else "")
            else:
                line += f"▶️ {f(x['end'])}"
            line += f" {dur(x['hours'])}"
            reason = x["reason"] if x["reason"] and not x["reason"].startswith("vibration ≈ 0") else ""
            line += f" — {reason}" if reason else " — no reason logged — " + (
                "seen from vibration + PIP" if x["method"] == "vibration + PIP" else "from power data")
            if x.get("power_missed"):
                line += " — power data did not show it"
            if x.get("short_run_min"):
                line += f" · ⚠️ short run ({x['short_run_min']} min)"
            if x.get("backspin"):
                line += f" · ↩️ backspin seen {f(x['backspin'])}"
            if x.get("abnormal"):
                line += f" · ⚠️ abnormal restart: {x['abnormal']}"
            details.append(line + mark(key_of("shutdowns", x, r)))
            for a in x.get("attempts", []):
                src = {"vibration + PIP": "seen from vibration + PIP", "power data": "seen from power data"}.get(
                    a["source"], "")
                if not a["end"]:
                    txt = f"⚠️ restart attempt {f(a['start'])} → still running at data end ({a['minutes']} min)"
                elif a["source"] == "shutdown reason":
                    txt = f"⚠️ restart attempt {f(a['start'])} → tripped"
                else:
                    txt = f"⚠️ restart attempt {f(a['start'])} → {a['how']} {f(a['end'])} ({a['minutes']} min)"
                txt += f" — {a['reason'] or src}" if (a["reason"] or src) else ""
                details.append("   " + txt + mark(key_of("attempts", {"well": w, **a}, r)))
        sdrows.append((w, " · ".join(summary), details, n_new > 0))
    S.append(("🔁", "Shutdowns (stop → restart)", sdrows))
    S.append(("📡", "No data at all (comms lost?)", [
        (x["well"], (f"last value {t(x['last_seen'])} ({x['hours']:g} h ago)" if x["last_seen"]
                     else "no readings in the export window"), [], isnew("comms_lost", [x]))
        for x in r["comms_lost"]]))
    gaps = _group(r.get("outages", []), lambda x: x["well"])
    S.append(("📶", "Data gaps (data came back)", [
        (w, "", [f"{tg([y['start'] for y in xs])(x['start'])} → {tg([y['start'] for y in xs])(x['end'])} "
                 f"({x['hours']:g} h)" for x in xs], isnew("outages", xs)) for w, xs in gaps.items()]))
    stopped_now = {x["well"] for x in r["stopped"]}
    lost = _group([x for x in r["lost"] if not (x["well"] in stopped_now and x["tag"] in POWER_TAGS)],
                  lambda x: x["well"])
    S.append(("❓", "Readings lost", [
        (w, "", [f"{x['tag']}: last value {t(x['last_seen'])}" for x in xs], isnew("lost", xs))
        for w, xs in lost.items()]))
    chronic = {}                      # well -> [text]: problems for the whole period, one line per well
    for w, xs in _group([x for x in r["zero"] if x["whole_window"]], lambda x: x["well"]).items():
        tags = {x["tag"] for x in xs}
        chronic.setdefault(w, []).append(
            "0: " + ("all downhole gauges" if tags >= ALL_GAUGES else ", ".join(x["tag"] for x in xs)))
    for w, xs in _group([x for x in r.get("frozen", []) if x["whole_window"]], lambda x: x["well"]).items():
        chronic.setdefault(w, []).append("frozen: " + ", ".join(
            f"{x['tag']} {x['value']} {x['unit']}" + (" (fault)" if x.get("fault") else "") for x in xs))
    for w in r.get("unjudged", []):
        chronic.setdefault(w, []).append("cannot judge shutdowns (no power data, vibration never shows running)")
    zero = _group([x for x in r["zero"] if not x["whole_window"]], lambda x: x["well"])
    zrows = []
    zero = dict(sorted(zero.items(), key=lambda kv: all(x["whole_window"] for x in kv[1])))  # recent first
    for w, xs in zero.items():
        tags = {x["tag"] for x in xs}
        what = "all downhole gauges" if tags >= ALL_GAUGES else ", ".join(x["tag"] for x in xs)
        when = ("whole period" if all(x["whole_window"] for x in xs)
                else f"🔸 started {t(min(x['since'] for x in xs if not x['whole_window']))}")
        zrows.append((w, f"{what} — {when}", [], isnew("zero", xs)))
    S.append(("0️⃣", "Gauges reading 0 (running or no-power wells)", zrows))
    frz = _group([x for x in r.get("frozen", []) if not x["whole_window"]], lambda x: x["well"])
    frows = []
    for w, xs in sorted(frz.items(), key=lambda kv: all(x["whole_window"] for x in kv[1])):   # recent first
        frows.append((w, "", [f"{x['tag']} stuck at {x['value']} {x['unit']}"
                              + (" (sensor fault value)" if x.get("fault") else "") + " — "
                              + ("whole period" if x["whole_window"] else f"🔸 since {t(x['since'])} ({x['hours']:g} h)")
                              for x in xs], isnew("frozen", xs)))
    S.append(("🧊", "Frozen readings (same value for a long time)", frows))

    # sudden changes: hide what a stop/start already explains, and Output Amps when Motor Amps is shown
    stop_wells = ({x["well"] for x in r["stopped"]} | {x["well"] for x in r["events"]}
                  | {x["well"] for x in r.get("shutdowns", [])})
    no_power = set(r.get("no_power_wells", []))
    guess = {w["well"]: w.get("guess", "") for w in r["wells"]}
    spans = {}
    for e in r.get("shutdowns", []):
        a = _dt(e["start"])
        b = _dt(e["end"] or e.get("data_end") or r.get("generated"))
        if a and b:
            spans.setdefault(e["well"], []).append((a - timedelta(minutes=15), b + timedelta(minutes=30)))
    in_sd = lambda x: any(a <= (_dt(x["time"]) or a) <= b for a, b in spans.get(x["well"], []))  # noqa: E731
    crows, nprows = [], []
    for w, xs in _group([x for x in r["changes"] if not in_sd(x)], lambda x: x["well"]).items():
        tags = {x["tag"] for x in xs}
        keep = [x for x in xs if not (w in stop_wells and x["tag"] in POWER_TAGS)
                and not (x["tag"] == "Output Amps" and "Motor Amps" in tags)]
        if keep:
            f = tg([x["time"] for x in keep])
            (nprows if w in no_power else crows).append((w, "", [f"{x['tag']} {x['before']} → {x['after']} {x['unit']} ({x['delta']}) at {f(x['time'])}"
                                  for x in sorted(keep, key=lambda x: x["time"])], isnew("changes", keep)))
    nprows = [(w, guess.get(w, ""), d, n) for w, _, d, n in nprows]
    S.append(("🔌", "Changes on wells without power data (no Hz / amps in the export)", nprows))
    S.append(("⚡", "Sudden changes", crows))
    tr = _group(r.get("trends", []), lambda x: x["well"])
    S.append(("📊", "Trend alerts (dashboard rules)", [
        (w, "", [f"{x['kind']}: {x['detail']}" for x in xs], isnew("trends", xs)) for w, xs in tr.items()]))
    sd_wells = {e["well"] for e in r.get("shutdowns", [])}
    sd = _group([x for x in r["sd"] if x[0] not in sd_wells], lambda x: x[0])
    S.append(("📋", "Shutdown reason changes", [
        (w, "", [f"{tg([y[2] for y in xs])(x[2])}  {str(x[3]).lstrip(chr(39))}" for x in xs], isnew("sd", xs))
        for w, xs in sd.items()]))
    dt = _group(r["dt"], lambda x: x[0])
    S.append(("⏱", "Downtime indicator changes", [
        (w, "", [f"{tg([y[2] for y in xs])(x[2])}  {x[3]:g}" for x in xs], isnew("dt", xs)) for w, xs in dt.items()]))
    S.append(("📈", "Sensor events (PIP + motor temp + vibration together)", [
        (x[0], f"{t(x[1])} – {t(x[2])}", [f"PIP {x[3]}", f"Motor temp {x[4]}", f"Vibration {x[5]}"],
         isnew("sensor", [x])) for x in r["sensor"]]))
    S.append(("↕️", "PIP and vibration start/stop changes", [
        (x[0], f"{x[1]} — {str(x[2]).split(' (')[0]}", [f"PIP {x[3]}", f"Vibration {x[4]}"],
         isnew("pipvib", [x])) for x in r["pipvib"]]))
    def chronic_new(w):
        return isnew("zero", [x for x in r["zero"] if x["well"] == w and x["whole_window"]]) or \
            isnew("frozen", [x for x in r.get("frozen", []) if x["well"] == w and x["whole_window"]])
    S.append(("🧰", "Long-standing gauge problems (whole period)", [
        (w, " · ".join(chronic[w]), [], chronic_new(w)) for w in sorted(chronic, key=str.upper)]))
    return [s for s in S if s[2]]


def _header(r):
    w = r.get("window") or ("", "")
    return f"Khalda ESP monitor — {nice(r['generated'])}", f"Data {nice(w[0])} → {nice(w[1])}"


GLANCE = [("Stopped now", "🛑", "stopped"), ("Shutdowns (stop → restart)", "🔁", "with shutdowns"),
          ("Missing from export", "❌", "missing"), ("No data at all (comms lost?)", "📡", "no data"),
          ("Readings lost", "❓", "readings lost"), ("Gauges reading 0 (running or no-power wells)", "0️⃣", "new zeros"),
          ("Frozen readings (same value for a long time)", "🧊", "frozen"),
          ("Trend alerts (dashboard rules)", "📊", "trend alerts"), ("Sudden changes", "⚡", "sudden changes"),
          ("Long-standing gauge problems (whole period)", "🧰", "long-standing")]


def glance(r, secs=None):
    """One line of counts: '🛑 2 stopped · 🔁 2 with shutdowns · ⚠️ 2 restart attempts · ...'."""
    n = {name: len(items) for _, name, items in (secs if secs is not None else sections(r))}
    out = []
    for name, emoji, label in GLANCE[:2]:
        if n.get(name):
            out.append(f"{emoji} {n[name]} {label}")
    tries = sum(len(e.get("attempts", [])) for e in r.get("shutdowns", []))
    if tries:
        out.append(f"⚠️ {tries} restart attempt" + ("s" if tries > 1 else ""))
    out += [f"{emoji} {n[name]} {label}" for name, emoji, label in GLANCE[2:] if n.get(name)]
    return " · ".join(out)


def _counts(r):
    n_new = len(r.get("new_keys") or [])
    flagged = {it[0] for _, _, items in sections(r) for it in items}
    return n_new, len(flagged), len(r["wells"])


def _flat(summary, details):
    return "; ".join([x for x in [summary] + list(details) if x])


def to_telegram(r):
    """The full Telegram summary (HTML). Use split_message() to send it in parts of <= 3800 chars."""
    e = html.escape
    title, win = _header(r)
    n_new, n_flag, n_all = _counts(r)
    secs = sections(r)
    head = [f"<b>🛢 {e(title)}</b>", e(win)]
    if not secs:
        head.append(f"✅ No issues found on {n_all} wells.")
        return "\n".join(head)
    head.append((f"{NEW} {n_new} new since the last report" if n_new else "Nothing new since the last report")
                + f" · {n_flag} of {n_all} wells flagged")
    head.append(glance(r, secs))
    blocks = ["\n".join(head)]
    for emoji, name, items in secs:
        lines = [f"<b>{emoji} {e(name)} ({len(items)})</b>"]
        if name == "Missing from export":
            lines.append(", ".join(f"<b>{e(w)}</b>{' ' + NEW if n else ''}" for w, _, _, n in items))
        else:
            for well, summary, details, isnew in items:
                lines.append(f"• <b>{e(well)}</b>{' ' + NEW if isnew else ''}" + (f" — {e(summary)}" if summary else ""))
                lines += [f"      {e(d)}" for d in details]
        blocks.append("\n".join(lines))
    blocks.append(f"✅ {max(n_all - n_flag, 0)} of {n_all} wells with nothing to flag.")
    return "\n\n".join(blocks)


def split_message(text, limit=TG_LIMIT):
    """Split at blank lines (between sections), then at line ends, so every part fits one Telegram message."""
    parts, cur = [], ""
    for block in text.split("\n\n"):
        pieces = [block]
        if len(block) > limit:
            pieces, buf = [], ""
            for line in block.split("\n"):
                if buf and len(buf) + len(line) + 1 > limit:
                    pieces.append(buf)
                    buf = ""
                buf = f"{buf}\n{line}" if buf else line[:limit]
            if buf:
                pieces.append(buf)
        for piece in pieces:
            if cur and len(cur) + len(piece) + 2 > limit:
                parts.append(cur)
                cur = ""
            cur = f"{cur}\n\n{piece}" if cur else piece
    if cur:
        parts.append(cur)
    return parts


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
             f"{n_new} new item(s) since the last report · {n_flag} well(s) flagged · {n_all} wells in total<br>"
             f"<b>{e(glance(r))}</b></p>"]
    secs = sections(r)
    if not secs:
        parts.append("<p>✅ No issues found.</p>")
    for emoji, name, items in secs:
        parts.append(f"<h2>{emoji} {e(name)} ({len(items)})</h2><table><tr><th>Well</th><th>Detail</th><th></th></tr>")
        for well, summary, details, isnew in items:
            text = "<br>".join(e(x) for x in [summary] + list(details) if x)
            parts.append(f"<tr><td><b>{e(well)}</b></td><td>{text}</td>"
                         f"<td class='new'>{'NEW' if isnew else ''}</td></tr>")
        parts.append("</table>")
    parts.append("<h2>All wells</h2><table><tr><th>Well</th><th>Status</th><th>Latest values</th></tr>")
    for w in r["wells"]:
        parts.append(f"<tr><td>{e(w['well'])}</td><td>{e(w['status'])}</td><td>{e(w['values'])}</td></tr>")
    parts.append("</table><p style='color:#6b7785'>Sent automatically by the ESP monitor bot. "
                 "Use /monitor in Telegram to pause, run now or change settings.</p></body></html>")
    return "".join(parts)


COLORS = {"red": "F8D7DA", "orange": "FFE5CC", "yellow": "FFF4C2", "green": "D9F2DF", "blue": "E3ECF8",
          "grey": "ECEEF1", "new": "FF9999", "head": "F3F3F3"}
SECTION_COLOR = {
    "Missing from export": "red", "Stopped now": "red", "Shutdowns (stop → restart)": "red",
    "No data at all (comms lost?)": "red", "Data gaps (data came back)": "orange", "Readings lost": "orange",
    "Gauges reading 0 (running or no-power wells)": "orange", "Frozen readings (same value for a long time)": "orange",
    "Trend alerts (dashboard rules)": "orange", "Changes on wells without power data (no Hz / amps in the export)": "yellow",
    "Sudden changes": "yellow", "Long-standing gauge problems (whole period)": "grey"}


def _paint(cells, color):
    fill = PatternFill("solid", fgColor=COLORS[color])
    for c in cells:
        c.fill = fill


def _status_color(status):
    s = (status or "").lower()
    if s.startswith("running"):
        return "green"
    if s.startswith("stopped") or s.startswith("missing"):
        return "red"
    if s.startswith("no power"):
        return "grey"
    return "orange"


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
    secs = sections(r)
    ws.append([win]); ws.append([glance(r, secs) or "No issues found"])
    ws["A3"].font = Font(bold=True)
    ws.append(["Section", "Well", "Detail", "New"])
    for c in ws[4]:
        c.fill, c.font = head, bold
    for emoji, name, items in secs:
        for well, summary, details, isnew in items:
            ws.append([name, well, _flat(summary, details), "NEW" if isnew else ""])
            row = ws[ws.max_row]
            _paint(row[:3], SECTION_COLOR.get(name, "blue"))
            if isnew:
                _paint(row[3:4], "new")
                row[3].font = Font(bold=True, color="9C0006")
    if not secs:
        ws.append(["No issues found", "", "", ""])
    for col, w in zip("ABCD", [34, 18, 90, 6]):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=5):
        row[2].alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A5"

    wsd = wb.create_sheet("Shutdowns", 1)
    new = set(r.get("new_keys") or [])
    wsd.append(["Well", "Type", "Start", "End", "Duration", "Reason", "Method", "Notes", "Ongoing", "New"])
    for c in wsd[1]:
        c.fill, c.font = head, bold
    freq, suspect = r.get("frequent_trips") or {}, set(r.get("power_suspect") or [])
    for x in r.get("shutdowns", []):
        att = x.get("attempts", [])
        notes = []
        if x["ongoing"] and x.get("data_end"):
            notes.append(f"data ends {x['data_end']}")
        if x.get("long"):
            notes.append("⏰ long shutdown")
        if len(att) >= 2:
            notes.append(f"{len(att)} restart attempts" + (", all failed" if x["ongoing"] else ""))
        if x.get("short_run_min"):
            notes.append(f"short run ({x['short_run_min']} min)")
        if x.get("backspin"):
            notes.append(f"backspin seen {x['backspin']}")
        if x.get("abnormal"):
            notes.append(f"abnormal restart: {x['abnormal']}")
        if x.get("power_missed"):
            notes.append("power data did not show it")
        if x["well"] in freq:
            notes.append(f"frequent trips ({freq[x['well']]})")
        reason = x["reason"] if x["reason"] and not x["reason"].startswith("vibration ≈ 0") else ""
        wsd.append([x["well"], "Shutdown", x["start"], x["end"] or "still stopped", f"{x['hours']:.1f} h",
                    reason or "no reason logged", x["method"], "; ".join(notes), "Yes" if x["ongoing"] else "",
                    "NEW" if key_of("shutdowns", x, r) in new else ""])
        _paint(wsd[wsd.max_row], "red" if x["ongoing"] else "green")
        for a in att:
            wsd.append([x["well"], "Restart attempt", a["start"], a["end"] or "still running at data end",
                        f"{a['minutes']} min", a["reason"] or "", a["source"], a["how"], "",
                        "NEW" if key_of("attempts", {"well": x["well"], **a}, r) in new else ""])
            _paint(wsd[wsd.max_row], "orange")
    for col, w in zip("ABCDEFGHIJ", [18, 16, 17, 17, 10, 34, 17, 60, 9, 6]):
        wsd.column_dimensions[col].width = w
    wsd.freeze_panes = "A2"

    ws2 = wb.create_sheet("All wells", 2)
    ws2.append(["Well", "Status", "Latest values"])
    for c in ws2[1]:
        c.fill, c.font = head, bold
    for w in r["wells"]:
        ws2.append([w["well"], w["status"], w["values"]])
        _paint(ws2[ws2.max_row][1:2], _status_color(w["status"]))
    for col, w in zip("ABC", [18, 40, 60]):
        ws2.column_dimensions[col].width = w
    ws2.freeze_panes = "A2"
    wb.save(path)
    return path
