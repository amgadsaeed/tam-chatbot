"""Turn an analyze() result into: a Telegram summary, an HTML email body and an Excel workbook."""
import html
import os
import re
import sys

from datetime import datetime, timedelta

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import scada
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
# Every section gets charts. Most urgent first, so a limit drops the least urgent wells; missing wells last, because
# ProductionLink may not have a chart for them.
CHART_SECTIONS = ("stopped", "restarted", "comms", "gaps", "lost", "nopower", "changes", "trends", "zero", "frozen", "sd", "dt",
                  "sensor", "pipvib", "chronic", "missing")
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
            if x.get("gauges_agree"):
                txt += f" · confirmed: {x['evidence']}"
            elif x.get("gauges_agree") is False:
                txt += f" · ⚠️ gauges do not confirm it: {x['evidence']}"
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

    def add(sec, well, time="", summary="", lines=(), is_new=False, last=False, items=()):
        n = now.get(well)
        S[sec].append({"well": well, "time": time or "", "items": list(items), "summary": summary, "lines": list(lines), "new": bool(is_new),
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
            isnew("outages", xs), True, xs)
    for w, xs in _group([x for x in r["lost"] if not (x["well"] in stopped and x["tag"] in POWER_TAGS)],
                        lambda x: x["well"]).items():
        f = fmt([x["last_seen"] for x in xs])
        add("lost", w, max(x["last_seen"] for x in xs), "",
            [f"{f(x['last_seen'])} last {x['tag']} reading" + (f": {x['value']} {x['unit']}" if x.get("value") else "")
             for x in sorted(xs, key=lambda x: x["last_seen"])], isnew("lost", xs), True, xs)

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
            add("nopower" if w in no_power else "changes", w, max(x["time"] for x in keep), "", lines,
                isnew("changes", keep), items=sorted(keep, key=lambda x: x["time"]))
    for w, xs in _group(r.get("trends", []), lambda x: x["well"]).items():
        lines = [f"{x['kind']}: {x['detail']}" + (f" → {value_now(x)}" if value_now(x) else "")
                 for x in sorted(xs, key=lambda x: x.get("time") or "9999")]
        add("trends", w, max((x.get("time") or "" for x in xs), default=""), "", lines, isnew("trends", xs), items=xs)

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
                                                            else ", ".join(x["tag"] for x in xs))], isnew("zero", xs), items=xs)
    for w, xs in _group([x for x in r.get("frozen", []) if not x["whole_window"]], lambda x: x["well"]).items():
        xs = sorted(xs, key=lambda x: x["since"])
        f = fmt([x["since"] for x in xs])
        add("frozen", w, xs[-1]["since"], "",
            [f"since {f(x['since'])} ({x['hours']:g} h): {x['tag']} stuck at {x['value']} {x['unit']}"
             + (" (sensor fault value)" if x.get("fault") else "") for x in xs], isnew("frozen", xs), items=xs)
    for w in chronic:
        add("chronic", w, "", " · ".join(chronic[w]), [],
            isnew("zero", [x for x in r["zero"] if x["well"] == w and x["whole_window"]])
            or isnew("frozen", [x for x in r.get("frozen", []) if x["well"] == w and x["whole_window"]]))

    # ---- shift-sds tables, only for wells the shutdown sections do not already cover
    for w, xs in _group([x for x in r["sd"] if x[0] not in by_well], lambda x: x[0]).items():
        f = fmt([x[2] for x in xs])
        add("sd", w, str(xs[-1][2]), "", [f"{f(x[2])}  {str(x[3]).lstrip(chr(39))}" for x in xs], isnew("sd", xs), items=xs)
    for w, xs in _group(r["dt"], lambda x: x[0]).items():
        f = fmt([x[2] for x in xs])
        add("dt", w, str(xs[-1][2]), "", [f"{f(x[2])}  {x[3]:g}" for x in xs], isnew("dt", xs), items=xs)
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
    """Wells that get a 1-day ProductionLink chart: every well named in any section, most urgent first."""
    secs = dict(sections(r))
    return list(dict.fromkeys(x["well"] for s in CHART_SECTIONS for x in secs.get(s, [])))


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


# ----------------------------------------------------------------------------------- one card per well
# group id -> (Telegram dot, title, bar color, tile color, tile label)
GROUPS = {
    "stopped": ("🔴", "Stopped now", "C62828", "FBE3E4", "stopped now"),
    "restarted": ("🟢", "Was down, running now", "2E7D32", "E2F3E5", "restarted"),
    "nodata": ("⚫", "No data", "455A64", "E3E7EA", "no data"),
    "look": ("🟠", "Needs a look", "E07B00", "FFEBD6", "need a look"),
    "trends": ("📈", "Slow trends", "1565C0", "E3ECF8", "slow trends"),
}
MAX_TRIES_SHOWN = 3


def _status_text(n, t, ref):
    """The badge without its symbol, plus how long the well has been down."""
    s = badge(n, t)
    s = s.split(" ", 1)[1] if s else ""
    a = _dt(n.get("since")) if (n or {}).get("code") == "stopped" else None
    if a and ref and ref > a:
        head, sep, rest = s.partition(",")
        s = f"{head} ({dur((ref - a).total_seconds() / 3600)}{'+' if n.get('from_start') else ''}){sep}{rest}"
    return s


def _reason_text(x, last_reason=""):
    reason = x["reason"] if x["reason"] and not x["reason"].startswith("vibration ≈ 0") else ""
    if not reason and x["ongoing"] and last_reason and not last_reason.startswith("vibration ≈ 0"):
        reason = last_reason
    return f"code {reason}" if reason.isdigit() else reason


def _down_events(events, last_reason="", still_down=False):
    """[(time, text)] for one well's stops, failed attempts and restarts. still_down: the last restart did not count."""
    out = []
    for i, x in enumerate(sorted(events, key=lambda e: e["start"])):
        verb = "Already stopped" if x.get("from_start") else "Stopped again" if i else "Stopped"
        why = _reason_text(x, last_reason) or "no reason logged"
        if x["method"] == "vibration + PIP":
            why += " (seen on the gauges" + (", power data did not show it)" if x.get("power_missed") else ")")
        out.append((x["start"], f"{verb} — {why}"))
        if x.get("backspin"):
            out.append((x["backspin"], "Backspin seen"))
        tries = [a for a in x.get("attempts", []) if a["end"]]
        if len(tries) > MAX_TRIES_SHOWN:
            why = next((a["reason"] for a in reversed(tries) if a["reason"]), "")
            out.append((tries[0]["start"], ("until", len(tries), tries[-1]["start"], why)))
        else:
            for a in tries:
                out.append((a["start"], "Restart attempt failed" + (f" after {a['minutes']} min" if a["minutes"] else "")
                            + (f" — {a['reason']}" if a["reason"] else "")))
        for a in x.get("attempts", []):
            if not a["end"]:
                out.append((a["start"], "Running again (too early to confirm)"))
        if not x["ongoing"] and still_down and x["end"] == max(e["end"] for e in events):
            out.append((x["end"], "The drive showed a run, but it is not confirmed (no amps, no gauges): still counted as stopped"))
        elif not x["ongoing"]:
            seen = x.get("restart_by") == "vibration + PIP"
            txt = f"Restarted after {dur(x['hours'])}"
            if x.get("short_run_min"):
                txt += f", ran only {x['short_run_min']} min"
            if x.get("gauges_agree"):
                txt += f" — {x['evidence']}"
            elif seen:
                txt += " — vibration back and PIP / Pd moved"
            elif x.get("gauges_agree") is False:
                txt += f" — power data only, the gauges do NOT confirm it ({x['evidence']})"
            elif "gauges_agree" in x:
                txt += " — power data only (no gauge readings to compare)"
            if x.get("abnormal"):
                txt += f" · abnormal: {x['abnormal']}"
            out.append((x["end"], txt))
    return out


def cards(r):
    """[(group id, [card])]: every well once, in its most important group, with everything that happened to it in time
    order. Cards are newest first. Card: well, status (dict), text (status in words), new, chart, lines, last, time."""
    new = set(r.get("new_keys") or [])
    ref = _dt(r.get("generated"))
    now = status_now(r)
    secs = dict(sections(r))
    values = {w["well"]: w.get("values", "") for w in r["wells"]}
    downs = _group(r.get("shutdowns", []), lambda x: x["well"])
    why = {x["well"]: x["reason"] for x in r["stopped"]}
    ev, fresh = {}, {}

    def put(w, time, text, is_new=False):
        ev.setdefault(w, []).append((str(time or "").replace("T", " ")[:16], text))
        fresh[w] = fresh.get(w, False) or bool(is_new)

    for sec in ("stopped", "restarted", "missing", "comms"):
        for x in secs.get(sec, []):
            fresh[x["well"]] = fresh.get(x["well"], False) or x["new"]
            ev.setdefault(x["well"], [])
    for w, xs in downs.items():
        n, end = now.get(w) or {}, max(x["end"] for x in xs)
        still = n.get("code") == "stopped" and not any(x["ongoing"] for x in xs) and str(n.get("since") or "") <= end
        for time, text in _down_events(xs, why.get(w, ""), still):
            put(w, time, text)
    for x in r["stopped"]:
        if x["well"] not in downs:
            put(x["well"], x["since"], f"Stopped — {x['reason'] or 'no reason logged'}")
        elif not any(e["ongoing"] for e in downs[x["well"]]) and x["since"] > max(e["end"] for e in downs[x["well"]]):
            put(x["well"], x["since"], f"Stopped again — {x['reason'] or 'no reason logged'}")
    for w, k in (r.get("frequent_trips") or {}).items():
        if w in downs:
            put(w, "", f"Frequent trips: {k} in this period")
    for w in r.get("power_suspect") or []:
        if w in downs:
            put(w, "", "The power data did not show a stop that the gauges showed")
    for x in secs.get("sd", []):
        for g in x["items"]:
            v = re.sub(r"\.0$", "", str(g[3]).lstrip("'"))
            if v != "0":                              # 0 = no reason
                put(x["well"], g[2], f"Shutdown reason logged: {'code ' if v.isdigit() else ''}{v}", x["new"])
    for x in secs.get("dt", []):
        for g in x["items"]:
            put(x["well"], g[2], f"Downtime indicator changed to {g[3]:g}", x["new"])
    for x in r["comms_lost"]:
        if x["last_seen"]:
            put(x["well"], x["last_seen"], "Last data received")
        else:
            put(x["well"], "", "No readings in the whole period")
    for x in secs.get("missing", []):
        put(x["well"], "", "No file in the ProductionLink export", x["new"])
    for x in secs.get("gaps", []):
        for g in x["items"]:
            put(x["well"], g["start"], ("gap", dur(g["hours"]), g["end"]), x["new"])
    for x in secs.get("lost", []):
        spell = []
        for g in sorted(x["items"], key=lambda g: g["last_seen"]) + [None]:
            if spell and (g is None or _dt(g["last_seen"]) - _dt(spell[0]["last_seen"]) > timedelta(minutes=5)):
                put(x["well"], spell[0]["last_seen"], "Readings lost. Last values: " + ", ".join(
                    s["tag"] + (f" {s['value']} {s['unit']}" if s.get("value") else "") for s in spell), x["new"])
                spell = []
            if g:
                spell.append(g)
    for sec in ("changes", "nopower"):
        for x in secs.get(sec, []):
            for g in x["items"]:
                txt = f"{g['tag']} {g['before']} → {g['after']} {g['unit']}"
                if g.get("last"):
                    seen = _dt(g.get("last_time"))
                    old = ref and seen and ref - seen > timedelta(minutes=45)
                    txt += f", {'last' if old else 'now'} {g['last']} {g['unit']}" + (
                        f" ({g['trend_now']})" if g.get("trend_now") else "")
                put(x["well"], g["time"], txt, x["new"])
    for x in secs.get("zero", []):
        tags = {g["tag"] for g in x["items"]}
        put(x["well"], x["time"], "Reads 0: " + ("all downhole gauges" if tags >= ALL_GAUGES else
                                                 ", ".join(g["tag"] for g in x["items"])), x["new"])
    for x in secs.get("frozen", []):
        for g in x["items"]:
            put(x["well"], g["since"], f"{g['tag']} stuck at {g['value']} {g['unit']} for {g['hours']:g} h"
                + (" (sensor fault value)" if g.get("fault") else ""), x["new"])
    for sec in ("sensor", "pipvib"):
        for x in secs.get(sec, []):
            put(x["well"], x["time"], " · ".join(re.sub(r"^\d\d:\d\d (– \S+: )?", "", d) for d in x["lines"]), x["new"])
    trend = {}
    for x in secs.get("trends", []):
        if (now.get(x["well"]) or {}).get("code") in ("stopped", "nodata", "missing"):
            continue                                  # the stop already explains it; it stays in the Excel file
        for g in x["items"]:
            if x["well"] in downs and g["kind"] in ("PIP rising", "PIP dropped"):
                continue                              # the stop or restart moved the PIP
            tail = f", now {g['last']}" if g.get("last") else ""
            trend.setdefault(x["well"], []).append(f"{g['kind']}: {g['detail']}{tail}")
        if x["well"] in ev:
            fresh[x["well"]] = fresh.get(x["well"], False) or x["new"]
        else:
            fresh[x["well"]] = x["new"]

    charts = r.get("charts") or {}
    G = {g: [] for g in GROUPS}
    for w in list(dict.fromkeys([*ev, *trend])):
        n = now.get(w) or {}
        code = n.get("code")
        g = "stopped" if code == "stopped" else "nodata" if code in ("nodata", "missing") else \
            "restarted" if w in downs and code in ("running", "restarting") else "look" if ev.get(w) else "trends"
        items = [x for _, x in sorted(enumerate(ev.get(w, [])), key=lambda kv: (kv[1][0], kv[0]))]
        days = {d.date() for d in (_dt(x[0]) for x in items) if d}
        t = nice if ref and days - {ref.date()} else (lambda x: _short(x, ref))
        lines = []
        for time, text in items:
            if isinstance(text, tuple) and text[0] == "gap":
                text = f"No data for {text[1]}, back at {t(text[2])}"
            elif isinstance(text, tuple):
                text = f"{text[1]} failed restart attempts until {t(text[2])}" + (f" — last: {text[3]}" if text[3] else "")
            lines.append((t(time) if time else "", text))
        lines += [("", x) for x in trend.get(w, [])]
        last = items[-1][0] if items else ""
        time = {"stopped": n.get("since"), "restarted": n.get("restarted") or n.get("since"),
                "nodata": n.get("no_data_since")}.get(g) or last
        G[g].append({"well": w, "status": n, "text": _status_text(n, lambda x: _short(x, ref), ref),
                     "new": fresh.get(w, False), "chart": charts.get(w, ""), "lines": lines,
                     "last": "" if code == "missing" else values.get(w, ""), "time": str(time or "")})
    for rows in G.values():
        rows.sort(key=lambda x: x["well"].upper())
        rows.sort(key=lambda x: x["time"].replace("T", " "), reverse=True)
    return [(g, rows) for g, rows in G.items() if rows]


def long_standing(r):
    """[(problem, 'WELL, WELL (STOPPED), ...')] — gauge problems that last the whole period, one line per problem."""
    now = status_now(r)
    mark = {"stopped": " (STOPPED)", "nodata": " (NO DATA)"}
    out = {}

    def put(what, w):
        name = w + mark.get((now.get(w) or {}).get("code"), "")
        if name not in out.setdefault(what, []):
            out[what].append(name)
    for w, xs in _group([x for x in r["zero"] if x["whole_window"]], lambda x: x["well"]).items():
        tags = [x["tag"] for x in xs]
        put("All downhole gauges read 0" if set(tags) >= ALL_GAUGES else f"{', '.join(tags)} read{'s' if len(tags) == 1 else ''} 0", w)
    for x in r.get("frozen", []):
        if x["whole_window"]:
            put(f"{x['tag']} stuck at {x['value']} {x['unit']}" + (" (sensor fault value)" if x.get("fault") else ""), x["well"])
    for w in r.get("unjudged", []):
        put("No power data and no running vibration, so running or stopped cannot be told", w)
    return [(k, ", ".join(v)) for k, v in sorted(out.items(), key=lambda kv: -len(kv[1]))]


def new_count(r):
    """How many wells of the report carry something new."""
    return sum(x["new"] for _, rows in cards(r) for x in rows)


def _failed_charts(r):
    out = []
    for head, taken in (("Charts not captured: ", False), ("Charts not complete: ", True)):
        by = {}
        for w, why in (r.get("charts_failed") or {}).items():
            if (w in (r.get("charts") or {})) == taken:
                by.setdefault(why, []).append(w)
        if by:
            out.append(head + "; ".join(f"{', '.join(ws)} ({why})" for why, ws in by.items()))
    return ". ".join(out)


def _header(r):
    w = r.get("window") or ("", "")
    return f"{r.get('company') or 'Khalda'} ESP monitor — {nice(r['generated'])}", f"Data {nice(w[0])} → {nice(w[1])}"


def _quote(lines, expandable=False, limit=3000):
    """Lines in Telegram quote blocks, each short enough to stay whole when the message is split."""
    out, cur = [], []
    for x in lines:
        if cur and sum(len(y) + 1 for y in cur) + len(x) > limit:
            out.append(cur)
            cur = []
        cur.append(x[:limit])
    if cur:
        out.append(cur)
    tag = "<blockquote expandable>" if expandable else "<blockquote>"
    return [tag + "\n".join(c) + "</blockquote>" for c in out]


def to_telegram(r):
    """The Telegram summary (HTML): one block per well, details in quote blocks. Send it with split_message()."""
    e = html.escape
    title, win = _header(r)
    G, chronic = cards(r), long_standing(r)
    n_new = sum(x["new"] for _, rows in G for x in rows)
    head = [f"<b>🛢 {e(title)}</b>", f"{e(win)} · {len(r['wells'])} wells"]
    if not G and not chronic:
        return "\n".join(head + ["✅ No issues found."])
    head += [f"{GROUPS[g][0]} <b>{len(rows)}</b> {GROUPS[g][4]}" for g, rows in G]
    head.append(f"{NEW} <b>{n_new}</b> with something new" if n_new else "Nothing new since the last report")
    blocks = ["\n".join(head)]
    for g, rows in G:
        dot, name = GROUPS[g][:2]
        top = f"<b>{dot} {e(name).upper()} ({len(rows)})</b>"
        if g == "trends":
            text = [f"<b>{e(x['well'])}</b>{' ' + NEW if x['new'] else ''} — " + e("; ".join(d for _, d in x["lines"])) for x in rows]
            quotes = _quote(text, True)
            blocks += [top + "\n" + quotes[0]] + quotes[1:]
            continue
        for i, x in enumerate(rows):
            body = [(f"<b>{e(t)}</b> " if t else "") + e(d) for t, d in x["lines"]]
            if x["last"] and g in ("stopped", "restarted"):
                body.append(f"<i>Now: {e(x['last'])}</i>")
            quotes = _quote(body) or [""]
            line = f"{dot} <b>{e(x['well'])}</b>{' ' + NEW if x['new'] else ''}{' 📷' if x['chart'] else ''}\n{e(x['text'])}"
            blocks.append((top + "\n\n" if i == 0 else "") + line + "\n" + quotes[0])
            blocks += quotes[1:]
    if chronic:
        quotes = _quote([f"<b>{e(k)}:</b> {e(v)}" for k, v in chronic], True)
        blocks += ["<b>🧰 LONG-STANDING GAUGE PROBLEMS</b>\n" + quotes[0]] + quotes[1:]
    if _failed_charts(r):
        blocks.append("📷 " + e(_failed_charts(r)))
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


CHART_W = 900      # width of a chart in the email


def chart_id(well):
    """The name that links a chart in the email text to its picture. Plain letters and digits for any well name."""
    return f"chart-{well.encode().hex()}@esp-monitor"


SHEET_PIC = "sheet-rows@esp-monitor"


def _sheet_html(r, td, table, font):
    """The SCADA sheet part of the email: checks done, changes cell by cell (Column | Now | Change to), questions with
    their answers, a picture of the rows, and the points found by the all-column check."""
    e = html.escape
    recs, notes, checks = r.get("sheet") or [], r.get("sheet_notes") or [], r.get("sheet_checks") or []
    points = r.get("sheet_points") or []
    title = lambda t: f"<p style='{font}margin:20px 0 8px'><b>{e(t)}</b></p>"  # noqa: E731
    new = lambda x: td("NEW" if x.get("new") else "", "color:#b42318;font-weight:600;")  # noqa: E731
    box = "padding:8px 10px;"

    def proof(x):
        out = [e(x["why"])]
        if x.get("quote"):
            out.append(f"<span style='color:#6b7785'>“{e(x['quote'])}”</span>")
        if x["state"]:
            out.append(f"<b>{e(x['state'])}</b>")
        if x.get("remark"):
            out.append(f"⚠️ BEACON wrote: “{e(x['remark'])}”")
        out += [f"Comment in the sheet, {e(c)}" for c in x.get("comments") or []]
        return "<br><br>".join(out)

    def cell_rows(x):
        """[(column, now, change to)] of one change or answer; the row is named when there are several."""
        cs = scada.changes(x)
        many = len({c["where"] for c in cs}) > 1
        return [((f"{e(c['where'])}<br>" if many else "") + e(c["col"]), e(c["old"]), e(c["new"])) for c in cs]

    def head_text(x):
        head, more = scada.told(x)
        return f"<b>{e(head)}</b>" + "".join(f"<br>• {e(m)}" for m in more)

    red, green = box + "color:#b42318;", box + "background:#fff3b0;color:#17692f;font-weight:600;"
    plain, asks = [x for x in recs if not x.get("choices")], [x for x in recs if x.get("choices")]
    parts = []
    if checks:
        parts.append(f"<p style='{font}margin:4px 0 8px'><b>Checks done this run</b></p>")
        for c in checks:                          # what was checked, then each detail on its own line
            head, *more = c.split(" — ")
            parts.append(f"<p style='{font}margin:0 0 12px'>✅ <b>{e(head)}</b>" + "".join(
                f"<br>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{e(m)}" for m in more) + "</p>")
    if plain or checks:                           # neither: the check failed, and "0 changes" would read as all good
        parts.append(title(f"Recommended changes ({len(plain)})"))
    if plain:
        body = []
        for x in plain:
            cs = cell_rows(x)
            span = f" rowspan='{len(cs)}'" if len(cs) > 1 else ""
            first = td(head_text(x), box).replace("<td", "<td" + span, 1)
            last = [td(proof(x), box).replace("<td", "<td" + span, 1), new(x).replace("<td", "<td" + span, 1)]
            if not cs:                            # nothing the bot could write: to look at by hand
                first = td(head_text(x), box).replace("<td", "<td colspan='4'", 1)
                body.append((first, *last))
            for i, (col, now, to) in enumerate(cs):
                mid = (td(col, box), td(now, red), td(to, green))
                body.append((first, *mid, *last) if i == 0 else mid)
        parts.append(table(("Where", "Column", "Now", "Change to", "Why", ""), body))
        parts.append(f"<p style='{font}'>Nothing is changed by itself. Send /sheet to the Telegram bot to apply or ignore each one.</p>")
    elif checks:
        parts.append(f"<p style='{font}'>No changes found by these checks.</p>")
    if asks:
        parts.append(title(f"❓ Questions: more than one answer is possible ({len(asks)})"))
        body = []
        for x in asks:
            text = []
            for letter, c in zip("ABCDEFGH", x["choices"]):
                text.append(f"<b>{letter}.</b> {e(c['label'])}" + "".join(
                    f"<br>&nbsp;&nbsp;&nbsp;&nbsp;{col}: <span style='color:#b42318'>{now}</span> → <b style='color:#17692f'>{to}</b>" for col, now, to in cell_rows(c)))
            text.append(f"<b>{'ABCDEFGH'[len(x['choices'])]}.</b> Leave the sheet as it is")
            body.append((td(head_text(x), box), td("<br><br>".join(text), box), td(proof(x), box), new(x)))
        parts.append(table(("Question", "Answers", "Why", ""), body))
        parts.append(f"<p style='{font}'>Choose with the buttons in Telegram (send /sheet): the bot then writes exactly what the answer says.</p>")
    px = r.get("sheet_pic_px")
    if px:
        w = min(CHART_W, px[0])
        parts.append(f"<p style='{font}margin:16px 0 4px'><b>📋 The rows in the sheet now</b></p><p style='{font}margin:0'>"
                     f"<img src='cid:{SHEET_PIC}' width='{w}' height='{round(w * px[1] / px[0])}' alt='Rows of the SCADA sheet' "
                     f"style='width:{w}px;max-width:100%;height:auto;border:1px solid #d9dee3'></p>")
    if points:
        fresh = [p for p in points if p.get("new")]
        if fresh:
            parts.append(title(f"🔎 Points to look at, from all columns ({len(fresh)} new)"))
            parts.append(table(("Row", "Well", "Column", "Now", "Problem"), [
                tuple(td(e(p[k] or "-")) for k in ("where", "well", "col", "now", "problem")) for p in fresh]))
        old = len(points) - len(fresh)
        if old:
            parts.append(f"<p style='{font}'>🔎 {old} point(s) from earlier reports are still in the sheet. "
                         "To see them: send /sheet to the Telegram bot and press “Points to look at”.</p>")
    return parts + [f"<p style='{font}color:#6b7785'>{e(x)}</p>" for x in notes]


FONT = "font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1f2933;"


def page(parts):
    """A whole email out of its parts."""
    return (f"<html><head><meta charset='utf-8'></head><body style='{FONT}'>" + "".join(parts)
            + f"<p style='{FONT}color:#6b7785'>Sent automatically by the ESP monitor bot. "
              "Use /monitor in Telegram to pause, run now or change settings.</p></body></html>")


def to_html(r):
    return page(body(r))


def body(r):
    """The report of one company, as a list of parts: one small table per section (Well | Detail | NEW), as wide as its text, then all wells.
    The font is on every cell because Outlook does not pass the page font on to tables."""
    e = html.escape
    title, win = _header(r)
    secs = sections(r)
    flagged = len({x["well"] for _, rows in secs for x in rows})
    ref = _dt(r.get("generated"))
    font = FONT
    cell = font + "border:1px solid #d9dee3;padding:4px 8px;text-align:left;vertical-align:top;"

    def td(text, style=""):
        return f"<td style='{cell}{style}'>{text}</td>"

    def table(names, rows):
        head = "".join(f"<th bgcolor='#f3f5f7' style='{cell}background:#f3f5f7'>{x}</th>" for x in names)
        return (f"<table cellspacing='0' cellpadding='0' style='border-collapse:collapse'><tr>{head}</tr>"
                + "".join(f"<tr>{''.join(c)}</tr>" for c in rows) + "</table>")

    def status(n):
        """The status in words, colored. No colored dots: Outlook prints them black."""
        text = _status_text(n, lambda x: _short(x, ref), ref)
        return f"<b style='color:#{STATUS_INK.get((n or {}).get('code'), '6B4E00')}'>{e(text)}</b>" if text else ""

    def story(lines):
        """Without what the status and the NEW column already say, and only the last attempts of a long series."""
        lines = [re.sub(r"— (\d+)(?=$| )", r"— code \1", x.replace(f" {NEW}", "")) for x in lines if not x.startswith("🔴 still")]
        tries = [i for i, x in enumerate(lines) if "restart attempt →" in x]
        hide = tries[:-MAX_TRIES_SHOWN]
        return [f"⚠️ {len(hide)} earlier restart attempt(s) failed too (listed in the Excel file)" if i == hide[-1] else x
                for i, x in enumerate(lines) if i not in hide[:-1]] if hide else lines

    h2 = lambda text: f"<h2 style='{font}font-size:16px;margin:18px 0 4px'>{e(text)}</h2>"  # noqa: E731
    parts = [f"<h1 style='{font}font-size:20px'>🛢 {e(title)}</h1><p style='{font}'>{e(win)}<br>"
             f"{new_count(r)} well(s) with something new · {flagged} well(s) flagged · {len(r['wells'])} wells in total"
             + (f"<br><b>{e(glance(r, secs))}</b>" if secs else "") + "</p>"]
    parts += [f"<p style='{font}'><b>⚠️ {e(x)}</b></p>" for x in r.get("warnings") or []]
    if not secs:
        parts.append(f"<p style='{font}'>✅ No issues found.</p>")
    shown = set()
    for sec, rows in secs:
        emoji, name = SECTIONS[sec][:2]
        lines, charts = [], []
        for x in rows:
            text = [status(x["status"])] if sec != "missing" else []
            text += [e(d) for d in [x["summary"], *story(x["lines"])] if d]
            if x["last"]:
                text.append(f"<span style='color:#6b7785'>Latest: {e(x['last'])}</span>")
            lines.append((td(f"<b>{e(x['well'])}</b>" + (" 📷" if x["chart"] else ""), "white-space:nowrap;"),
                          td("<br>".join(t for t in text if t)),
                          td("NEW" if x["new"] else "", "color:#b42318;font-weight:600;")))
        parts.append(h2(f"{emoji} {name} ({len(rows)})") + table(("Well", "Detail", ""), lines))
        for x in rows:                            # each chart once, under the first table that names the well
            if x["chart"] and x["well"] not in shown:
                shown.add(x["well"])
                px = (r.get("chart_px") or {}).get(x["well"])     # Outlook stretches a picture without its height
                high = f" height='{round(CHART_W * px[1] / px[0])}'" if px else ""
                charts.append(f"<p style='{font}margin:12px 0 4px'>📷 <b>{e(x['well'])}</b> — {status(x['status'])}</p>"
                              f"<p style='{font}margin:0'><img src='cid:{chart_id(x['well'])}' width='{CHART_W}'{high} "
                              f"alt='{e(x['well'])} chart' style='width:{CHART_W}px;max-width:100%;height:auto;border:1px solid #d9dee3'></p>")
        parts += charts
    foot = ([e(_failed_charts(r))] if _failed_charts(r) else []) + (
        ["📷 = the well has a ProductionLink 1 D chart in this email."] if r.get("charts") else [])
    if foot:
        parts.append(f"<p style='{font}'>{'<br>'.join(foot)}</p>")
    parts.append(h2("All wells") + table(("Well", "Status", "Latest values"), [
        (td(f"<b>{e(w['well'])}</b>", "white-space:nowrap;"), td(status(n) or e(w["status"])), td(e(w["values"])))
        for w, n, _ in _all_wells(r)]))
    if r.get("sheet") or r.get("sheet_notes") or r.get("sheet_checks"):      # last on purpose: it is not about the wells
        parts.append(h2("📋 SCADA sheet"))
        parts += _sheet_html(r, td, table, font)
    return parts


STATUS_INK = {"stopped": "C62828", "running": "2E7D32", "restarting": "8A6D00", "nodata": "37474F", "missing": "37474F",
              "unknown": "6B4E00"}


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
    secs, G = sections(r), cards(r)
    ws.append([title]); ws["A1"].font = Font(bold=True, size=13)
    ws.append([" · ".join([win] + [f"⚠️ {x}" for x in r.get("warnings") or []])]); ws.append([glance(r, secs) or "No issues found"])
    ws["A3"].font = bold
    ws.append(["Group", "Well", "Status now", "What happened (oldest to newest)", "Latest values", "Chart attached", "New"])
    for c in ws[4]:
        c.fill, c.font = head, bold
    tint = {"stopped": "red", "restarted": "green", "nodata": "dark", "look": "orange", "trends": "blue"}
    for g, rows in G:
        for x in rows:
            ws.append([GROUPS[g][1], x["well"], x["text"], "\n".join(f"{t}  {d}" if t else d for t, d in x["lines"]),
                       x["last"], x["chart"], "NEW" if x["new"] else ""])
            row = ws[ws.max_row]
            _paint(row[:3], tint[g])
            row[1].font = bold
            if x["new"]:
                _paint(row[6:7], "new")
                row[6].font = red_bold
    for k, v in long_standing(r):
        ws.append(["Long-standing gauge problem", "", "", f"{k}: {v}"])
        _paint(ws[ws.max_row][:3], "grey")
    if not G and not long_standing(r):
        ws.append(["No issues found"])
    _finish(ws, [27, 17, 34, 90, 44, 22, 7], 4)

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
        if x.get("evidence"):
            notes.append(("gauges confirm the restart: " if x.get("gauges_agree") else "gauges do NOT confirm the restart: ") + x["evidence"])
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

    wsx = wb.create_sheet("Details", 3)
    wsx.append(["Section", "Time", "Well", "Status now", "What happened", "Latest values", "New"])
    for c in wsx[1]:
        c.fill, c.font = head, bold
    values = {w["well"]: w.get("values", "") for w in r["wells"]}
    for sec, rows in secs:
        _, name, color, _ = SECTIONS[sec]
        for x in rows:
            wsx.append([name, nice(x["time"]), x["well"], x["badge"],
                        "\n".join(([x["summary"]] if x["summary"] else []) + x["lines"]),
                        values.get(x["well"], ""), "NEW" if x["new"] else ""])
            row = wsx[wsx.max_row]
            _paint(row[:6], color)
            _paint(row[3:4], _badge_color(x["status"]))
            row[2].font = bold
            if x["new"]:
                _paint(row[6:7], "new")
                row[6].font = red_bold
    _finish(wsx, [30, 13, 17, 34, 80, 44, 7])
    wb.save(path)
    return path
