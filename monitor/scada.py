"""The "SCADA Modules" Google Sheet: read it, compare it with ProductionLink and the BEACON emails, and write the
changes the user approved.

The Well column holds a module's whole history ("OLD-1/OLD-2/NEW-3"): the last name is the well that has it now.
Nothing is ever deleted: a removed well becomes Inactive, a moved module gets the new well added at the end.
"""
import hashlib
import json
import os
import re

import httpx

COLS = {"well": ("well",), "status": ("status",), "modem": ("modem sn",), "sim": ("sim card sn",), "sensor": ("sensor type",),
        "equip": ("surface equipment",), "ip": ("ip address", "ip"), "rtu": ("rtu",), "no": ("no.", "no", "#"), "field": ("field",)}
NAMES = {"well": "Well", "status": "Status", "modem": "Modem SN", "sim": "SIM", "sensor": "Sensor type",
         "equip": "Surface equipment", "ip": "IP address", "rtu": "RTU"}
DRIVES = {"UNICONN": ("uniconn",), "TRIOL": ("triol", "umka", "umk7", "umk-7", "ak06", "ak-06"), "INSTRUCT": ("instruct", "instrcut", "insrtuct"),
          "ADV": ("adv",), "KELTRONIC": ("keltronic", "k095", "k09"), "GCS": ("gcs",), "NOVOMET": ("novomet",)}


# ----------------------------------------------------------------------------------- names and numbers
def well_key(name):
    """'WKAL_Ferris-W02' and 'WKAL.FERRIS-W2' are the same well; 'HER-05' and 'HER-E05' are not."""
    return "-".join(str(int(p)) if p.isdigit() else p for p in re.findall(r"[A-Z]+|\d+", str(name or "").upper()) if p not in ("ESP", "HPUMP", "HPS"))


def _digits(x):
    return re.sub(r"\D", "", str(x or "")).lstrip("0")


def history(cell):
    return [p.strip() for p in str(cell or "").split("/") if p.strip()]


def looks_renamed(a, b):
    """HER-E05 / HER-05: same first word and same numbers, only a letter differs."""
    a, b = well_key(a), well_key(b)
    digits = lambda k: [p for p in k.split("-") if p.isdigit()]  # noqa: E731
    return a != b and a.split("-")[0] == b.split("-")[0] and digits(a) == digits(b) and bool(digits(a))


def drives(text):
    t = str(text or "").lower()
    return {k for k, words in DRIVES.items() if any(w in t for w in words)}


def parse_rtu(text):
    """'VSD 2 RS485/Z1 RS232' in any of the sheet's spellings -> {drive_rtu, drive_port, sensor_port}; {} if unclear."""
    out = {}
    for part in re.split(r"/|\s-\s|\n", str(text or "").upper()):
        nums = re.findall(r"\d+", part)
        port = next((n for n in nums if re.fullmatch(r"485|23\d", n)), "")
        port = "RS485" if port == "485" else "RS232" if port else ""
        if re.search(r"\bZ|SENSOR", part) or (port and "sensor" not in out and re.fullmatch(r"\s*R?S?\s*-?(?:485|23\d)\s*", part) and out):
            out["sensor"] = True
            if port:
                out["sensor_port"] = port
        else:
            rtu = [n for n in nums if not re.fullmatch(r"485|23\d", n)]
            if len(rtu) == 1:
                out["drive_rtu"] = rtu[0].lstrip("0") or "0"
            if port:
                out["drive_port"] = port
    out.pop("sensor", None)
    return out


# ----------------------------------------------------------------------------------- the sheet as rows
def read_tabs(tabs):
    """{tab title: rows} -> [{tab, row (1-based), cols {name: index}, well, history, ...}] for tabs that list modules."""
    out = []
    for tab, rows in tabs.items():
        head = None
        for i, cells in enumerate(rows):
            low = [str(c).strip().lower() for c in cells]
            if head is None:
                if i < 6 and "well" in low and "modem sn" in low:
                    head = {k: next(low.index(n) for n in names if n in low) for k, names in COLS.items() if any(n in low for n in names)}
                continue
            r = {k: str(cells[c]).strip() if c < len(cells) else "" for k, c in head.items()}
            r["raw"] = {k: str(cells[c]) if c < len(cells) else "" for k, c in head.items()}
            names = history(r["well"])
            if names or r.get("modem"):
                out.append({**r, "tab": tab, "row": i + 1, "cols": head, "names": names, "now": names[-1] if names else "",
                            "online": r.get("status", "").lower() == "online"})
    return out


def _tab_for(company, rows):
    """The tab of a company: 'KHALDA PETROLEUM COMPANY' -> 'KHALDA SCADA Modules'."""
    tabs = list(dict.fromkeys(r["tab"] for r in rows))
    squash = lambda s: re.sub(r"[^a-z]", "", s.lower())  # noqa: E731
    c = squash(re.sub(r"petroleum|company|comapny", "", str(company or ""), flags=re.I))
    return next((t for t in tabs if c and (squash(t).startswith(c) or c.startswith(squash(re.sub(r"scada|modules?", "", t, flags=re.I))))), None)


def _where(r):
    return f"{r['tab']} row {r['row']}"


def _rec(key, text, why, sets=(), row=None, state="", append=None):
    """One recommendation. sets: [(column name, new value)] to write in `row`; none = something to check by hand."""
    out = {"text": text, "why": why, "state": state, "sets": [], "append": append, "well": row["raw"].get("well", "") if row else ""}
    if row is not None:
        out.update(tab=row["tab"], row=row["row"], modem=row.get("modem", ""))
        out["sets"] = [{"col": c, "at": row["cols"][c], "old": row["raw"].get(c, ""), "new": v}
                       for c, v in sets if c in row["cols"] and row["raw"].get(c, "").strip() != v]
    out["id"] = hashlib.sha1(json.dumps([
        key, [(s["col"], s["new"]) for s in out["sets"]], (append or {}).get("values"), out.get("tab"), out.get("modem") or out.get("row")]).encode()).hexdigest()[:10]
    return out


def _equip_text(f):
    name = f.get("drive_name", "")
    return " ".join(x for x in ([name, f["drive_kind"]] if f["drive_kind"] == "VSD" else [f["drive_kind"], name]) if x) + "-connected"


def _rtu_text(f, old):
    was = parse_rtu(old)
    sensor = f.get("sensor_port") or was.get("sensor_port") or ""
    drive = f"{f['drive_kind']} {f['drive_rtu']} {f.get('drive_port') or was.get('drive_port') or ''}".strip()
    return drive + (f"/Z{f.get('sensor_rtu', '1')} {sensor}" if sensor else "")


def _setup_sets(f, r, placing):
    """Cells of row r that differ from what the email says. placing: the module is new on this well, so fill everything."""
    sets = []
    if f.get("drive_kind"):
        want, have = drives(f.get("drive_name")), drives(r.get("equip"))
        swb = lambda t: bool(re.search(r"swb|switch\s?board|k09", str(t), re.I))  # noqa: E731
        both = "vsd" in r.get("equip", "").lower() or have
        if (want and not want <= have) or (f["drive_kind"] == "SWB" and not swb(r.get("equip"))) or \
                (placing and not (r.get("equip") and want and want <= have)) or (f["drive_kind"] == "VSD" and not both):
            sets.append(("equip", _equip_text(f)))
        was = parse_rtu(r.get("rtu"))
        same = was.get("drive_rtu") == (f.get("drive_rtu") or "").lstrip("0") and \
            (not f.get("drive_port") or was.get("drive_port") in (None, f["drive_port"])) and \
            (not f.get("sensor_port") or was.get("sensor_port") == f["sensor_port"]) and \
            not (f["drive_kind"] == "SWB" and re.match(r"\s*VSD", r.get("rtu", ""), re.I))
        if f.get("drive_rtu") and not same:
            sets.append(("rtu", _rtu_text(f, "" if placing else r.get("rtu"))))
    elif f.get("sensor_port") and parse_rtu(r.get("rtu")).get("sensor_port") != f["sensor_port"]:
        drive = r.get("rtu", "").split("/")[0].strip()
        sets.append(("rtu", (drive + "/" if drive else "") + f"Z{f.get('sensor_rtu', '1')} {f['sensor_port']}"))
    a, b = (re.search(r"\d+\s*k", str(x or ""), re.I) for x in (f.get("sensor"), r.get("sensor")))
    if a and (not b or _digits(a.group()) != _digits(b.group())):
        sets.append(("sensor", f["sensor"]))
    if f.get("ip") and r.get("ip") != f["ip"] and (placing or r.get("ip")):
        sets.append(("ip", f["ip"]))
    if len(_digits(f.get("sim"))) > 6 and r.get("sim") and _digits(f["sim"]) != _digits(r["sim"]):
        sets.append(("sim", f["sim"]))
    return [(c, v) for c, v in sets if c in r["cols"]]


_STEP = re.compile(r"; | — |(?<=\)): |, (?=set Status|add /|add it)|(?<=\w\w)\. (?=[A-Z])|(?<=\w\w\))\. (?=[A-Z])|, (?=(?:"
                   + "|".join(NAMES.values()) + r") )")


def steps(text):
    """A recommendation's text cut into lines: [what it is about, step, step, ...]. Nothing is left out, only the
    punctuation between the parts."""
    if text.startswith("Please check this email"):        # an email's subject is never cut
        return text.split(": ", 1)
    return [x[:1].upper() + x[1:] if i else x for i, x in enumerate(p.strip() for p in _STEP.split(text)) if x]


def _words(sets, r):
    show = lambda v: re.sub(r"\s+", " ", v).strip() or "empty"  # noqa: E731
    return "; ".join(f"{NAMES[c]}: {show(r['raw'].get(c, ''))} → {v}" for c, v in sets)


def _find_module(f, rows, tab):
    """Rows holding the email's modem (by serial, else by SIM), the company's own tab first."""
    for col in ("modem", "sim"):
        d = _digits(f.get(col))
        hits = [r for r in rows if len(d) >= 5 and _digits(r.get(col)) == d]
        if hits:
            return sorted(hits, key=lambda r: (r["tab"] != tab, not r["online"]))
    return []


def recommend(rows, pl_wells=(), facts=(), unclear=(), pl_before=None, pl_company="KHALDA PETROLEUM COMPANY"):
    """What should change in the sheet, compared with what it says now. pl_wells: every well ProductionLink lists for
    pl_company; pl_before: its list in the last run (a well must be missing twice before it is called removed; None = there was no run before). A recommendation disappears by itself once the sheet is right."""
    out, done = [], set()
    pl = {well_key(w): w for w in pl_wells}
    seen = {well_key(w) for w in pl_before or ()}
    current = {}
    for r in rows:
        current.setdefault(well_key(r["now"]), []).append(r)
    home = _tab_for(pl_company, rows)

    def status(r, k, online):
        """The Status change to `online`, if one is needed. Where ProductionLink's own list is known it decides:
        an email can be weeks old."""
        if r["online"] == online or "status" not in r["cols"] or (pl and r["tab"] == home and (k in pl) != online):
            return []
        return [("status", "Online" if online else "Inactive")]

    def replaced(f, k, keep):
        """The well got another module: its old row must not stay Online."""
        for x in current.get(k, []):
            if x["online"] and x is not keep and x.get("modem"):
                out.append(_rec(["swap", k, x["modem"]], f"{f['well']} ({_where(x)}): module {x['modem']} was replaced by "
                                f"{f.get('modem') or 'the one in the email'}, set Status to Inactive", f"Email \"{f['subject']}\"",
                                [("status", "Inactive")], x, "confirmed by BEACON" if f.get("confirmed") else "asked, not confirmed yet"))

    last = {}
    for f in facts:                                    # facts are oldest first: the newest about a well wins,
        last[well_key(f["well"])] = f                  # and the newest about a module wins
    newest_module = {}
    for f in last.values():
        for col in ("modem", "sim"):
            if _digits(f.get(col)):
                newest_module[_digits(f[col])] = f["time"]

    for k, f in last.items():
        why = f"Email \"{f['subject']}\""
        state = "confirmed by BEACON" if f.get("confirmed") else "asked, not confirmed yet"
        here = sorted(current.get(k, []), key=lambda r: not r["online"])
        if f["kind"] == "deactivate":
            for r in here:
                if status(r, k, False):
                    out.append(_rec(["off", k], f"{f['well']} ({_where(r)}): set Status to Inactive", why, [("status", "Inactive")], r, state))
                    done.add(k)
            continue
        if f["kind"] == "activate":
            for r in here[:1]:
                if status(r, k, True):
                    out.append(_rec(["on", k], f"{f['well']} ({_where(r)}): set Status to Online", why, [("status", "Online")], r, state))
                    done.add(k)
            continue
        tab = _tab_for(f.get("company"), rows) or (here[0]["tab"] if here else None)
        module = _find_module(f, rows, tab)
        if any(newest_module.get(_digits(f.get(c)), "") > f["time"] for c in ("modem", "sim")):
            continue                                   # the module has moved on to another well since
        name = f["well"]
        share = [g["well"] for g in last.values() if g is not f and g["time"] == f["time"] and any(
            _digits(f.get(c)) and _digits(f.get(c)) == _digits(g.get(c)) for c in ("modem", "sim"))]
        if share:                                      # a dual well: one module, two wells. The sheet has one name per row
            if module and k not in current:
                out.append(_rec(["dual", k], f"{_where(module[0])} ({module[0]['modem']}): this module also has {name} "
                                f"(same module as {', '.join(share)}). Add it by hand the way you keep dual wells", why, state=state))
            done.add(k)
            continue
        if module and f.get("modem") and _digits(module[0]["modem"]) != _digits(f["modem"]):
            out.append(_rec(["sim", k], f"{name}: the email says module {f['modem']}, but its SIM {f['sim']} is on "
                            f"{_where(module[0])} with module {module[0]['modem']}. Check which one is right", why, state=state))
            done.add(k)
            continue
        if not module and not here:                    # a corrected name, without a module number in the email
            module = [r for r in rows if r["online"] and r["tab"] == (tab or r["tab"]) and well_key(r["now"]) not in pl and (
                well_key(r["now"]) == well_key(f.get("old")) if f.get("old") else looks_renamed(r["now"], name))]
            module = module if len(module) == 1 else []
        if module:
            r = next((x for x in module if well_key(x["now"]) == k), module[0])
            if well_key(r["now"]) == k:
                rival = [x for x in here if x["online"] and x is not r and x.get("modem")]
                if rival:                              # two modules for one well: the sheet may be newer than the email
                    if r["online"]:
                        out.append(_rec(["two", k], f"{name}: {len(rival) + 1} modules are Online for this well: {r['modem']} (the one in the "
                                        f"email) and {', '.join(x['modem'] for x in rival)}. Which one is really there?", why, state=state))
                    done.add(k)
                    continue
                sets = _setup_sets(f, r, False) + status(r, k, True)
                if sets:
                    out.append(_rec(["set", k], f"{name} ({_where(r)}) — {_words(sets, r)}", why, sets, r, state))
            elif tab and r["tab"] != tab:
                out.append(_rec(["tab", k], f"Module {r['modem']} now belongs to {name}: add it to the {tab} tab. It is on "
                                f"{_where(r)} ({r['now']})", why, state=state))
            elif k in map(well_key, r["names"][:-1]):    # it was here before: the sheet is probably newer than the email
                out.append(_rec(["back", k], f"{_where(r)} ({r['modem']}): the email puts this module on {name}, but the sheet says it has "
                                f"moved on to {r['now']}. Check which one is right", why, state=state))
            else:
                rename = (looks_renamed(r["now"], name) or well_key(r["now"]) == well_key(f.get("old"))) and well_key(r["now"]) not in pl
                cell = re.sub(re.escape(r["now"]) + r"\s*$", name, r["raw"]["well"].rstrip()) if rename else r["raw"]["well"].rstrip().rstrip("/") + "/" + name
                sets = [("well", cell)] + _setup_sets(f, r, not rename) + status(r, k, True)
                head = f"{_where(r)} ({r['modem']}): well name {r['now']} → {name}" if rename else \
                    f"{_where(r)} ({r['modem']}): module moved from {r['now'] or 'no well'} to {name}, add /{name} to the Well column"
                rest = _words(sets[1:], r)
                replaced(f, k, r)
                out.append(_rec(["move", k], head + (f"; {rest}" if rest else ""), why, sets, r, state))
            done.add(k)
        elif f.get("modem") or f.get("sim"):
            if not tab:
                out.append(_rec(["new", k], f"New module {f.get('modem') or f.get('sim')} on {name}: no tab for {f.get('company') or 'its company'}", why, state=state))
            else:
                cols = next(r["cols"] for r in rows if r["tab"] == tab)
                nums = [int(r["no"]) for r in rows if r["tab"] == tab and r.get("no", "").isdigit()]
                vals = {"no": max(nums) + 1 if nums else "", "well": name, "status": "Online" if not pl or tab != home or k in pl else "", "modem": f.get("modem", ""),
                        "sim": f"# {f['sim'].lstrip('# ')}" if f.get("sim") else "", "sensor": f.get("sensor", ""), "ip": f.get("ip", ""),
                        "equip": _equip_text(f) if f.get("drive_kind") else "", "rtu": _rtu_text(f, "") if f.get("drive_rtu") else ""}
                line = [""] * (max(cols.values()) + 1)
                for c, v in vals.items():
                    if c in cols:
                        line[cols[c]] = v
                replaced(f, k, None)
                out.append(_rec(["new", k], f"{tab}: add a new row for {name} — " + ", ".join(
                    f"{NAMES[c]} {v}" for c, v in vals.items() if v and c in NAMES and c != "well"), why, state=state,
                    append={"tab": tab, "values": line, "modem": f.get("modem") or f.get("sim")}))
            done.add(k)
        elif here:
            r = here[0]
            sets = _setup_sets(f, r, False) + status(r, k, True)
            if sets:
                out.append(_rec(["set", k], f"{name} ({_where(r)}) — {_words(sets, r)}", why, sets, r, state))
                done.add(k)

    # ---- the list of wells in ProductionLink against the company's tab
    if pl and home:
        why, tab_rows = "ProductionLink list of wells", [r for r in rows if r["tab"] == home]
        named = {well_key(s["new"].split("/")[-1]) for x in out for s in x["sets"] if s["col"] == "well"}
        named |= {well_key(x["append"]["values"][next(r["cols"]["well"] for r in rows if r["tab"] == x["append"]["tab"])]) for x in out if x["append"]}
        in_pl_now = {}
        for r in tab_rows:
            in_pl_now.setdefault(well_key(r["now"]), []).append(r)
        renamed = set()
        for k, w in pl.items():
            mine = in_pl_now.get(k, [])
            if k in named or k in done or any(r["online"] for r in mine):
                continue
            if mine and last.get(k, {}).get("kind") == "deactivate":
                continue                               # switched off on request; ProductionLink may list it a little longer
            if mine:
                r = mine[0]
                out.append(_rec(["pl-on", k], f"{w} ({_where(r)}): it is in ProductionLink, set Status to Online", why, [("status", "Online")], r))
                continue
            like = [r for r in tab_rows if r["online"] and looks_renamed(r["now"], w) and well_key(r["now"]) not in pl]
            if len(like) == 1:
                r = like[0]
                renamed.add(well_key(r["now"]))
                cell = re.sub(re.escape(r["now"]) + r"\s*$", w, r["raw"]["well"].rstrip())
                out.append(_rec(["pl-name", k], f"{_where(r)} ({r['modem']}): well name {r['now']} → {w}, as in ProductionLink. "
                                "Check that it is the same well", why, [("well", cell)], r))
                continue
            before = [r for r in tab_rows if k in map(well_key, r["names"][:-1])]
            out.append(_rec(["pl-new", k], f"{w} is in ProductionLink but no module in the {home} tab has it now"
                            + (f". It had {', '.join(r['modem'] for r in before)} before ({', '.join('row ' + str(r['row']) for r in before)})" if before else "")
                            + ". Which module is on it?", why))
        for r in tab_rows:
            k = well_key(r["now"])
            if pl_before is not None and r["online"] and k and k not in pl and k not in seen and k not in done and k not in renamed and \
                    (k not in last or last[k]["kind"] == "deactivate" or last[k].get("confirmed")) and \
                    not any(x.get("row") == r["row"] and x.get("tab") == r["tab"] for x in out):
                out.append(_rec(["pl-off", k], f"{r['now']} ({_where(r)}): Online in the sheet but not in ProductionLink, set Status to Inactive", why,
                                [("status", "Inactive")], r))
    out += [_rec(["mail", u["subject"], u["time"]], f"Please check this email by hand: \"{u['subject']}\" ({u['time'][:10]})", "It is about a module, but the bot could not read what changed")
            for u in unclear]
    return out


# ----------------------------------------------------------------------------------- Google Sheets
API = "https://sheets.googleapis.com/v4/spreadsheets/"


class SheetError(Exception):
    pass


def configured():
    return bool(os.environ.get("GOOGLE_SA_JSON", "").strip() and os.environ.get("SCADA_SHEET_ID", "").strip())


def _token():
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    try:
        info = json.loads(os.environ["GOOGLE_SA_JSON"])
        cred = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
    except ValueError:
        raise SheetError("the GOOGLE_SA_JSON secret is not a valid key file")       # never show its content
    cred.refresh(Request())
    return cred.token


def _call(method, path, token, sheet="", **kw):
    r = httpx.request(method, API + (sheet or os.environ["SCADA_SHEET_ID"].strip()) + path, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
    if r.status_code == 403:
        raise SheetError(f"Google refused: share the {'Beacon inbox' if sheet else 'SCADA'} sheet with the service account's email address (as "
                         f"{'Viewer' if sheet else 'Editor'})")
    if r.status_code >= 400:
        raise SheetError(f"Google Sheets answered {r.status_code}")
    return r.json()


def _a1(tab, rng):
    return "'" + tab.replace("'", "''") + "'!" + rng


def _letter(i):
    return chr(65 + i)                                # the module tabs use columns A to Z


def _new_row(a, token):
    """Write a new row under the last used row of the tab. A row is added to the sheet first if it is full."""
    from urllib.parse import quote
    meta = _call("GET", "", token, params={"fields": "sheets.properties(sheetId,title,gridProperties.rowCount)"})
    p = next(s["properties"] for s in meta["sheets"] if s["properties"]["title"] == a["tab"])
    row = len(_call("GET", f"/values/{quote(_a1(a['tab'], 'A1:Z2000'), safe='')}", token).get("values", [])) + 1
    if row > p["gridProperties"]["rowCount"]:
        _call("POST", ":batchUpdate", token, json={"requests": [
            {"appendDimension": {"sheetId": p["sheetId"], "dimension": "ROWS", "length": 1}}]})
    _call("POST", "/values:batchUpdate", token, json={"valueInputOption": "RAW", "data": [
        {"range": _a1(a["tab"], f"{_letter(i)}{row}"), "values": [[v]]} for i, v in enumerate(a["values"]) if v != ""]})
    return row


def load_tabs(token=None):
    token = token or _token()
    meta = _call("GET", "", token, params={"fields": "sheets.properties.title"})
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    got = _call("GET", "/values:batchGet", token, params=[("ranges", _a1(t, "A1:Z2000")) for t in titles])
    return {t: v.get("values", []) for t, v in zip(titles, got["valueRanges"])}


def apply(rec, token=None):
    """Write one approved recommendation. The row is found again by its modem, and every old value must still be there:
    if someone changed the sheet meanwhile, nothing is written. Returns a text of what was written."""
    token = token or _token()
    rows = read_tabs(load_tabs(token))
    if rec.get("append"):
        a = rec["append"]
        if any(r["tab"] == a["tab"] and _digits(a["modem"]) in (_digits(r.get("modem")), _digits(r.get("sim"))) for r in rows):
            raise SheetError("this module is already in the sheet, nothing was written")
        return f"new row {_new_row(a, token)} in {a['tab']}"
    if not rec["sets"]:
        raise SheetError("this one has to be done by hand")
    hits = [r for r in rows if r["tab"] == rec["tab"] and r["raw"].get("well", "") == rec["well"] and _digits(r.get("modem")) == _digits(rec["modem"])
            and all(r["raw"].get(s["col"], "") == s["old"] for s in rec["sets"])]
    hits = [r for r in hits if r["row"] == rec["row"]] or hits
    if len(hits) != 1:
        raise SheetError("the row changed since the report, nothing was written. Press 🔄 to compare again")
    r = hits[0]
    data = [{"range": _a1(r["tab"], f"{_letter(r['cols'][s['col']])}{r['row']}"), "values": [[s["new"]]]} for s in rec["sets"]]
    _call("POST", "/values:batchUpdate", token, json={"valueInputOption": "RAW", "data": data})
    return f"{_where(r)}: " + "; ".join(f"{NAMES[s['col']]} '{s['old'].strip()}' → '{s['new']}'" for s in rec["sets"])
