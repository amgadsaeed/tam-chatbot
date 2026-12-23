"""Shutdowns, restart attempts, data gaps and trend alerts — built on the ESP field dashboard's rules
(esp-dashboard-test, src/lib/espProcessor.ts), so the monitor and the dashboard agree.

Every well is judged from BOTH sources, because often nothing changes in Status-Motor / Hz / amps:
  * power data      — Status-Motor Running, Hz > 0.1 or amps > 5 means running; Stopped / Hz <= 0.1 / amps <= 5
                      means stopped. A silent power tag says nothing (it is not "stopped").
  * downhole gauges — a shutdown starts when vibration is at stopped level (<= 0.15 G) and PIP rises, timed back
                      to the minute PIP started rising. On a well whose power data still says running, the stop must
                      hold for a few readings (power data is then flagged as suspect).
Inside a shutdown, any sign of running is a restart attempt: one power reading of running, or at least 2 of
(vibration back above 0.15 G, PIP falls, Pd rises, motor temp rises) within 2 minutes, or a new shutdown reason.
A run counts as a successful restart only if it lasts 10 min or more, does not end in a trip and PIP gets back
at least half way to its level before the stop (or if it lasts 30 min or more).
"""
import pandas as pd

DEFAULTS = {
    "vib_stop_g": 0.15,        # VX_LOST_WELL_LIMIT_G: at or below = stopped vibration; above = vibration back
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
    "min_stop_sec": 90,        # dashboard: shutdowns shorter than 90 s are ignored (not used for restart attempts)
    # restart attempts
    "min_attempt_sec": 60,     # from the last stopped reading before to the first stopped reading after
    "attempt_window_min": 2,   # sensor signs must come together within this many minutes
    "attempt_min_signals": 2,  # how many of: vibration back, PIP falls, Pd rises, motor temp rises
    "attempt_pip_fall_psi": 5.0,
    "attempt_pd_rise_psi": 20.0,
    "attempt_tm_rise_f": 1.0,
    "restart_ok_min": 10,      # a run this long (no trip, PIP recovering) ends the shutdown
    "restart_pip_recover_pct": 50,   # PIP must come back this % of the way from its stopped peak to its level before
    "short_run_min": 30,       # a restart that stops again within this many minutes is a short run
    "long_stop_h": 6,          # still stopped this long -> ⏰
    "frequent_trips": 3,       # this many separate shutdowns in the period -> frequent trips
    "abnormal_window_min": 30, # after a restart: amps and PIP are checked for this many minutes
    "abnormal_amps_high_pct": 120,
    "abnormal_amps_low_pct": 50,
    "abnormal_pip_drop_psi": 10.0,
    "sensor_confirm_psi": 10.0,   # PIP rise that confirms a gauge-only stop on a well whose power data says running
    "power_confirm_min": 10,   # power data showing the stop within this many minutes = power data is fine
    "reason_grace_min": 15,    # the first reason logged this soon after the stop is the stop's own reason
}
STOP_WORDS = {"stopped", "stop", "trip", "tripped", "off", "shut down", "down"}
RUN_WORDS = {"running", "run", "on", "active", "started"}
NORMAL = {"normal", "no error", "scb reset", "running", "nan", ""}
NO_SPIN = {"", "no", "off", "0", "0.0", "false", "normal", "none", "forward"}
BASE_WIN = pd.Timedelta(minutes=60)
IMPLAUSIBLE_TEMP_F = 50.0
MIN = pd.Timedelta(minutes=1)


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
        "sdc": ("Shutdown-Current SD Reason",), "sdl": ("Shutdown-Last Shutdown Reason",),
        "bs": ("Status-Backspin", "Status-Back Spin", "Status-Reverse Rotation")}.items()}
    out = []
    for r in df.to_dict("records"):
        g = lambda k: r[c[k]] if c[k] else None  # noqa: E731
        ma, oa = _num(g("ma")), _num(g("oa"))
        vx = _num(g("vx"))
        if vx is None:
            vx = _num(g("vy"))
        out.append({"t": pd.Timestamp(r[ts]), "motor": _txt(g("motor")).lower(), "hz": _num(g("hz")),
                    "ma": ma, "oa": oa, "amps": None if ma is None and oa is None else (ma or 0) + (oa or 0),
                    "pip": _num(g("pip")), "pd": _num(g("pd")), "vx": vx, "tm": _num(g("tm")),
                    "sdc": _txt(g("sdc")), "sdl": _txt(g("sdl")), "bs": _txt(g("bs")).lower()})
    return out


def _pstate(r):
    """What this row's power tags say: 'Running', 'Stopped' or None (no power tag on the row)."""
    hz, ma, oa = r["hz"], r["ma"], r["oa"]
    if r["motor"] in STOP_WORDS:          # the drive's own status wins over Hz (set speed) or a small amps offset
        return "Stopped"
    if r["motor"] in RUN_WORDS or (hz is not None and hz > 0.1) or (ma or 0) > 5 or (oa or 0) > 5:
        return "Running"
    if r["motor"] in STOP_WORDS or hz is not None or ma is not None or oa is not None:
        return "Stopped"
    return None


def _is_sensor(r):
    return r["pip"] is not None or r["vx"] is not None


def _signals(a, b, L):
    """Signs of running on sensor row b compared with the sensor row a before it."""
    f = set()
    if b["vx"] is not None and b["vx"] > L["vib_stop_g"]:
        f.add("vibration")
    if a is None:
        return f
    if a["pip"] is not None and b["pip"] is not None and a["pip"] - b["pip"] >= L["attempt_pip_fall_psi"]:
        f.add("PIP")
    if a["pd"] is not None and b["pd"] is not None:
        both = a["pip"] is not None and b["pip"] is not None
        head_up = both and (b["pd"] - b["pip"]) - (a["pd"] - a["pip"]) >= L["attempt_pd_rise_psi"]
        pip_flat = not both or b["pip"] <= a["pip"] + 1
        if head_up or (b["pd"] - a["pd"] >= L["attempt_pd_rise_psi"] and pip_flat):
            f.add("Pd")
    if a["tm"] is not None and b["tm"] is not None and b["tm"] - a["tm"] >= L["attempt_tm_rise_f"]:
        f.add("motor temp")
    return f


def _sensor_stop(a, b, L, strict=True):
    """Vibration at stopped level and PIP rising (strict: the vibration gauge must be there)."""
    if a is None or a["pip"] is None or b["pip"] is None or b["pip"] <= a["pip"] + L["pip_rise_stop_psi"]:
        return False
    if b["vx"] is None:
        return not strict
    return b["vx"] <= L["vib_stop_g"]


def _median(vals):
    vals = [v for v in vals if v is not None]
    return float(pd.Series(vals).median()) if vals else None


def _window(rows, i, before, after=pd.Timedelta(0)):
    """Rows from rows[i].t - before to rows[i].t + after (sorted rows)."""
    t = rows[i]["t"]
    lo = i
    while lo > 0 and rows[lo - 1]["t"] >= t - before:
        lo -= 1
    hi = i
    while hi + 1 < len(rows) and rows[hi + 1]["t"] <= t + after:
        hi += 1
    return rows[lo:hi + 1]


def _fmt(t):
    return pd.Timestamp(t).strftime("%Y-%m-%d %H:%M")


def _reason(rows, start, hi):
    lo = start - pd.Timedelta(minutes=15)
    for key in ("sdc", "sdl"):
        prev = None
        for r in rows:
            v = r[key]
            if v and v != prev and lo <= r["t"] <= hi and v.lower() not in NORMAL:
                return v
            if v:
                prev = v
    return ""


def _reason_events(rows):
    """{row index: new shutdown reason} — a reason value that differs from the last value of the same tag."""
    last, out, prev = {}, {}, None
    for i, r in enumerate(rows):
        for key in ("sdc", "sdl"):
            v = r[key]
            if not v:
                continue
            if v != last.get(key) and v.lower() not in NORMAL and i not in out:
                # the same text copied to the other reason tag a few minutes later is the same trip
                if not (prev and prev[1] == v and r["t"] - prev[0] <= pd.Timedelta(minutes=5)):
                    out[i] = v
                prev = (r["t"], v)
            last[key] = v
    return out


class _Engine:
    def __init__(self, well, rows, L, power, sensors):
        self.well, self.rows, self.L, self.power, self.sensors = well, rows, L, power, sensors
        self.reasons = _reason_events(rows)
        self.used_reasons = set()
        self.sds, self.used_gaps = [], set()
        self.sd = self.tr = None
        self.last_ok = -1          # last sensor row with running vibration (for timing a gauge stop)

    # ---------- helpers
    def _prev_sensor(self, i):
        for j in range(i - 1, -1, -1):
            if _is_sensor(self.rows[j]):
                return self.rows[j]
        return None

    def _confirm_gauge_stop(self, i):
        """On a well whose power data says running: the gauges must clearly show a stop."""
        L, rows, r = self.L, self.rows, self.rows[i]
        pre = [x for x in _window(rows, i, pd.Timedelta(minutes=30)) if x["t"] < r["t"] and _is_sensor(x)]
        vib0 = _median([x["vx"] for x in pre])
        if vib0 is None or vib0 <= L["vib_run_g"]:
            return False
        ahead = [x for x in _window(rows, i, pd.Timedelta(0), 10 * MIN) if x["t"] > r["t"] and _is_sensor(x)]
        if len(ahead) < 2 or any(x["vx"] is None or x["vx"] > L["vib_stop_g"] for x in ahead):
            return False
        last = next((x for x in reversed(ahead) if x["pip"] is not None), None)
        if last is None or last["pip"] < r["pip"] + L["sensor_confirm_psi"]:
            return False
        head0 = _median([x["pd"] - x["pip"] for x in pre if x["pd"] is not None and x["pip"] is not None])
        if head0 is not None and head0 > L["boost_head_psi"]:
            if last["pd"] is None or last["pd"] - last["pip"] > head0 - L["attempt_pd_rise_psi"]:
                return False                     # Pd is not falling toward PIP
        return True

    def _start_stop(self, i, method, power_missed=False):
        L, rows = self.L, self.rows
        si = i
        if method == "vibration + PIP":          # back to the minute PIP started rising
            lo = rows[i]["pip"] if rows[i]["pip"] and rows[i]["pip"] > 0 else float("inf")
            for j in range(i - 1, self.last_ok, -1):
                pj = rows[j]["pip"]
                if pj is not None and pj > 0:
                    if pj <= lo:
                        lo, si = pj, j
                    else:
                        break
        start = rows[si]["t"]
        if si > 0 and start - rows[si - 1]["t"] >= pd.Timedelta(minutes=L["shutdown_gap_min"]):
            start = rows[si - 1]["t"]              # stopped inside a data gap: from the last data before it
            self.used_gaps.add(si - 1)
        before = [x for x in _window(rows, si, pd.Timedelta(minutes=60)) if x["t"] < rows[si]["t"]]
        amps = [x["ma"] for x in before if x["ma"] is not None and x["ma"] > 5] or \
               [x["oa"] for x in before if x["oa"] is not None and x["oa"] > 5]
        own = [v for j, v in self.reasons.items() if start - pd.Timedelta(minutes=15) <= rows[j]["t"] <= rows[i]["t"]]
        self.sd = {"start": start, "seen": rows[i]["t"], "own_reason": own[-1] if own else None, "last_gstop": rows[i]["t"], "method": method, "power_missed": power_missed,
                   "power_ok": not power_missed, "confirmed": False, "attempts": [], "last_stop": rows[i]["t"],
                   "pip0": _median([x["pip"] for x in before if x["t"] >= rows[si]["t"] - pd.Timedelta(minutes=30)]),
                   "peak": None, "amps0": _median(amps), "short_run_min": None}
        self.tr = None

    def _close(self, end, ongoing):
        sd = self.sd
        sd["end"], sd["ongoing"] = end, ongoing
        self.sds.append(sd)
        self.sd = self.tr = None

    def _begin_try(self, start, source):
        self.tr = {"start": start, "source": source, "before": self.sd["last_stop"], "min_pip": None, "sstop": None}

    def _trip_reason(self, t0, t1):
        for i, v in self.reasons.items():
            if i not in self.used_reasons and t0 <= self.rows[i]["t"] <= t1:
                self.used_reasons.add(i)
                return v
        return ""

    def _end_try(self, i):
        """The run that started at tr['start'] ended at row i (first stopped reading)."""
        L, sd, tr, t_end = self.L, self.sd, self.tr, self.rows[i]["t"]
        self.tr = None
        if (t_end - tr["before"]).total_seconds() < L["min_attempt_sec"]:
            sd["last_stop"] = t_end
            return
        dur = t_end - tr["start"]
        reason = self._trip_reason(tr["start"], t_end + 3 * MIN)
        recovered = True
        if sd["pip0"] is not None and sd["peak"] is not None and sd["peak"] - sd["pip0"] >= 20 \
                and tr["min_pip"] is not None:
            recovered = tr["min_pip"] <= sd["pip0"] + L["restart_pip_recover_pct"] / 100 * (sd["peak"] - sd["pip0"])
        if dur >= pd.Timedelta(minutes=L["restart_ok_min"]) and not reason and recovered:
            sd["short_run_min"] = int(round(dur.total_seconds() / 60))
            self._close(tr["start"], False)
            ps = _pstate(self.rows[i]) if self.power else None
            if ps == "Stopped":
                self._start_stop(i, "power data")
            else:
                self._start_stop(i, "vibration + PIP", power_missed=self.power)
            return
        sd["attempts"].append({"start": tr["start"], "end": t_end, "reason": reason, "source": tr["source"],
                               "how": "tripped" if reason else "stopped again",
                               "minutes": max(1, int(round(dur.total_seconds() / 60)))})
        sd["last_stop"] = t_end

    # ---------- main loop
    def run(self):
        L, rows = self.L, self.rows
        win = pd.Timedelta(minutes=L["attempt_window_min"])
        prev_s, flags = None, {}
        for i, r in enumerate(rows):
            t = r["t"]
            ps = _pstate(r) if self.power else None
            sens = _is_sensor(r) and self.sensors
            if sens:
                flags[i] = _signals(prev_s, r, L)
            if self.sd is None:                                        # running
                if ps == "Stopped":
                    self._start_stop(i, "power data")
                elif sens and _sensor_stop(prev_s, r, L) and not (
                        r["pd"] is not None and r["pd"] - r["pip"] > L["boost_head_psi"]):   # pump still adds head
                    if not self.power:
                        self._start_stop(i, "vibration + PIP")
                    elif self._confirm_gauge_stop(i):
                        self._start_stop(i, "vibration + PIP", power_missed=True)
                if self.sd is None and sens and r["vx"] is not None and r["vx"] > L["vib_stop_g"]:
                    self.last_ok = i
            else:
                sd = self.sd
                if ps == "Stopped":
                    sd["power_ok"] = True
                    if sd["power_missed"] and t - sd["seen"] <= pd.Timedelta(minutes=L["power_confirm_min"]):
                        sd["power_missed"], sd["method"] = False, "power data"   # power data showed it too
                if self.tr is None:                                    # stopped
                    if sens and r["pip"] is not None:
                        sd["peak"] = max(sd["peak"] or r["pip"], r["pip"])
                    if sens and (r["vx"] is not None and r["vx"] <= L["vib_stop_g"]
                                 or r["vx"] is None and sd["peak"] is not None and sd["pip0"] is not None
                                 and sd["peak"] >= sd["pip0"] + L["pip_rise_stop_psi"]):
                        sd["confirmed"] = True
                    gstop = sens and _sensor_stop(prev_s, r, L, strict=False)
                    if ps == "Stopped" or gstop:
                        sd["last_stop"] = t
                    if gstop:
                        sd["last_gstop"] = t
                    if ps == "Running" and sd["power_ok"]:
                        self._begin_try(t, "power data")
                    elif sens and sd["confirmed"] and flags.get(i) and not gstop:
                        recent, j = [], i
                        while j >= 0 and rows[j]["t"] >= t - win:
                            if flags.get(j) and rows[j]["t"] > sd["last_gstop"]:
                                recent.append(j)
                            j -= 1
                        got = set().union(*(flags[j] for j in recent)) if recent else set()
                        if len(got) >= L["attempt_min_signals"]:
                            self._begin_try(rows[recent[-1]]["t"], "vibration + PIP")
                    if self.tr is None and i in self.reasons and i not in self.used_reasons:
                        self.used_reasons.add(i)
                        v = self.reasons[i]
                        if v == sd["own_reason"]:
                            pass
                        elif sd["own_reason"] is None and t - sd["seen"] <= pd.Timedelta(minutes=L["reason_grace_min"]):
                            sd["own_reason"] = v                       # the stop's own reason, logged late
                        else:
                            last = sd["attempts"][-1] if sd["attempts"] else None
                            if last and last["end"] is not None and not last["reason"] and t - last["end"] <= 3 * MIN:
                                last["reason"], last["how"] = v, "tripped"
                            else:
                                sd["attempts"].append({"start": t, "end": t, "minutes": 0, "reason": v,
                                                       "how": "tripped", "source": "shutdown reason"})
                if self.tr is not None:                                # trying to run
                    tr = self.tr
                    if sens and r["pip"] is not None and r["t"] >= tr["start"]:
                        tr["min_pip"] = min(tr["min_pip"] if tr["min_pip"] is not None else r["pip"], r["pip"])
                    end_at = None
                    if r["t"] > tr["start"]:
                        if tr["source"] == "power data":
                            # power run: ends on a power reading of stopped, or two stopped readings on the gauges
                            if ps == "Stopped":
                                end_at = i
                            elif sens:
                                if _sensor_stop(prev_s, r, L, strict=True):
                                    if tr["sstop"] is not None:
                                        end_at = tr["sstop"]
                                    tr["sstop"] = i if tr["sstop"] is None else tr["sstop"]
                                else:
                                    tr["sstop"] = None
                        elif sens and _sensor_stop(prev_s, r, L, strict=False):
                            end_at = i
                    if end_at is not None:
                        self._end_try(end_at)
                    elif t - tr["start"] >= pd.Timedelta(minutes=L["short_run_min"]):
                        self._close(tr["start"], False)               # a good long run: restarted
                        self.last_ok = i
            if _is_sensor(r):
                prev_s = r
        end_t = rows[-1]["t"]
        if self.tr is not None:
            tr = self.tr
            if end_t - tr["start"] >= pd.Timedelta(minutes=L["restart_ok_min"]):
                self._close(tr["start"], False)
            else:
                self.sd["attempts"].append({"start": tr["start"], "end": None, "reason": "", "source": tr["source"],
                                            "how": "still running at data end",
                                            "minutes": max(1, int(round((end_t - tr["start"]).total_seconds() / 60)))})
                self._close(end_t, True)
        elif self.sd is not None:
            self._close(end_t, True)
        return self.sds


def _notes(rows, sd, L):
    """Backspin after the stop, and abnormal values after a successful restart."""
    start, end = sd["start"], sd["end"]
    spin = next((r["t"] for r in rows if start <= r["t"] <= end and
                 ((r["bs"] and r["bs"] not in NO_SPIN and (_num(r["bs"]) is None or _num(r["bs"]) > 0))
                  or (r["hz"] is not None and r["hz"] < 0))), None)
    abn = []
    if not sd["ongoing"]:
        w = pd.Timedelta(minutes=L["abnormal_window_min"])
        after = [r for r in rows if end <= r["t"] <= end + w]
        amps = [r["ma"] for r in after if r["ma"] is not None and r["ma"] > 5] or \
               [r["oa"] for r in after if r["oa"] is not None and r["oa"] > 5]
        a1, a0 = _median(amps), sd["amps0"]
        if a0 and a1:
            pct = 100 * a1 / a0
            if pct > L["abnormal_amps_high_pct"] or pct < L["abnormal_amps_low_pct"]:
                abn.append(f"amps {a1:.0f} A vs {a0:.0f} A before")
        at = next((r["pip"] for r in reversed(rows) if r["t"] <= end and r["pip"] is not None), None)
        pips = [r["pip"] for r in after if r["pip"] is not None]
        if at is not None and sd["pip0"] is not None and at - sd["pip0"] >= 20 and len(pips) >= 2 \
                and min(pips) > at - L["abnormal_pip_drop_psi"]:
            abn.append(f"PIP not dropping ({at:.0f} → {min(pips):.0f} psi)")
    return (_fmt(spin) if spin is not None else ""), "; ".join(abn)


def shutdown_events(well, df, ts, now, limits=None):
    """{'events': [...], 'outages': [...], 'method': str, 'judged': bool, 'rows': rows, 'frequent': int,
    'power_suspect': bool}. Each event lists its restart attempts. Ongoing shutdowns count to the end of the data."""
    L = {**DEFAULTS, **(limits or {})}
    rows = _rows(df, ts)
    rows.sort(key=lambda r: r["t"])
    out = {"events": [], "outages": [], "method": "", "judged": True, "rows": rows, "frequent": 0,
           "power_suspect": False}
    if len(rows) < 2:
        out["judged"] = False
        return out
    power = any(r["motor"] for r in rows) or any((r["amps"] or 0) > 0 for r in rows) or \
        any((r["hz"] or 0) > 0 for r in rows)
    # the gauges can only tell a stop on a well that ever showed running vibration or pump head
    sensors = any((r["vx"] or 0) > L["vib_run_g"] for r in rows) or any(
        r["pd"] is not None and r["pip"] is not None and r["pd"] - r["pip"] > L["boost_head_psi"] for r in rows)
    out["method"] = "power data" if power else "vibration + PIP"
    if not power and not sensors:
        out["judged"] = False
        for r in rows:
            r["state"] = "Running"
        return out

    eng = _Engine(well, rows, L, power, sensors)
    sds = eng.run()
    t0, t_end = rows[0]["t"], rows[-1]["t"]
    for sd in sds:
        if not sd["ongoing"] and (sd["end"] - sd["start"]).total_seconds() < L["min_stop_sec"] and not sd["attempts"]:
            continue
        spin, abnormal = _notes(rows, sd, L)
        hi = max(sd["start"], sd["seen"]) + pd.Timedelta(minutes=15)
        hours = round((sd["end"] - sd["start"]).total_seconds() / 3600, 2)
        out["events"].append({
            "well": well, "start": _fmt(sd["start"]), "end": "" if sd["ongoing"] else _fmt(sd["end"]),
            "ongoing": sd["ongoing"], "hours": hours, "method": sd["method"],
            "reason": _reason(rows, sd["start"], hi if sd["ongoing"] else min(hi, sd["end"])),
            "from_start": sd["start"] - t0 <= pd.Timedelta(minutes=5),
            "data_end": _fmt(t_end) if sd["ongoing"] else "",
            "long": sd["ongoing"] and hours >= L["long_stop_h"],
            "short_run_min": sd["short_run_min"], "backspin": spin, "abnormal": abnormal,
            "power_missed": bool(sd["power_missed"]),
            "attempts": [{**a, "start": _fmt(a["start"]), "end": _fmt(a["end"]) if a["end"] is not None else ""}
                         for a in sd["attempts"]],
        })
    out["power_suspect"] = any(e["power_missed"] for e in out["events"])
    if len(out["events"]) >= L["frequent_trips"]:
        out["frequent"] = len(out["events"])

    # row states for the trend checks: stopped inside a shutdown (restart attempts included)
    spans = [(sd["start"], sd["end"]) for sd in sds]
    k = 0
    for r in rows:
        while k < len(spans) and r["t"] > spans[k][1]:
            k += 1
        stopped = k < len(spans) and spans[k][0] <= r["t"] and (r["t"] < spans[k][1] or sds[k]["ongoing"])
        r["state"] = "Stopped" if stopped else "Running"

    out_gap = pd.Timedelta(minutes=L["outage_gap_min"])
    for i in range(len(rows) - 1):
        a, b = rows[i], rows[i + 1]
        if i not in eng.used_gaps and b["t"] - a["t"] >= out_gap:
            out["outages"].append({"well": well, "start": _fmt(a["t"]), "end": _fmt(b["t"]),
                                   "hours": round((b["t"] - a["t"]).total_seconds() / 3600, 2)})
    return out


def _series(d):
    """Readings by time. Always a time index, even when empty (an empty plain index cannot be compared with a time)."""
    return pd.Series(list(d.values()), index=pd.DatetimeIndex(list(d.keys())), dtype=float).sort_index()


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

    end_day = rows[-1]["t"].date() if rows else None

    def add(kind, detail, t=None):
        out.append({"well": well, "kind": kind, "detail": detail, "time": _fmt(t) if t is not None else ""})

    def hm(t):
        return f"{t:%H:%M}" if t.date() == end_day else f"{t:%d %b %H:%M}"

    pip = _series({r["t"]: r["pip"] for r in run if r["pip"] and r["pip"] > 0})
    if len(pip) >= 4:
        b, c = _median_window(pip), _median_window(pip, first=False)
        if c - b > L["pip_trend_psi"]:
            add("PIP rising", f"{b:.0f} → {c:.0f} psi (+{c - b:.0f}), peak {pip.max():.0f} at {hm(pip.idxmax())}",
                pip.idxmax())
        t_max = pip.idxmax()
        after = pip[pip.index > t_max]
        if len(after) and pip.max() - after.min() >= L["pip_drop_psi"]:
            add("PIP dropped", f"{pip.max():.0f} → {after.min():.0f} psi (-{pip.max() - after.min():.0f}) "
                               f"by {hm(after.idxmin())}", after.idxmin())
        if pip.iloc[-1] < L["pip_low_psi"]:
            above = pip[pip >= L["pip_low_psi"]]
            since = None if above.empty else pip[pip.index > above.index[-1]].index[0]
            add("PIP below 200 psi", f"since {hm(since)}" if since is not None else "whole period", since)

    vx = _series({r["t"]: r["vx"] for r in rows if r["vx"] and r["vx"] > 0})
    if len(vx):
        starts = [pd.Timestamp(e["start"]) for e in events]
        over = vx[vx > L["vib_high_g"]]
        over = over[[(v < 5.5) or any(s - pd.Timedelta(minutes=15) <= t <= s + pd.Timedelta(minutes=120)
                                      for s in starts) for t, v in over.items()]]
        if len(over):
            add("Vibration above 2 G", f"max {over.max():.2f} G at {hm(over.idxmax())} ({len(over)} readings)",
                over.idxmax())
        if len(vx) >= 4:
            b, c = _median_window(vx), _median_window(vx, first=False)
            if b >= 0.05 and c >= L["vib_double_ratio"] * b:
                add("Vibration doubled", f"{b:.2f} → {c:.2f} G")

    tm = _series({r["t"]: r["tm"] for r in run if r["tm"] is not None and r["tm"] >= IMPLAUSIBLE_TEMP_F})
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
