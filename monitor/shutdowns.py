"""Shutdown events, data gaps and trend alerts — the same rules as the ESP field dashboard
(esp-dashboard-test, src/lib/espProcessor.ts), so the monitor and the dashboard agree.

Two ways to find shutdowns:
  * power data  — wells whose export has Status-Motor, Hz or motor amps: stopped when the status says so,
                  or Hz <= 0.1 with amps <= 5.
  * vibration + PIP — wells without power data: a shutdown starts when vibration is at stopped level
                  (<= 0.15 G) and PIP rises, timed back to the minute PIP started rising; it ends when PIP
                  falls and vibration comes back (> 0.15 G). Vibration > 0.20 G, or discharge more than 50 psi
                  above intake (the pump adds head), means running.
"""
import pandas as pd

DEFAULTS = {
    "vib_stop_g": 0.15,        # VX_LOST_WELL_LIMIT_G
    "vib_run_g": 0.20,
    "boost_head_psi": 50.0,
    "pip_rise_stop_psi": 3.0,
    "shutdown_gap_min": 10,    # SHUTDOWN_START_GAP_MIN
    "outage_gap_min": 60,      # LOST_COMM_GAP_MIN
    "pip_trend_psi": 25.0,     # PIP_RISE_THRESHOLD_PSI
    "temp_trend_f": 5.0,       # TEMP_RISE_THRESHOLD_F
    "pip_low_psi": 200.0,      # PIP_BELOW_PSI
    "pip_drop_psi": 50.0,      # PIP_DROP_PSI
    "vib_high_g": 2.0,         # VX_THRESHOLD_G
    "vib_double_ratio": 2.0,   # VX_DOUBLE_RATIO
    "min_stop_sec": 90,        # dashboard: stops shorter than 90 s are ignored
    "merge_restart_min": 10,   # vibration + PIP only: a "restart" shorter than this between two stops is a spike
}
STOP_WORDS = {"stopped", "stop", "trip", "tripped", "off", "shut down", "down"}
RUN_WORDS = {"running", "run", "on", "active", "started"}
NORMAL = {"normal", "no error", "scb reset", "running", "nan", ""}
BASE_WIN = pd.Timedelta(minutes=60)
IMPLAUSIBLE_TEMP_F = 50.0


def _col(df, *prefixes):
    for p in prefixes:
        p = p.lower()
        c = next((c for c in df.columns if c.lower().split("[")[0].strip() == p), None)
        if c:
            return c
    for p in prefixes:
        c = next((c for c in df.columns if c.lower().startswith(p.lower())), None)
        if c:
            return c
    return None


def _num(v):
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _txt(v):
    if v is None or (isinstance(v, float) and v != v):
        return ""
    return str(v).strip()


def _rows(df, ts):
    c = {k: _col(df, *p) for k, p in {
        "motor": ("Status-Motor",), "hz": ("Status-Hz",), "ma": ("Pwr-Motor Amps Ph B",),
        "oa": ("Pwr-Output Amps Ph B",), "pip": ("Press-Pump Intake",), "pd": ("Press-Pump Discharge",),
        "vx": ("Vib-Pump X axis",), "vy": ("Vib-Pump Y axis",), "tm": ("Temp-Motor",),
        "sdc": ("Shutdown-Current SD Reason",), "sdl": ("Shutdown-Last Shutdown Reason",)}.items()}
    out = []
    for r in df.to_dict("records"):
        g = lambda k: r[c[k]] if c[k] else None  # noqa: E731
        ma, oa = _num(g("ma")), _num(g("oa"))
        vx = _num(g("vx"))
        if vx is None:
            vx = _num(g("vy"))
        out.append({"t": pd.Timestamp(r[ts]), "motor": _txt(g("motor")).lower(), "hz": _num(g("hz")),
                    "amps": None if ma is None and oa is None else (ma or 0) + (oa or 0),
                    "pip": _num(g("pip")), "pd": _num(g("pd")), "vx": vx, "tm": _num(g("tm")),
                    "sdc": _txt(g("sdc")), "sdl": _txt(g("sdl"))})
    return out


def _states_power(rows):
    cur = "Running"
    for r in rows:
        if r["motor"]:
            if r["motor"] in STOP_WORDS:
                cur = "Stopped"
            elif r["motor"] in RUN_WORDS:
                cur = "Running"
        else:
            f, a = r["hz"], r["amps"]
            if f is not None and a is not None:
                if f <= 0.1 and a <= 5:
                    cur = "Stopped"
                elif f > 0.1 or a > 5:
                    cur = "Running"
            elif f is not None:
                cur = "Stopped" if f <= 0.1 else "Running"
            elif a is not None:
                cur = "Stopped" if a <= 5 else "Running"
        r["state"] = cur


def _states_vib_pip(rows, L):
    in_sd, last_pip, last_ok, peak = False, None, 0, 0.0
    for i, r in enumerate(rows):
        pip, vx = r["pip"], r["vx"]
        if pip is None and vx is None:                       # nothing to judge on this row
            r["state"] = "Stopped" if in_sd else "Running"
            continue
        boost = r["pd"] is not None and pip is not None and r["pd"] - pip > L["boost_head_psi"]
        vib_on = vx is not None and vx > L["vib_run_g"]
        if boost or vib_on:
            in_sd, last_ok, peak = False, i, 0.0
            r["state"] = "Running"
        elif in_sd:
            if pip and pip > 0:
                peak = max(peak, pip)
            pip_down = (last_pip is not None and pip is not None and pip < last_pip - 0.5) or \
                       (peak > 0 and pip is not None and pip < peak - 5.0)
            if pip_down and vx is not None and vx > L["vib_stop_g"]:
                in_sd, last_ok, peak = False, i, 0.0
                r["state"] = "Running"
            else:
                r["state"] = "Stopped"
        else:
            low = vx is not None and vx <= L["vib_stop_g"]
            rising = last_pip is not None and pip is not None and pip > last_pip + L["pip_rise_stop_psi"]
            if low and rising:
                lo, lo_i = (pip if pip and pip > 0 else float("inf")), i
                for j in range(i - 1, last_ok, -1):           # back to the minute PIP started rising
                    pj = rows[j]["pip"]
                    if pj is not None and pj > 0:
                        if pj <= lo:
                            lo, lo_i = pj, j
                        else:
                            break
                for k in range(lo_i, i + 1):
                    rows[k]["state"] = "Stopped"
                in_sd, peak = True, max(pip or 0, rows[lo_i]["pip"] or 0)
            else:
                r["state"] = "Running"
                if vx is not None and vx > L["vib_stop_g"]:
                    last_ok = i
        if pip and pip > 0:
            last_pip = pip


def _reason(rows, start, end):
    lo = start - pd.Timedelta(minutes=15)
    for key in ("sdc", "sdl"):
        prev = None
        for r in rows:
            v = r[key]
            if v and v != prev and lo <= r["t"] <= end and v.lower() not in NORMAL:
                return v
            if v:
                prev = v
    return ""


def shutdown_events(well, df, ts, now, limits=None):
    """{'events': [...], 'outages': [...], 'method': str, 'judged': bool, 'states': rows}"""
    L = {**DEFAULTS, **(limits or {})}
    rows = _rows(df, ts)
    rows.sort(key=lambda r: r["t"])
    out = {"events": [], "outages": [], "method": "", "judged": True, "rows": rows}
    if len(rows) < 2:
        out["judged"] = False
        return out
    power = any(r["motor"] for r in rows) or any((r["amps"] or 0) > 0 for r in rows) or \
        any((r["hz"] or 0) > 0 for r in rows)
    if power:
        out["method"] = "power data"
        _states_power(rows)
    else:
        out["method"] = "vibration + PIP"
        # only judge when the well ever showed running vibration or pump head; a dead vibration gauge can't tell
        ok = any((r["vx"] or 0) > L["vib_run_g"] for r in rows) or any(
            r["pd"] is not None and r["pip"] is not None and r["pd"] - r["pip"] > L["boost_head_psi"] for r in rows)
        if not ok:
            out["judged"] = False
            return out
        _states_vib_pip(rows, L)

    # data gaps: a shutdown that starts after a gap starts at the gap; other long gaps are outages
    sd_gap = pd.Timedelta(minutes=L["shutdown_gap_min"])
    out_gap = pd.Timedelta(minutes=L["outage_gap_min"])
    gap_start = {}
    for i in range(len(rows) - 1):
        a, b = rows[i], rows[i + 1]
        g = b["t"] - a["t"]
        if g < sd_gap:
            continue
        if a["state"] == "Running" and b["state"] == "Stopped":
            gap_start[i + 1] = a["t"]
        elif g >= out_gap:
            out["outages"].append({"well": well, "start": a["t"].strftime("%Y-%m-%d %H:%M"),
                                   "end": b["t"].strftime("%Y-%m-%d %H:%M"),
                                   "hours": round(g.total_seconds() / 3600, 2)})

    raw = []
    i, n = 0, len(rows)
    while i < n:
        if rows[i]["state"] != "Stopped":
            i += 1
            continue
        start = gap_start.get(i, rows[i]["t"])
        j = i
        while j < n and rows[j]["state"] == "Stopped":
            j += 1
        ongoing = j >= n
        end = pd.Timestamp(now) if ongoing else rows[j]["t"]
        raw.append([start, end, ongoing, start - rows[0]["t"] <= pd.Timedelta(minutes=5)])   # stopped when data starts
        i = j

    # drop very short stops; for vibration + PIP, join stops split by a short vibration spike
    raw = [e for e in raw if e[2] or (e[1] - e[0]).total_seconds() >= L["min_stop_sec"]]
    merged = []
    for e in raw:
        if merged and not power and not merged[-1][2] and \
                e[0] - merged[-1][1] < pd.Timedelta(minutes=L["merge_restart_min"]):
            merged[-1][1], merged[-1][2] = e[1], e[2]
        else:
            merged.append(e)
    for start, end, ongoing, from_start in merged:
        out["events"].append({
            "well": well, "start": start.strftime("%Y-%m-%d %H:%M"),
            "end": "" if ongoing else end.strftime("%Y-%m-%d %H:%M"), "ongoing": ongoing,
            "hours": round((end - start).total_seconds() / 3600, 2), "method": out["method"],
            "reason": _reason(rows, start, end) or ("vibration ≈ 0 and PIP rising" if not power else ""),
            "from_start": from_start,
        })
    return out


def _median_window(s, first=True):
    if s.empty:
        return None
    if first:
        return float(s[s.index <= s.index[0] + BASE_WIN].median())
    return float(s[s.index >= s.index[-1] - BASE_WIN].median())


def trend_alerts(well, df, ts, events, limits=None, rows=None):
    """Dashboard trend checks on running time only: PIP rising / dropping / below 200 psi, vibration above 2 G or
    doubled, sustained motor-temperature rise (after the last restart)."""
    L = {**DEFAULTS, **(limits or {})}
    if rows is None:
        info = shutdown_events(well, df, ts, pd.Timestamp.max.floor("s"), L)
        rows, events = info["rows"], info["events"]
    run = [r for r in rows if r.get("state", "Running") != "Stopped"]
    out = []

    def add(kind, detail):
        out.append({"well": well, "kind": kind, "detail": detail})

    pip = pd.Series({r["t"]: r["pip"] for r in run if r["pip"] and r["pip"] > 0}, dtype=float).sort_index()
    if len(pip) >= 4:
        b, c = _median_window(pip), _median_window(pip, first=False)
        if c - b > L["pip_trend_psi"]:
            add("PIP rising", f"{b:.0f} → {c:.0f} psi (+{c - b:.0f}), peak {pip.max():.0f} at {pip.idxmax():%H:%M}")
        t_max = pip.idxmax()
        after = pip[pip.index > t_max]
        if len(after) and pip.max() - after.min() >= L["pip_drop_psi"]:
            add("PIP dropped", f"{pip.max():.0f} → {after.min():.0f} psi (-{pip.max() - after.min():.0f}) "
                               f"by {after.idxmin():%H:%M}")
        if pip.iloc[-1] < L["pip_low_psi"]:
            add("PIP below 200 psi", f"last {pip.iloc[-1]:.0f} psi at {pip.index[-1]:%H:%M}")

    vx = pd.Series({r["t"]: r["vx"] for r in rows if r["vx"] and r["vx"] > 0}, dtype=float).sort_index()
    if len(vx):
        starts = [pd.Timestamp(e["start"]) for e in events]
        over = vx[vx > L["vib_high_g"]]
        over = over[[(v < 5.5) or any(s - pd.Timedelta(minutes=15) <= t <= s + pd.Timedelta(minutes=120)
                                      for s in starts) for t, v in over.items()]]
        if len(over):
            add("Vibration above 2 G", f"max {over.max():.2f} G at {over.idxmax():%H:%M} ({len(over)} readings)")
        if len(vx) >= 4:
            b, c = _median_window(vx), _median_window(vx, first=False)
            if b >= 0.05 and c >= L["vib_double_ratio"] * b:
                add("Vibration doubled", f"{b:.2f} → {c:.2f} G")

    tm = pd.Series({r["t"]: r["tm"] for r in run if r["tm"] is not None and r["tm"] >= IMPLAUSIBLE_TEMP_F},
                   dtype=float).sort_index()
    ends = [pd.Timestamp(e["end"]) for e in events if e["end"]]
    if ends:
        tm = tm[tm.index > max(ends)]
    if len(tm) >= 4:
        b, c = _median_window(tm), _median_window(tm, first=False)
        prior = tm[(tm.index >= tm.index[-1] - 2 * BASE_WIN) & (tm.index < tm.index[-1] - BASE_WIN)]
        cooling = len(prior) and c <= float(prior.median()) - 0.5
        if c - b > L["temp_trend_f"] and not cooling:
            add("Motor temp rising", f"{b:.0f} → {c:.0f} °F (+{c - b:.0f})" + (" since restart" if ends else ""))
    return out
