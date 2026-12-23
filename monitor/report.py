"""Turn an analyze() result into: a Telegram summary, an HTML email body and an Excel workbook."""
import html
import os
import sys

from datetime import datetime, timedelta

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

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
    """'2 min' under an hour, otherwise '6.2 h'."""
    return f"{max(1, round(hours * 60))} min" if hours < 1 else f"{hours:.1f} h"


def _group(items, keyf):
    out = {}
    for x in items:
        out.setdefault(keyf(x), []).append(x)
    return out


POWER_TAGS = {"Hz", "Motor Amps", "Output Amps"}
ALL_GAUGES = {"PIP", "Pd", "Motor Temp", "Intake Temp", "Vib X", "Vib Y"}

# id -> (emoji, title, color, short label for the counts line)
SECTIONS = {
    "stopped": ("🛑", "Stopped now", "red", "stopped now"),
    "restarted": ("🔁", "Shut down, then restarted", "green", "restarted"),
    "missing": ("❌", "Missing from export", "red", "missing"),
    "comms": ("📡", "No data at all (comms lost?)", "red", "no data"),
    "gaps": ("📶", "Data gaps (data came back)", "orange", "data gaps"),
    "lost": ("❓", "Readings lost", "orange", "readings lost"),
    "changes": ("⚡", "Sudden changes", "yellow", "sudden changes"),
    "nopower": ("🔌", "Changes on wells without power data (no Hz / amps in the export)", "yellow", "changes without power data"),
    "trends": ("📊", "Trend alerts (dashboard rules)", "orange", "trend alerts"),
    "zero": ("0️⃣", "Gauges reading 0 (running or no-power wells)", "orange", "new zeros"),
    "frozen": ("🧊", "Frozen readings (same value for a long time)", "orange", "frozen"),
    "sd": ("📋", "Shutdown reason changes", "blue", ""),
    "dt": ("⏱", "Downtime indicator changes", "blue", ""),
    "sensor": ("📈", "Sensor events (PIP + motor temp + vibration together)", "blue", ""),
    "pipvib": ("↕️", "PIP and vibration start/stop changes", "blue", ""),
    "chronic": ("🧰", "Long-standing gauge problems (whole period)", "grey", "long-standing"),
}
CHART_SECTIONS = ("comms", "gaps", "lost", "nopower", "changes")   # plus every well with restart attempts
CODE_COLOR = {"stopped": "red", "restarting": "yellow", "running": "green", "nodata": "dark", "missing": "dark", "unknown": "grey"}
CODE_ORDER = {"stopped": 0, "restarting": 1, "nodata": 2, "missing": 3, "unknown": 4, "running": 5}


# ----------------------------------------------------------------------------------- the well's state now
def status_now(r):
    """{well: status dict from the analysis}, with a fallback for wells that carry none."""
    out = {w["well"]: dict(w["now"]) for w in r["wells"] if w.get("now")}
    lines = {w["well"]: w for w in r["wells"]}
    names = set(lines) | {x["well"] for k in ("stopped", "shutdowns", "comms_lost") for x in r.get(k, [])}
    stopped = {x["well"]: x for x in r["stopped"]}
    comms = {x["well"]: x for x in r["comms_lost"]}
    for w in names - set(out):
        ev = [e for e in r.get("shutdowns", []) if e["well"] == w]
        if w in stopped or (ev and ev[-1]["ongoing"]):
            out[w] = {"code": "stopped", "since": ev[-1]["start"] if ev and ev[-1]["ongoing"] else stopped[w]["since"]}
        elif w in comms:
            out[w] = {"code": "nodata", "no_data_since": comms[w]["last_seen"]}
        elif ev:
            out[w] = {"code": "running", "restarted": ev[-1]["end"]}
        elif w in lines and lines[w].get("running"):
            out[w] = {"code": "running"}
        elif w in lines:
            g = lines[w].get("guess", "")
            out[w] = {"code": "running", "how": "vibration"} if g.startswith("looks running") else \
                {"code": "unknown", "maybe": "stopped" if g.startswith("looks stopped") else ""}
    for w in r["missing_wells"]:
        out[w] = {"code": "missing"}
    return out


def badge(n, t):
    """'🔴 STOPPED since 11:21', '🟢 RUNNING (restarted 10:50)', '⚫ NO DATA since 11:33 (was running)' ..."""
    if not n:
        return ""
    code = n["code"]
    if code == "stopped":
        s = "🔴 STOPPED" + (f" since {'before ' if n.get('from_start') else ''}{t(n['since'])}" if n.get("since") else "")
        return s + (f", no data since {t(n['no_data_since'])}" if n.get("no_data_since") else "")
    if code == "running":
        extra = [f"restarted {t(n['restarted'])}"] if n.get("restarted") else []
        if n.get("how"):
            extra.append("seen from vibration" if n["how"] == "vibration" else n["how"])
        return "🟢 RUNNING" + (f" ({', '.join(extra)})" if extra else "")
    if code == "restarting":
        return "🟡 JUST RESTARTED" + (f" at {t(n['since'])}" if n.get("since") else "") + " (too early to confirm)"
    if code == "nodata":
        s = "⚫ NO DATA" + (f" since {t(n['no_data_since'])}" if n.get("no_data_since") else " in this period")
        return s + (" (was running)" if n.get("was") == "running" else "")
    if code == "missing":
        return "❌ NOT IN EXPORT"
    return "🟠 LOOKS STOPPED (vibration ≈ 0)" if n.get("maybe") == "stopped" else "⚪ UNKNOWN (no power data)"


def _badge_color(n):
    return "orange" if n and n.get("maybe") == "stopped" else CODE_COLOR.get((n or {}).get("code"), "grey")


# ----------------------------------------------------------------------------------- one well's shutdown story
def _story(w, events, r, t, new, last_reason="", restarting=False):
    """The well's stops, restart attempts and restarts as [(time, text, is_new)], oldest first."""
    out = []
    events = sorted(events, key=lambda e: e["start"])
    for i, x in enumerate(events):
        k_new = key_of("shutdowns", x, r) in new
        reason = x["reason"] if x["reason"] and not x["reason"].startswith("vibration ≈ 0") else ""
        if not reason and x["ongoing"] and last_reason and not last_reason.startswith("vibration ≈ 0"):
            reason = last_reason
        why = reason or "no reason logged"
        if not reason or x["method"] == "vibration + PIP":
            why += " (seen from " + ("vibration + PIP" if x["method"] == "vibration + PIP" else "power data") + ")"
        if x.get("power_missed"):
            why += " — power data did not show it"
        verb = "already stopped" if x.get("from_start") else "stopped again" if i else "stopped"
        out.append((x["start"], f"⏹ {t(x['start'])} {verb} — {why}", k_new and x["ongoing"]))
        if x.get("backspin"):
            out.append((x["backspin"], f"↩️ {t(x['backspin'])} backspin seen", False))
        for a in x.get("attempts", []):
            src = {"vibration + PIP": "seen from vibration + PIP", "power data": "seen from power data"}.get(a["source"], "")
            if not a["end"]:
                txt = f"⚠️ {t(a['start'])} restart attempt → still running at data end ({a['minutes']} min)"
            elif a["source"] == "shutdown reason":
                txt = f"⚠️ {t(a['start'])} restart attempt → tripped"
            else:
                txt = f"⚠️ {t(a['start'])} restart attempt → {a['how']} {t(a['end'])} ({a['minutes']} min)"
            txt += f" — {a['reason'] or src}" if (a["reason"] or src) else ""
            out.append((a["start"], txt, key_of("attempts", {"well": w, **a}, r) in new))
        if x["ongoing"] and restarting:
            pass                                  # its last line is the restart attempt that is still running
        elif x["ongoing"]:
            end = x.get("data_end") or r["generated"]
            out.append((end, f"🔴 still stopped at {t(end)} (last data) — down {dur(x['hours'])}"
                        + (" ⏰" if x.get("long") else ""), False))
        else:
            txt = f"▶️ {t(x['end'])} restarted — was down {dur(x['hours'])}"
            if x.get("short_run_min"):
                txt += f" · ⚠️ short run ({x['short_run_min']} min)"
            if x.get("abnormal"):
                txt += f" · ⚠️ abnormal restart: {x['abnormal']}"
            out.append((x["end"], txt, k_new))
    return [x for _, x in sorted(enumerate(out), key=lambda kv: (kv[1][0], kv[0]))]


def sections(r):
    """[(id, rows)] in reading order. A row: well, time (its latest event), summary, lines (oldest first), last
    (latest values), new, status, badge, chart. Rows are newest first."""
    new = set(r.get("new_keys") or [])
    ref = _dt(r.get("generated"))
    t = lambda x: _short(x, ref)  # noqa: E731
    now = status_now(r)
    values = {w["well"]: w.get("values", "") for w in r["wells"]}
    charts = r.get("charts") or {}
    S = {k: [] for k in SECTIONS}

    def fmt(times):
        """Time format for one well's list: with the date on every line if any line is from another day."""
        days = {d.date() for d in map(_dt, times) if d}
        return nice if ref and days - {ref.date()} else t

    def isnew(sec, items):
        return any(key_of(sec, x, r) in new for x in items)

    def add(sec, well, time="", summary="", lines=(), is_new=False, last=False):
        n = now.get(well)
        S[sec].append({"well": well, "time": time or "", "summary": summary, "lines": list(lines), "new": bool(is_new),
                       "status": n or {}, "badge": badge(n, t), "chart": charts.get(well, ""),
                       "last": values.get(well, "") if last else ""})

    def value_now(x):
        """'now 1231 psi', or 'last reading 1231 psi at 11:16' when it is not fresh."""
        if not x.get("last"):
            return ""
        v = x["last"] + (f" {x['unit']}" if x.get("unit") else "")
        seen = _dt(x.get("last_time"))
        if ref and seen and ref - seen > timedelta(minutes=45):
            return f"last reading {v} at {t(x['last_time'])}"
        return f"now {v}"

    # ---- shutdowns: stopped now / restarted
    freq, suspect = r.get("frequent_trips") or {}, set(r.get("power_suspect") or [])
    no_power = set(r.get("no_power_wells") or [])
    by_well = _group(r.get("shutdowns", []), lambda x: x["well"])
    stopped = {x["well"]: x for x in r["stopped"]}
    for w in list(dict.fromkeys(list(stopped) + list(by_well))):
        xs = by_well.get(w, [])
        story = _story(w, xs, r, fmt([v for x in xs for v in (x["start"], x["end"], x.get("data_end"))]), new,
                       stopped.get(w, {}).get("reason", ""), (now.get(w) or {}).get("code") == "restarting")
        flags = [is_n for _, _, is_n in story]
        some = any(flags) and not all(flags)
        lines = [txt + (f" {NEW}" if is_n and some else "") for _, txt, is_n in story]
        notes = []
        tried = [x for x in xs if len(x.get("attempts", [])) >= 2]
        if tried:
            n = len(tried[-1]["attempts"])
            notes.append(f"🔁 {n} restart attempts, all failed" if tried[-1]["ongoing"]
                         else f"🔁 {n} failed restart attempts before it restarted")
        if w in freq:
            notes.append(f"⚠️ frequent trips ({freq[w]})")
        if w in suspect:
            notes.append("⚠️ power data suspect (it did not show a stop)")
        up = (now.get(w) or {}).get("code") == "restarting"
        ongoing = xs[-1] if xs and xs[-1]["ongoing"] and not up else None
        if w in stopped or ongoing:
            if not ongoing:          # stopped by the motor status only
                x = stopped[w]
                lines.append("⏹ " + (f"{t(x['since'])} " if x["since"] else "") + f"stopped — {x['reason'] or 'no reason logged'}")
            is_n = any(flags) or (w in stopped and isnew("stopped", [stopped[w]]))
            add("stopped", w, ongoing["start"] if ongoing else stopped[w]["since"], " · ".join(notes), lines, is_n, True)
        else:
            add("restarted", w, xs[-1]["end"] or now[w].get("since") or xs[-1].get("data_end"), " · ".join(notes), lines, any(flags), True)

    # ---- data problems
    for w in r["missing_wells"]:
        add("missing", w, is_new=key_of("missing", w, r) in new)
    for x in r["comms_lost"]:
        add("comms", x["well"], x["last_seen"], "" if x["last_seen"] else "no readings in the export period",
            [f"{t(x['last_seen'])} last data received ({x['hours']:g} h ago)"] if x["last_seen"] else [],
            isnew("comms_lost", [x]), True)
    # after a well's last real reading only status texts may still arrive: that is not "data came back"
    silent_from = {x["well"]: x["last_seen"] or "0" for x in r["comms_lost"]}
    for w, xs in _group([x for x in r.get("outages", []) if x["start"] < silent_from.get(x["well"], "9999")],
                        lambda x: x["well"]).items():
        f = fmt([v for x in xs for v in (x["start"], x["end"])])
        add("gaps", w, max(x["end"] for x in xs), "",
            [f"{f(x['start'])} → {f(x['end'])} no data ({dur(x['hours'])})" for x in sorted(xs, key=lambda x: x["start"])],
            isnew("outages", xs), True)
    for w, xs in _group([x for x in r["lost"] if not (x["well"] in stopped and x["tag"] in POWER_TAGS)],
                        lambda x: x["well"]).items():
        f = fmt([x["last_seen"] for x in xs])
        add("lost", w, max(x["last_seen"] for x in xs), "",
            [f"{f(x['last_seen'])} last {x['tag']} reading" + (f": {x['value']} {x['unit']}" if x.get("value") else "")
             for x in sorted(xs, key=lambda x: x["last_seen"])], isnew("lost", xs), True)

    # ---- sudden changes: hide what a stop/start already explains, and Output Amps when Motor Amps is shown
    stop_wells = set(stopped) | {x["well"] for x in r["events"]} | set(by_well)
    spans = {}
    for e in r.get("shutdowns", []):
        a, b = _dt(e["start"]), _dt(e["end"] or e.get("data_end") or r.get("generated"))
        if a and b:
            spans.setdefault(e["well"], []).append((a - timedelta(minutes=15), b + timedelta(minutes=30)))
    in_sd = lambda x: any(a <= (_dt(x["time"]) or a) <= b for a, b in spans.get(x["well"], []))  # noqa: E731
    for w, xs in _group([x for x in r["changes"] if not in_sd(x)], lambda x: x["well"]).items():
        tags = {x["tag"] for x in xs}
        keep = [x for x in xs if not (w in stop_wells and x["tag"] in POWER_TAGS)
                and not (x["tag"] == "Output Amps" and "Motor Amps" in tags)]
        lines, f = [], fmt([x["time"] for x in keep])
        for x in sorted(keep, key=lambda x: x["time"]):
            v = value_now(x)
            lines.append(f"{f(x['time'])} {x['tag']} {x['before']} → {x['after']} {x['unit']} ({x['delta']})"
                         + (f" → {v}" + (f" ({x['trend_now']})" if x.get("trend_now") else "") if v else ""))
        if keep:
            add("nopower" if w in no_power else "changes", w, max(x["time"] for x in keep), "", lines, isnew("changes", keep))
    for w, xs in _group(r.get("trends", []), lambda x: x["well"]).items():
        lines = [f"{x['kind']}: {x['detail']}" + (f" → {value_now(x)}" if value_now(x) else "")
                 for x in sorted(xs, key=lambda x: x.get("time") or "9999")]
        add("trends", w, max((x.get("time") or "" for x in xs), default=""), "", lines, isnew("trends", xs))

    # ---- gauges: recent problems in detail, whole-period ones on one line per well
    chronic = {}
    for w, xs in _group([x for x in r["zero"] if x["whole_window"]], lambda x: x["well"]).items():
        tags = {x["tag"] for x in xs}
        chronic.setdefault(w, []).append(
            "reads 0: " + ("all downhole gauges" if tags >= ALL_GAUGES else ", ".join(x["tag"] for x in xs)))
    for w, xs in _group([x for x in r.get("frozen", []) if x["whole_window"]], lambda x: x["well"]).items():
        chronic.setdefault(w, []).append("frozen: " + ", ".join(
            f"{x['tag']} {x['value']} {x['unit']}" + (" (fault)" if x.get("fault") else "") for x in xs))
    for w in r.get("unjudged", []):
        chronic.setdefault(w, []).append("cannot judge shutdowns (no power data, vibration never shows running)")
    for w, xs in _group([x for x in r["zero"] if not x["whole_window"]], lambda x: x["well"]).items():
        tags = {x["tag"] for x in xs}
        since = min(x["since"] for x in xs)
        add("zero", w, since, "", [f"since {t(since)}: " + ("all downhole gauges" if tags >= ALL_GAUGES
                                                            else ", ".join(x["tag"] for x in xs))], isnew("zero", xs))
    for w, xs in _group([x for x in r.get("frozen", []) if not x["whole_window"]], lambda x: x["well"]).items():
        xs = sorted(xs, key=lambda x: x["since"])
        f = fmt([x["since"] for x in xs])
        add("frozen", w, xs[-1]["since"], "",
            [f"since {f(x['since'])} ({x['hours']:g} h): {x['tag']} stuck at {x['value']} {x['unit']}"
             + (" (sensor fault value)" if x.get("fault") else "") for x in xs], isnew("frozen", xs))
    for w in chronic:
        add("chronic", w, "", " · ".join(chronic[w]), [],
            isnew("zero", [x for x in r["zero"] if x["well"] == w and x["whole_window"]])
            or isnew("frozen", [x for x in r.get("frozen", []) if x["well"] == w and x["whole_window"]]))

    # ---- shift-sds tables, only for wells the shutdown sections do not already cover
    for w, xs in _group([x for x in r["sd"] if x[0] not in by_well], lambda x: x[0]).items():
        f = fmt([x[2] for x in xs])
        add("sd", w, str(xs[-1][2]), "", [f"{f(x[2])}  {str(x[3]).lstrip(chr(39))}" for x in xs], isnew("sd", xs))
    for w, xs in _group(r["dt"], lambda x: x[0]).items():
        f = fmt([x[2] for x in xs])
        add("dt", w, str(xs[-1][2]), "", [f"{f(x[2])}  {x[3]:g}" for x in xs], isnew("dt", xs))
    for x in r["sensor"]:
        if x[0] not in by_well:
            add("sensor", x[0], str(x[1]), "", [f"{t(x[1])} – {t(x[2])}: PIP {x[3]}", f"Motor temp {x[4]}",
                                                f"Vibration {x[5]}"], isnew("sensor", [x]))
    for x in r["pipvib"]:
        if x[0] not in by_well:
            add("pipvib", x[0], str(x[1]), "", [f"{t(x[1])} {str(x[2]).split(' (')[0]}: PIP {x[3]}",
                                                f"Vibration {x[4]}"], isnew("pipvib", [x]))

    out = []
    for sec, rows in S.items():
        rows.sort(key=lambda x: x["well"].upper())
        rows.sort(key=lambda x: x["time"].replace("T", " "), reverse=True)      # newest first
        if rows:
            out.append((sec, rows))
    return out


def chart_wells(r):
    """Wells that get a 1-day ProductionLink chart: restart attempts, no data, gaps, readings lost, changes."""
    secs = dict(sections(r))
    tried = {e["well"] for e in r.get("shutdowns", []) if e.get("attempts")}
    out = [x["well"] for s in ("stopped", "restarted") for x in secs.get(s, []) if x["well"] in tried]
    out += [x["well"] for s in CHART_SECTIONS for x in secs.get(s, [])]
    return list(dict.fromkeys(out))


def _header(r):
    w = r.get("window") or ("", "")
    return f"Khalda ESP monitor — {nice(r['generated'])}", f"Data {nice(w[0])} → {nice(w[1])}"


def glance(r, secs=None):
    """One line of counts: '🛑 2 stopped now · 🔁 1 restarted · ⚠️ 2 restart attempts · ...'."""
    n = {sec: len(rows) for sec, rows in (secs if secs is not None else sections(r))}
    out = [f"{SECTIONS[s][0]} {n[s]} {SECTIONS[s][3]}" for s in ("stopped", "restarted") if n.get(s)]
    tries = sum(len(e.get("attempts", [])) for e in r.get("shutdowns", []))
    if tries:
        out.append(f"⚠️ {tries} restart attempt" + ("s" if tries > 1 else ""))
    out += [f"{SECTIONS[s][0]} {n[s]} {SECTIONS[s][3]}" for s in SECTIONS
            if s not in ("stopped", "restarted") and n.get(s) and SECTIONS[s][3]]
    return " · ".join(out)


def new_count(r, secs=None):
    """How many rows of the report are new (what the reader sees marked NEW)."""
    return sum(x["new"] for _, rows in (secs if secs is not None else sections(r)) for x in rows)


def _counts(r, secs):
    return new_count(r, secs), len({x["well"] for _, rows in secs for x in rows}), len(r["wells"])


def _charts_note(r):
    bad = r.get("charts_failed") or {}
    return "📷 Charts not captured: " + "; ".join(f"{w} ({why})" for w, why in bad.items()) if bad else ""


def to_telegram(r):
    """The full Telegram summary (HTML). Use split_message() to send it in parts of <= 3800 chars."""
    e = html.escape
    title, win = _header(r)
    secs = sections(r)
    n_new, n_flag, n_all = _counts(r, secs)
    head = [f"<b>🛢 {e(title)}</b>", e(win)]
    if not secs:
        head.append(f"✅ No issues found on {n_all} wells.")
        return "\n".join(head)
    head.append((f"{NEW} {n_new} new since the last report" if n_new else "Nothing new since the last report")
                + f" · {n_flag} of {n_all} wells flagged · newest first")
    head.append(glance(r, secs))
    blocks = ["\n".join(head)]
    for sec, rows in secs:
        emoji, name = SECTIONS[sec][:2]
        lines = [f"<b>{emoji} {e(name)} ({len(rows)})</b>"]
        if sec == "missing":
            lines.append(", ".join(f"<b>{e(x['well'])}</b>{' ' + NEW if x['new'] else ''}" for x in rows))
        else:
            for x in rows:
                lines.append(f"• <b>{e(x['well'])}</b>{' ' + NEW if x['new'] else ''}"
                             + (f" — {e(x['badge'])}" if x["badge"] else "") + (" 📷" if x["chart"] else "")
                             + (f" — {e(x['summary'])}" if x["summary"] else ""))
                lines += [f"      {e(d)}" for d in x["lines"]]
                if x["last"]:
                    lines.append(f"      Latest: {e(x['last'])}")
        blocks.append("\n".join(lines))
    if _charts_note(r):
        blocks.append(e(_charts_note(r)))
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


COLORS = {"red": "F8D7DA", "orange": "FFE5CC", "yellow": "FFF4C2", "green": "D9F2DF", "blue": "E3ECF8",
          "grey": "ECEEF1", "dark": "CFD4DA", "new": "FF9999", "head": "F3F3F3"}


def _all_wells(r):
    """[(well line, status dict, badge)], stopped wells first, then no data, unknown, running."""
    now, ref = status_now(r), _dt(r.get("generated"))
    rows = [(w, now.get(w["well"]) or {}, badge(now.get(w["well"]), lambda x: _short(x, ref))) for w in r["wells"]]
    return sorted(rows, key=lambda x: (CODE_ORDER.get(x[1].get("code"), 4), x[0]["well"].upper()))


def to_html(r):
    """Email body. Styles are inline because mail programs drop style sheets."""
    title, win = _header(r)
    secs = sections(r)
    n_new, n_flag, n_all = _counts(r, secs)
    e = html.escape
    ref = _dt(r.get("generated"))
    td = "border:1px solid #d9dee3;padding:6px 8px;text-align:left;vertical-align:top;"
    tag = lambda text, color: (f"<span style='background:#{COLORS[color]};padding:2px 6px;font-weight:600'>"  # noqa: E731
                               f"{e(text)}</span>") if text else ""
    table = "<table cellspacing='0' style='border-collapse:collapse;width:100%;max-width:1000px;table-layout:fixed;font-size:13px'>"
    width = {"Time": 95, "Well and status now": 230, "Latest values": 210, "Well": 150, "Status now": 330}
    th = lambda *names: "<tr>" + "".join(  # noqa: E731
        f"<th style='{td}background:#f3f5f7" + (f";width:{width[x]}px" if x in width and x != names[-1] or x == "Latest values" and len(names) > 3
                                                 else "") + f"'>{x}</th>" for x in names) + "</tr>"
    parts = ["<html><body style='font-family:Segoe UI,Arial,sans-serif;color:#1f2933;font-size:14px'>",
             f"<h1 style='font-size:20px;margin:0 0 6px'>🛢 {e(title)}</h1><p style='margin:0 0 10px'>{e(win)}<br>"
             f"{n_new} new item(s) since the last report · {n_flag} of {n_all} wells flagged<br>"
             f"<b>{e(glance(r, secs))}</b></p>",
             "".join(f"<p style='margin:0 0 10px;padding:6px 8px;background:#{COLORS['orange']}'>⚠️ {e(x)}</p>"
                     for x in r.get("warnings") or []),
             "<p style='margin:0 0 6px;color:#52606d'>Newest first in every table. Inside a well, events run from oldest "
             "to newest. The status under each well name is its state at the end of the data."
             + (" 📷 = 1-day chart attached to this email." if r.get("charts") else "") + "</p>"]
    if not secs:
        parts.append("<p>✅ No issues found.</p>")
    for sec, rows in secs:
        emoji, name, color, _ = SECTIONS[sec]
        parts.append(f"<h2 style='font-size:16px;margin:20px 0 6px;padding:6px 8px;background:#{COLORS[color]};"
                     f"max-width:984px'>{emoji} {e(name)} ({len(rows)})</h2>")
        if sec == "missing":
            parts.append("<p style='margin:4px 8px'>" + ", ".join(
                f"<b>{e(x['well'])}</b>" + (" " + tag("NEW", "new") if x["new"] else "") for x in rows) + "</p>")
            continue
        last = any(x["last"] for x in rows)
        timed = sec != "chronic"
        parts.append(table + th(*(["Time"] if timed else []), "Well and status now", "What happened",
                                *(["Latest values"] if last else [])))
        for x in rows:
            text = "<br>".join(([f"<b>{e(x['summary'])}</b>" if x["lines"] else e(x["summary"])] if x["summary"] else [])
                               + [e(d) for d in x["lines"]])
            cells = [f"<td style='{td}white-space:nowrap'>{e(_short(x['time'], ref)) or '—'}</td>"] if timed else []
            cells.append(f"<td style='{td}'><b>{e(x['well'])}</b>"
                         + (" 📷" if x["chart"] else "") + (" " + tag("NEW", "new") if x["new"] else "")
                         + f"<br>{tag(x['badge'], _badge_color(x['status']))}</td>")
            cells.append(f"<td style='{td}'>{text}</td>")
            if last:
                cells.append(f"<td style='{td}'>{e(x['last'])}</td>")
            parts.append("<tr>" + "".join(cells) + "</tr>")
        parts.append("</table>")
    if _charts_note(r):
        parts.append(f"<p>{e(_charts_note(r))}</p>")
    parts.append("<h2 style='font-size:16px;margin:20px 0 6px'>All wells</h2>" + table + th("Well", "Status now", "Latest values"))
    why = {x["well"]: x["reason"] for x in r["stopped"]}
    for w, n, b in _all_wells(r):
        parts.append(f"<tr><td style='{td}'>{e(w['well'])}</td><td style='{td}'>{tag(b or w['status'], _badge_color(n))}"
                     + (f"<br>{e(why[w['well']])}" if why.get(w["well"]) else "") + "</td>"
                     f"<td style='{td}'>{e(w['values'])}</td></tr>")
    parts.append("</table><p style='color:#6b7785'>Sent automatically by the ESP monitor bot. "
                 "Use /monitor in Telegram to pause, run now or change settings.</p></body></html>")
    return "".join(parts)


def _paint(cells, color):
    fill = PatternFill("solid", fgColor=COLORS[color])
    for c in cells:
        c.fill = fill


def _finish(ws, widths, header_row=1):
    """Column widths, wrapped text with a fitting row height, frozen header and filter buttons."""
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=header_row + 1):
        need = 1
        for c, w in zip(row, widths):
            c.border = Border(*[Side(style="thin", color="C4CAD0")] * 4)
            c.alignment = Alignment(wrap_text=True, vertical="top")
            need = max(need, sum(1 + int(len(x) * 0.95 // w) for x in str(c.value or "").split("\n")))
        ws.row_dimensions[row[0].row].height = min(15 * need + 2, 400)
    ws.freeze_panes = f"A{header_row + 1}"
    if ws.max_row > header_row:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(widths))}{ws.max_row}"


def to_xlsx(r, path):
    d = {"sd": r["sd"], "dt": r["dt"], "sensor": r["sensor"], "pipvib": r["pipvib"]}
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        sds_make_xlsx.main(d, path)
    wb = openpyxl.load_workbook(path)
    head = PatternFill("solid", fgColor="F3F3F3")
    bold, red_bold = Font(bold=True), Font(bold=True, color="9C0006")

    ws = wb.create_sheet("Summary", 0)
    title, win = _header(r)
    secs = sections(r)
    ws.append([title]); ws["A1"].font = Font(bold=True, size=13)
    ws.append([" · ".join([win] + [f"⚠️ {x}" for x in r.get("warnings") or []])]); ws.append([glance(r, secs) or "No issues found"])
    ws["A3"].font = bold
    ws.append(["Section", "Time", "Well", "Status now", "What happened", "Latest values", "Chart attached", "New"])
    for c in ws[4]:
        c.fill, c.font = head, bold
    values = {w["well"]: w.get("values", "") for w in r["wells"]}
    for sec, rows in secs:
        _, name, color, _ = SECTIONS[sec]
        for x in rows:
            ws.append([name, nice(x["time"]), x["well"], x["badge"],
                       "\n".join(([x["summary"]] if x["summary"] else []) + x["lines"]),
                       values.get(x["well"], ""), x["chart"], "NEW" if x["new"] else ""])
            row = ws[ws.max_row]
            _paint(row[:7], color)
            _paint(row[3:4], _badge_color(x["status"]))
            row[2].font = bold
            if x["new"]:
                _paint(row[7:8], "new")
                row[7].font = red_bold
    if not secs:
        ws.append(["No issues found"])
    _finish(ws, [30, 13, 17, 34, 80, 44, 22, 7], 4)

    wsd = wb.create_sheet("Shutdowns", 1)
    new = set(r.get("new_keys") or [])
    now, ref = status_now(r), _dt(r.get("generated"))
    wsd.append(["Well", "Well status now", "Type", "Start", "End", "Duration", "Reason", "Method", "Notes", "Ongoing", "New"])
    for c in wsd[1]:
        c.fill, c.font = head, bold
    freq = r.get("frequent_trips") or {}
    rows = []
    for x in r.get("shutdowns", []):
        att = x.get("attempts", [])
        n = now.get(x["well"])
        b = badge(n, lambda v: _short(v, ref))
        notes = []
        if x["ongoing"] and x.get("data_end"):
            notes.append(f"data ends {x['data_end']}")
        if x.get("from_start"):
            notes.append("already stopped when the data starts")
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
        rows.append(("red" if x["ongoing"] else "green", n,
                     [x["well"], b, "Shutdown", x["start"], x["end"] or "still stopped", dur(x["hours"]),
                      reason or "no reason logged", x["method"], "; ".join(notes), "Yes" if x["ongoing"] else "",
                      "NEW" if key_of("shutdowns", x, r) in new else ""]))
        for a in att:
            rows.append(("orange", n, [x["well"], b, "Restart attempt", a["start"], a["end"] or "still running at data end",
                                       f"{a['minutes']} min", a["reason"] or "", a["source"], a["how"], "",
                                       "NEW" if key_of("attempts", {"well": x["well"], **a}, r) in new else ""]))
    for color, n, vals in sorted(rows, key=lambda x: x[2][3], reverse=True):       # newest first
        wsd.append(vals)
        row = wsd[wsd.max_row]
        _paint(row[:10], color)
        _paint(row[1:2], _badge_color(n))
        if vals[-1]:
            _paint(row[10:11], "new")
            row[10].font = red_bold
    _finish(wsd, [18, 30, 16, 17, 17, 10, 32, 17, 50, 10, 7])

    ws2 = wb.create_sheet("All wells", 2)
    ws2.append(["Well", "Status now", "Latest values", "Detail"])
    for c in ws2[1]:
        c.fill, c.font = head, bold
    for w, n, b in _all_wells(r):
        ws2.append([w["well"], b or w["status"], w["values"], w["status"]])
        _paint(ws2[ws2.max_row][1:2], _badge_color(n))
    _finish(ws2, [18, 42, 60, 44])
    wb.save(path)
    return path
