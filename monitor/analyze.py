"""Analyse one ProductionLink company export zip (Facility Parameters, Raw, one Excel per well).

analyze(zip_path, expected_wells, prev, limits, now) -> dict  (see README in docs/MONITOR_SETUP.md)

Finds: wells missing from the export, stopped wells and motor stop/start events, readings that went
silent (or a whole well that went silent), gauges stuck at 0 on running wells, sudden changes,
plus the existing shift-sds tables (Last SD / downtime / sensor events / PIP-vibration changes).
`now` and all timestamps are naive Cairo local time.
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
from datetime import datetime

import pandas as pd

_SDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shiftsds")
if _SDS not in sys.path:
    sys.path.insert(0, _SDS)
import common as sds_common  # noqa: E402
from monitor import shutdowns as SD  # noqa: E402
import last_sd as sds_last_sd  # noqa: E402
import sensor_events as sds_sensor  # noqa: E402

# Live tags: display name -> column-name prefix (matched case-insensitively, before the [unit])
LIVE_TAGS = {
    "Motor Amps": "Pwr-Motor Amps Ph B",
    "Output Amps": "Pwr-Output Amps Ph B",
    "Hz": "Status-Hz",
    "PIP": "Press-Pump Intake",
    "Pd": "Press-Pump Discharge",
    "Motor Temp": "Temp-Motor",
    "Intake Temp": "Temp-Pump Intake",
    "Vib X": "Vib-Pump X axis",
    "Vib Y": "Vib-Pump Y axis",
}
UNITS = {"Motor Amps": "A", "Output Amps": "A", "Hz": "Hz", "PIP": "psi", "Pd": "psi",
         "Motor Temp": "°F", "Intake Temp": "°F", "Vib X": "G", "Vib Y": "G"}
GAUGE_TAGS = ["PIP", "Pd", "Motor Temp", "Intake Temp", "Vib X", "Vib Y"]

DEFAULT_LIMITS = {
    "amps_pct": 15.0,     # sudden change in amps, % of the value before
    "hz": 2.0,
    "pip": 100.0,
    "pd": 150.0,
    "temp": 10.0,         # motor and intake temperature, °F
    "vib": 0.3,
    "silent_min": 45,     # a reading is "lost" after this many minutes without a value...
    "silent_x_interval": 6,  # ...or 6x its normal logging interval, whichever is longer
    "zero_min": 5,        # a gauge reading exactly 0 (2+ readings, this many minutes) on a running well
    "frozen_min": 60,     # same exact value for this long (5+ readings) = frozen reading
    "frozen_temp_min": 480,  # intake temperature changes slowly: needs 8 h
}
DEFAULT_LIMITS.update(SD.DEFAULTS)   # dashboard shutdown / trend rules (adjustable with /monitor_set)
FROZEN_TAGS = ["PIP", "Pd", "Motor Temp", "Intake Temp", "Vib X", "Vib Y", "Motor Amps", "Output Amps"]
POWER = ("Hz", "Motor Amps", "Output Amps")
FAULT_TEMP_F = 14.0   # -10 °C: the value gauges report when the temperature sensor has failed
_LIMIT_KEY = {"Motor Amps": "amps_pct", "Output Amps": "amps_pct", "Hz": "hz", "PIP": "pip", "Pd": "pd",
              "Motor Temp": "temp", "Intake Temp": "temp", "Vib X": "vib", "Vib Y": "vib"}


def _quiet(fn, *a):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a)


os.environ.setdefault("SDS_SINGLE_PROCESS", "1")   # no process pool inside the bot (fork safety)


def _files(zip_path):
    try:
        return sds_common.collect_files(zip_path)
    except SystemExit as e:                       # the shift-sds helpers exit on empty input
        raise ValueError(f"The export has no readable well files ({e}).") from None


def wells_in_zip(zip_path):
    return [sds_common.well_name(f) for f in _files(zip_path)]


def _norm(name):
    n = " ".join(str(name).upper().split())
    return re.sub(r"^(ESP|HPUMP|HPS)_", "", n)


def _col(df, prefix):
    p = prefix.lower()
    return next((c for c in df.columns if c.lower().split("[")[0].strip() == p), None) or \
        next((c for c in df.columns if c.lower().startswith(p)), None)


def _series(df, ts, col):
    if not col:
        return pd.Series(dtype=float)
    s = pd.Series(pd.to_numeric(df[col], errors="coerce").values, index=pd.DatetimeIndex(df[ts]))
    s = s.dropna()
    return s[~s.index.duplicated(keep="last")]


def _text(df, ts, col):
    if not col:
        return pd.Series(dtype=object)
    vals = [("" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()) for v in df[col]]
    s = pd.Series(vals, index=pd.DatetimeIndex(df[ts]), dtype=object)
    return s[(s != "") & (s.str.lower() != "nan")]


def _fmt(v, tag):
    if tag in ("Vib X", "Vib Y"):
        return f"{v:.2f}"
    return f"{v:.0f}" if abs(v) >= 100 else f"{v:.1f}"


def _t(ts):
    return pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M")


def _changes(well, tag, s, limits):
    """Biggest sudden change of the latest episode: 30-min median vs the 2 h before (5-min steps)."""
    if len(s) < 20:
        return None
    s5 = s.resample("5min").median().dropna()
    if len(s5) < 12:
        return None
    s5 = s5.asfreq("5min")
    after = s5.rolling(6, min_periods=3).median()
    before = s5.shift(6).rolling(24, min_periods=6).median()
    if tag in ("Motor Amps", "Output Amps"):
        dev = (after - before) / before.where(before.abs() > 1) * 100
    else:
        dev = after - before
    lim = limits[_LIMIT_KEY[tag]]
    hit = dev[dev.abs() >= lim].dropna()
    if hit.empty:
        return None
    # last episode: consecutive hits; take its largest deviation
    gaps = hit.index.to_series().diff() > pd.Timedelta(minutes=15)
    ep = hit[gaps.cumsum() == gaps.cumsum().iloc[-1]]
    t = ep.abs().idxmax()
    b, a = float(before[t]), float(after[t])
    unit = "%" if tag in ("Motor Amps", "Output Amps") else UNITS[tag]
    # the time it started: first 5-min level past the middle between before and after, near the biggest deviation
    near = s5[(s5.index >= t - pd.Timedelta(minutes=60)) & (s5.index <= t)].dropna()
    mid = (a + b) / 2
    back = near[(near < mid) if a > b else (near > mid)]
    past = near if back.empty else near[near.index > back.index[-1]]
    start = past.index[0] if len(past) else t - pd.Timedelta(minutes=25)
    return {"well": well, "tag": tag, "time": _t(start),
            "before": _fmt(b, tag), "after": _fmt(a, tag), "unit": UNITS[tag],
            "delta": f"{float(ep[t]):+.0f}{unit}" if unit == "%" else f"{a - b:+.{2 if 'Vib' in tag else 0}f} {unit}",
            "direction": "up" if a > b else "down", "b": b, "a": a}


def _trend_now(before, after, last):
    """Where a reading is now, compared with its level before and after a sudden change."""
    if after == before:
        return ""
    back = (last - before) / (after - before)          # 0 = back at the old level, 1 = still at the new one
    if back < -0.25:
        return "now below its old level" if last < before else "now above its old level"
    if back <= 0.25:
        return "back to normal"
    if back < 0.75:
        return "partly back"
    return "still high" if after > before else "still low"


TREND_TAG = {"PIP rising": "PIP", "PIP dropped": "PIP", "PIP below 200 psi": "PIP", "Vibration above 2 G": "Vib X",
             "Vibration doubled": "Vib X", "Motor temp rising": "Motor Temp"}


def _status_now(running, stopped, comms, last_ev, no_power, stale_since, guess):
    """The well's state at the end of the data, used everywhere in the report:
    code running / restarting / stopped / nodata / unknown, plus since, restarted, no_data_since, was, how."""
    n = {"code": "unknown", "since": "", "restarted": "", "no_data_since": "", "was": "", "how": "", "maybe": ""}
    if comms:
        n["no_data_since"] = comms["last_seen"]
    if stopped:
        return {**n, "code": "stopped", "since": stopped["since"], "from_start": bool(stopped.get("from_start"))}
    if comms and not comms["last_seen"]:
        return {**n, "code": "nodata"}
    if last_ev and last_ev["ongoing"] and not comms:      # running again, but for too short a time to call it a restart
        tries = last_ev.get("attempts") or []
        return {**n, "code": "restarting", "since": tries[-1]["start"] if tries and not tries[-1]["end"] else ""}
    if last_ev and last_ev["end"]:
        n["restarted"] = last_ev["end"]
    looks = "running" if guess.startswith("looks running") else "stopped" if guess.startswith("looks stopped") else ""
    by_gauges = no_power or stale_since
    if not by_gauges:
        state = "running" if running else "unknown"
    elif looks == "stopped":
        state = "unknown"
        n["maybe"] = "stopped"
    elif looks == "running" or (no_power and n["restarted"]):
        state, n["how"] = "running", "vibration"
    elif stale_since and running:
        state, n["how"] = "running", f"power data until {stale_since}"
    else:
        state = "unknown"
    if comms:
        return {**n, "code": "nodata", "was": state}
    return {**n, "code": state}


def _analyze_well(well, df, ts, now, limits):
    out = {"lost": [], "comms": None, "zero": [], "frozen": [], "stopped": None, "events": [], "changes": [],
           "shutdowns": [], "outages": [], "trends": [], "unjudged": False, "frequent": 0, "power_suspect": False}
    now = pd.Timestamp(now)
    series = {tag: _series(df, ts, _col(df, pre)) for tag, pre in LIVE_TAGS.items()}
    have = {t: s for t, s in series.items() if len(s)}
    motor = _text(df, ts, _col(df, "Status-Motor"))
    reason = _text(df, ts, _col(df, "Shutdown-Current SD Reason"))
    last_sd = _text(df, ts, _col(df, "Shutdown-Last Shutdown Reason"))

    # running state now
    running = None
    if len(motor):
        lv = motor.iloc[-1].lower()
        running = True if "run" in lv else False if "stop" in lv else None
    drive = [t for t in POWER if t in have]
    no_power = not drive
    if running is None and drive:
        running = any(have[t].iloc[-1] > 1 for t in drive)
    elif running and drive and all(have[t].iloc[-1] <= 1 for t in drive):
        running = False

    # The shutdown engine reads power data AND gauges in time order, so it knows the latest state. An old
    # "Stopped" in Status-Motor must not win over a restart the gauges showed later (KHR-C201, 23 Dec).
    info = SD.shutdown_events(well, df, ts, now, limits)
    last_ev = info["events"][-1] if info["events"] else None
    amps_after = last_ev and any(have[t].iloc[-1] > 5 and _t(have[t].index[-1]) >= last_ev["end"]
                                 for t in ("Motor Amps", "Output Amps") if t in have)
    if running is False and info["judged"] and last_ev and not last_ev["ongoing"] and \
            (last_ev["restart_by"] == "vibration + PIP" or last_ev["gauges_agree"] or amps_after) and \
            not (len(motor) and "run" in motor.iloc[-1].lower()):
        running = True

    # motor stop/start events in the window
    if len(motor):
        m = motor.str.lower().map(lambda v: "run" if "run" in v else "stop" if "stop" in v else None).dropna()
        m = m[m != m.shift()]
        for t, v in m.iloc[1:].items():
            out["events"].append({"well": well, "time": _t(t), "event": "Started" if v == "run" else "Stopped"})

    if running is False:
        since = motor[motor.str.lower().str.contains("stop")]
        since_t = None
        if len(motor):
            runs = motor.str.lower().str.contains("run")
            last_run = runs[runs].index.max() if runs.any() else None
            since_t = since[since.index > last_run].index.min() if last_run is not None else (since.index.min() if len(since) else None)
        why = next((x.iloc[-1] for x in (reason, last_sd) if len(x) and x.iloc[-1].lower() not in ("normal", "no error")), "")
        out["stopped"] = {"well": well, "since": _t(since_t) if since_t is not None and not pd.isna(since_t) else "",
                          "reason": why}

    # silent tags / whole-well comms loss
    silent, last_seen = [], None
    for tag, s in have.items():
        lt = s.index[-1]
        last_seen = lt if last_seen is None or lt > last_seen else last_seen
        step = s.index.to_series().diff().median() if len(s) > 2 else pd.Timedelta(minutes=5)
        gap = max(pd.Timedelta(minutes=limits["silent_min"]), step * limits["silent_x_interval"])
        if now - lt > gap:
            silent.append((tag, lt))
    if not have:
        out["comms"] = {"well": well, "last_seen": "", "hours": None}
    elif len(silent) == len(have):
        out["comms"] = {"well": well, "last_seen": _t(last_seen),
                        "hours": round((now - last_seen).total_seconds() / 3600, 1)}
    else:
        out["lost"] = [{"well": well, "tag": t, "last_seen": _t(lt), "value": _fmt(float(have[t].iloc[-1]), t),
                        "unit": UNITS[t],
                        "hours": round((now - lt).total_seconds() / 3600, 1)} for t, lt in silent]

    # gauges stuck at exactly 0 on a running well, or on a well whose power data is not in the export
    if running or (running is None and no_power):
        for tag in GAUGE_TAGS:
            s = have.get(tag)
            if s is None or s.iloc[-1] != 0:
                continue
            nz = s[s != 0]
            since = s.index[0] if nz.empty else s[s.index > nz.index[-1]].index[0]
            n_zero = int((s.index >= since).sum())
            if nz.empty or (n_zero >= 2 and s.index[-1] - since >= pd.Timedelta(minutes=limits["zero_min"])):
                out["zero"].append({"well": well, "tag": tag, "since": _t(since),
                                    "whole_window": bool(nz.empty)})

    # frozen readings: the exact same non-zero value for a long time (Hz is left out: fixed speed is normal)
    silent_tags = {t for t, _ in silent}
    zero_tags = {z["tag"] for z in out["zero"]}
    for tag in FROZEN_TAGS:
        s = have.get(tag)
        if s is None or len(s) < 5 or tag in silent_tags or tag in zero_tags or s.iloc[-1] == 0:
            continue
        if running is False and tag in POWER:
            continue
        diff = s[s != s.iloc[-1]]
        since = s.index[0] if diff.empty else s[s.index > diff.index[-1]].index[0]
        n = int((s.index >= since).sum())
        fault = tag in ("Motor Temp", "Intake Temp") and abs(float(s.iloc[-1]) - FAULT_TEMP_F) < 0.05
        need = limits["frozen_temp_min"] if tag == "Intake Temp" and not fault else limits["frozen_min"]
        span = s.index[-1] - since
        if n >= 5 and span >= pd.Timedelta(minutes=need):
            out["frozen"].append({"well": well, "tag": tag, "value": _fmt(float(s.iloc[-1]), tag),
                                  "unit": UNITS[tag], "since": _t(since), "whole_window": bool(diff.empty),
                                  "fault": fault,
                                  "hours": round(span.total_seconds() / 3600, 1)})

    # sudden changes (skip tags that are silent, stuck at zero or frozen)
    skip = silent_tags | zero_tags | {f["tag"] for f in out["frozen"]}
    for tag, s in have.items():
        if tag in skip:
            continue
        c = _changes(well, tag, s[s != 0] if tag in GAUGE_TAGS else s, limits)
        if c:
            v = float(s.iloc[-1])
            c.update(last=_fmt(v, tag), last_time=_t(s.index[-1]), trend_now=_trend_now(c.pop("b"), c.pop("a"), v))
            out["changes"].append(c)

    # one-line status
    def last(tag):
        s = have.get(tag)
        return None if s is None or (now - s.index[-1]) > pd.Timedelta(hours=2) else float(s.iloc[-1])
    parts = []
    for tag in ("Hz", "Motor Amps", "PIP", "Pd", "Motor Temp", "Vib X"):
        v = last(tag)
        if v is not None:
            name = {"PIP": "PIP ", "Pd": "Pd ", "Motor Temp": "Motor ", "Vib X": "Vib "}.get(tag, "")
            parts.append(f"{name}{_fmt(v, tag)} {UNITS[tag]}")
    if out["comms"] and not out["comms"]["last_seen"]:
        status = "No readings in the export window"
    elif out["comms"]:
        status = f"No data since {out['comms']['last_seen']}"
    elif running is False:
        status = "Stopped" + (f" — {out['stopped']['reason']}" if out["stopped"] and out["stopped"]["reason"] else "")
    elif running:
        status = "Running"
    else:
        status = "No power data (Hz / amps)"
    # shutdowns / data gaps / trends with the dashboard's rules (vibration + PIP when there is no power data)
    out["shutdowns"], out["outages"] = info["events"], info["outages"]
    out["unjudged"] = no_power and not info["judged"]
    out["frequent"], out["power_suspect"] = info.get("frequent", 0), info.get("power_suspect", False)
    if info["judged"]:
        out["trends"] = SD.trend_alerts(well, df, ts, info["events"], limits, rows=info["rows"])
    for x in out["trends"]:
        tag = TREND_TAG.get(x["kind"])
        if tag in have:
            x.update(last=f"{_fmt(float(have[tag].iloc[-1]), tag)} {UNITS[tag]}", last_time=_t(have[tag].index[-1]))
    if last_ev and last_ev["ongoing"] and out["stopped"]:
        # the shutdown list knows the latest stop; Status-Motor may still show an earlier one
        why = out["stopped"]["reason"]
        out["stopped"].update(since=last_ev["start"], from_start=last_ev["from_start"],
                              reason=last_ev["reason"] or (f"{why} (last reason logged)" if why else ""))
        if not out["comms"]:
            status = "Stopped" + (f" — {out['stopped']['reason']}" if out["stopped"]["reason"] else "")
    trying = bool(last_ev and last_ev["ongoing"] and last_ev["attempts"] and not last_ev["attempts"][-1]["end"])
    if last_ev and last_ev["ongoing"] and last_ev["method"] == "vibration + PIP" and not out["stopped"] and not trying:
        running = False
        out["stopped"] = {"well": well, "since": last_ev["start"], "from_start": last_ev["from_start"],
                          "reason": "vibration ≈ 0 and PIP rising " + ("— power data did not show it"
                                                                       if last_ev.get("power_missed") else "(no power data)")}
        if last_ev.get("power_missed"):
            status = "Stopped — " + out["stopped"]["reason"]

    guess, stale_since = "", ""
    if running and not out["comms"]:
        seen = [have[t].index[-1] for t in drive] + ([motor.index[-1]] if len(motor) else [])
        if silent_tags >= set(drive) and now - max(seen) > pd.Timedelta(minutes=limits["silent_min"]):
            stale_since = _t(max(seen))
    if (no_power and running is not True and not out["comms"]) or stale_since:
        vib = [have[t] for t in ("Vib X", "Vib Y") if t in have and t not in silent_tags]
        if vib:
            nowv = max(float(v.iloc[-5:].median()) for v in vib)
            before = max(float(v.max()) for v in vib)
            if nowv < 0.05 and before > 0.1:
                guess = "looks stopped (vibration ≈ 0)"
            elif nowv > limits["vib_stop_g"]:
                guess = "looks running (vibration normal)"
            elif before <= 0.05:
                guess = "vibration ≈ 0 all period"
    out["line"] = {"well": well, "status": status, "values": ", ".join(parts),
                   "running": running, "no_power": no_power, "guess": guess,
                   "now": _status_now(running, out["stopped"], out["comms"], last_ev, no_power and running is None,
                                      stale_since, guess)}
    return out


def _shift_sds(zip_path):
    tmp = tempfile.mkdtemp(prefix="sds_")
    a, b = os.path.join(tmp, "sd.json"), os.path.join(tmp, "sens.json")
    try:
        _quiet(sds_last_sd.main, zip_path, a)
        _quiet(sds_sensor.main, zip_path, b)
    except SystemExit as e:
        raise ValueError(f"Shift-SD analysis could not read the export ({e}).") from None
    d, s = json.load(open(a)), json.load(open(b))
    seen = {r[0] for r in d["sd"]} | {r[0] for r in d["dt"]} | {r[0] for r in s["rows"]}
    return {"sd": d["sd"], "dt": d["dt"], "sensor": s["rows"],
            "pipvib": [r for r in s["rows4"] if r[0] not in seen], "info": d["info"]}


def analyze(zip_path, expected_wells, prev, limits, now, broken=None):
    """broken: a dict to collect {well: error} in, instead of stopping at a file that cannot be analysed."""
    limits = {**DEFAULT_LIMITS, **(limits or {})}
    files = _files(zip_path)
    by_well = {sds_common.well_name(f): f for f in files}
    present = {_norm(w) for w in by_well}
    expected = list(dict.fromkeys(expected_wells or []))
    missing = [w for w in expected if _norm(w) not in present]

    r = {"missing_wells": missing, "stopped": [], "events": [], "lost": [], "comms_lost": [], "zero": [],
         "frozen": [], "changes": [], "wells": [], "unreadable": [], "no_power_wells": [],
         "shutdowns": [], "outages": [], "trends": [], "unjudged": [], "frequent_trips": {}, "power_suspect": []}
    lines = {}
    for well, f in sorted(by_well.items(), key=lambda kv: kv[0].upper()):
        try:
            df, ts = sds_common.read_table(f)
            o = _analyze_well(well, df, ts, now, limits) if df is not None and len(df) else None
        except Exception as e:
            if broken is None:
                raise
            broken[well] = str(e)[:120] or e.__class__.__name__
            lines[_norm(well)] = {"well": well, "status": "Could not be analysed", "values": "", "running": None,
                                  "now": {"code": "unknown"}}
            continue
        if o is None:
            r["unreadable"].append(well)
            r["comms_lost"].append({"well": well, "last_seen": "", "hours": None})
            lines[_norm(well)] = {"well": well, "status": "File empty or unreadable", "values": "", "running": None,
                                  "now": {"code": "nodata"}}
            continue
        if o["stopped"]:
            r["stopped"].append(o["stopped"])
        if o["comms"]:
            r["comms_lost"].append(o["comms"])
        r["events"] += o["events"]
        r["lost"] += o["lost"]
        r["zero"] += o["zero"]
        r["frozen"] += o["frozen"]
        r["shutdowns"] += o["shutdowns"]
        r["outages"] += o["outages"]
        r["trends"] += o["trends"]
        if o["unjudged"]:
            r["unjudged"].append(well)
        if o["frequent"]:
            r["frequent_trips"][well] = o["frequent"]
        if o["power_suspect"]:
            r["power_suspect"].append(well)
        if o["line"]["no_power"] and (o["line"]["running"] is None or o["shutdowns"]):
            r["no_power_wells"].append(well)
        r["changes"] += o["changes"]
        lines[_norm(well)] = o["line"]
    for w in missing:
        lines[_norm(w)] = {"well": w, "status": "MISSING from export", "values": "", "running": None,
                           "now": {"code": "missing"}}
    order = expected + [w for w in by_well if _norm(w) not in {_norm(x) for x in expected}]
    r["wells"] = [lines[_norm(w)] for w in order if _norm(w) in lines]

    try:
        sds = _shift_sds(zip_path)
    except Exception as e:
        if broken is None:
            raise
        broken["Shift SD tables"] = str(e)[:120] or e.__class__.__name__
        sds = {"sd": [], "dt": [], "sensor": [], "pipvib": [], "info": {"t_min": "", "t_max": ""}}
    r.update({k: sds[k] for k in ("sd", "dt", "sensor", "pipvib")})
    # Last SD table: add the stops, restarts and restart attempts seen only on the gauges (vibration + PIP)
    extra = {}
    iso = lambda x: x.replace(" ", "T") + ":00"  # noqa: E731
    for e in r["shutdowns"]:
        items = extra.setdefault(e["well"], [])
        if e["method"] == "vibration + PIP":
            items.append([iso(e["start"]), "Stopped — vibration ≈ 0, PIP rising ("
                          + ("power data did not show it" if e.get("power_missed") else "no power data") + ")"])
            if e["end"]:
                items.append([iso(e["end"]), "Restarted — vibration back, PIP falling"])
        for a in e.get("attempts", []):
            if a["source"] != "vibration + PIP":
                continue
            items.append([iso(a["start"]), "Restart attempt — vibration back, PIP falling (seen on gauges)"])
            if a["end"]:
                items.append([iso(a["end"]), ("Tripped again — " + a["reason"]) if a["reason"]
                              else "Stopped again — vibration ≈ 0, PIP rising"])
    extra = {w: v for w, v in extra.items() if v}
    for w, items in extra.items():
        base = [x for x in r["sd"] if x[0] == w]
        n0 = max((x[1] for x in base), default=0)
        r["sd"] += [[w, n0 + k, t, v] for k, (t, v) in enumerate(sorted(items), 1)]
    r["sd"].sort(key=lambda x: (x[0].upper(), x[2]))
    r["window"] = (sds["info"]["t_min"], sds["info"]["t_max"])
    r["generated"] = pd.Timestamp(now).strftime("%Y-%m-%d %H:%M")

    keys = [key_of("missing", w, r) for w in missing]
    for sec in ("stopped", "events", "comms_lost", "lost", "zero", "frozen", "changes", "sd", "shutdowns",
                "outages", "trends", "dt", "sensor", "pipvib"):
        keys += [key_of(sec, x, r) for x in r[sec]]
    keys += [key_of("attempts", {"well": e["well"], **a}, r) for e in r["shutdowns"] for a in e.get("attempts", [])]
    prev_keys = set((prev or {}).get("keys") or [])
    r["keys"] = keys
    r["new_keys"] = [k for k in keys if not _known(k, prev_keys)]
    return r


CARRIED = {"start", "from_start", "whole"}


def _known(key, prev_keys):
    """Was this item in the previous report? The period moves forward every run, so an item that now began before
    the period had its real start time in the previous report: compare those without the time."""
    if key in prev_keys:
        return True
    p = key.split("|")
    i = next((i for i in range(2, len(p)) if p[i] in CARRIED), None)
    if i is None:
        return False
    for k in prev_keys:
        q = k.split("|")
        if len(q) == len(p) and q[:i] == p[:i] and q[i + 1:] == p[i + 1:]:
            return True
    return False


def _carried(t, r):
    """True when a table row's time is the start of the export window: a value carried over from before,
    not a change inside this window (its time moves with the window, so it must not count as new)."""
    try:
        start = pd.Timestamp(str((r or {}).get("window", ("",))[0]).replace("T", " "))
        return pd.Timestamp(str(t).replace("T", " ")) <= start + pd.Timedelta(minutes=5)
    except (ValueError, TypeError, IndexError):
        return False


def key_of(section, item, r=None):
    """The NEW-marker key for one report item. Items that span the whole window (or were carried over from before
    it) are keyed without the window's start time, which moves every run."""
    x = item
    since = lambda: "whole" if x.get("whole_window") else x["since"]  # noqa: E731
    t = lambda v: "start" if _carried(v, r) else v  # noqa: E731
    return {
        "missing": lambda: f"missing|{x}",
        "stopped": lambda: f"stop|{x['well']}|{'start' if x.get('from_start') else t(x['since'])}",
        "events": lambda: f"event|{x['well']}|{t(x['time'])}|{x['event']}",
        "comms_lost": lambda: f"comms|{x['well']}|{x['last_seen'] or 'start'}",
        "lost": lambda: f"lost|{x['well']}|{x['tag']}|{x['last_seen']}",
        "zero": lambda: f"zero|{x['well']}|{x['tag']}|{since()}",
        "frozen": lambda: f"frz|{x['well']}|{x['tag']}|{since()}",
        "shutdowns": lambda: f"sdev|{x['well']}|{'from_start' if x.get('from_start') else x['start']}|{x['end']}",
        "attempts": lambda: f"try|{x['well']}|{x['start']}",
        "outages": lambda: f"gap|{x['well']}|{x['start']}",
        "trends": lambda: f"trend|{x['well']}|{x['kind']}",
        "changes": lambda: f"chg|{x['well']}|{x['tag']}|{x['time'][:13]}",
        "sd": lambda: f"sd|{x[0]}|{t(x[2])}|{x[3]}",
        "dt": lambda: f"dt|{x[0]}|{t(x[2])}|{x[3] if len(x) > 3 else ''}",
        "sensor": lambda: f"s3|{x[0]}|{t(x[1])}",
        "pipvib": lambda: f"s4|{x[0]}|{t(x[1])}",
    }[section]()


if __name__ == "__main__":
    z = sys.argv[1]
    res = analyze(z, wells_in_zip(z), {}, DEFAULT_LIMITS, datetime.now())
    print(json.dumps({k: v for k, v in res.items() if k not in ("keys", "new_keys", "wells")}, indent=1, default=str))
