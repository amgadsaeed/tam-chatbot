"""The "SCADA Modules" Google Sheet: read it, compare it with ProductionLink and the BEACON emails, and write the
changes the user approved.

The Well column holds a module's whole history ("OLD-1/OLD-2/NEW-3"): the last name is the well that has it now.
Nothing is ever deleted: a removed well becomes Inactive, a moved module gets the new well added at the end.
"""
import hashlib
import json
import os
import re
from collections import Counter

import httpx

COLS = {"well": ("well",), "status": ("status",), "modem": ("modem sn",), "sim": ("sim card sn",), "sensor": ("sensor type",),
        "equip": ("surface equipment",), "ip": ("ip address", "ip"), "rtu": ("rtu",), "no": ("no.", "no", "#"), "field": ("field",),
        "comments": ("comments", "remarks")}
NAMES = {"well": "Well", "status": "Status", "modem": "Modem SN", "sim": "SIM", "sensor": "Sensor type",
         "equip": "Surface equipment", "ip": "IP address", "rtu": "RTU", "no": "NO.", "field": "Field", "comments": "Comments"}
DRIVES = {"UNICONN": ("uniconn",), "TRIOL": ("triol", "umka", "umk7", "umk-7", "ak06", "ak-06"), "INSTRUCT": ("instruct", "instrcut", "insrtuct"),
          "ADV": ("adv",), "KELTRONIC": ("keltronic", "k095", "k09"), "GCS": ("gcs",), "NOVOMET": ("novomet",)}
ON, OFF = ("online", "active"), ("inactive", "offline")      # the tabs do not all use the same words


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
                    heads = [str(c).strip() for c in cells]
                continue
            r = {k: str(cells[c]).strip() if c < len(cells) else "" for k, c in head.items()}
            r["heads"], r["cells"] = heads, [str(c) for c in cells]
            r["raw"] = {k: str(cells[c]) if c < len(cells) else "" for k, c in head.items()}
            names = history(r["well"])
            if names or r.get("modem"):
                out.append({**r, "tab": tab, "row": i + 1, "cols": head, "names": names, "now": names[-1] if names else "",
                            "online": r.get("status", "").lower() in ON})
    return out


def _tab_for(company, rows):
    """The tab of a company: 'KHALDA PETROLEUM COMPANY' -> 'KHALDA SCADA Modules'."""
    tabs = list(dict.fromkeys(r["tab"] for r in rows))
    squash = lambda s: re.sub(r"[^a-z]", "", s.lower())  # noqa: E731
    c = squash(re.sub(r"petroleum|company|comapny", "", str(company or ""), flags=re.I))
    return next((t for t in tabs if c and (squash(t).startswith(c) or c.startswith(squash(re.sub(r"scada|modules?", "", t, flags=re.I))))), None)


def _word(rows, tab, online):
    """'Online' or 'Inactive' the way this tab writes it. KHALDA's drop-down list holds ' Online', with a space: anything else
    shows there as a wrong value."""
    seen = Counter(r["raw"].get("status", "") for r in rows if r["tab"] == tab and r.get("status", "").lower() in (ON if online else OFF))
    return seen.most_common(1)[0][0] if seen else "Online" if online else "Inactive"


def _where(r):
    return f"{r['tab']} row {r['row']}"


def _writes(row, sets):
    """The cells of one row that really change: {tab, row, modem, well, sets: [{col, at, old, new}]}."""
    return {"tab": row["tab"], "row": row["row"], "modem": row.get("modem", ""), "well": row["raw"].get("well", ""),
            "sets": [{"col": c, "at": row["cols"][c], "old": row["raw"].get(c, ""), "new": v}
                     for c, v in sets if c in row["cols"] and row["raw"].get(c, "").strip() != v.strip()]}


def _hash(x):
    return hashlib.sha1(json.dumps(x).encode()).hexdigest()


def _opt(label, *parts, append=None):
    """One answer of a question. parts: (row, sets) for each row it changes. Its id is made of exactly what it writes, so
    an old button can never write something else than it said."""
    writes = [w for w in (_writes(r, sets) for r, sets in parts) if w["sets"]]
    out = {"label": label, "writes": writes, "append": append}
    out["id"] = _hash([[(w["tab"], w["modem"], w["well"], [(x["col"], x["old"], x["new"]) for x in w["sets"]]) for w in writes],
                       append and [append["tab"], append["values"], append.get("below")]])[:8]
    return out


LEAVE = "leave"        # the last answer of every question


def _rec(key, text, why, sets=(), row=None, state="", append=None, choices=(), rows=(), fact=None, once=False):
    """One recommendation. sets: [(column name, new value)] to write in `row`; choices: the answers of a question (_opt),
    when the right change is not certain; neither = something to check by hand. rows: other rows it is about.
    once: an answer does not make the reason disappear (the email still says the same), so it is asked only once."""
    out = {"text": text, "why": why, "state": state, "sets": [], "append": append, "well": row["raw"].get("well", "") if row else ""}
    if row is not None:
        out.update({k: v for k, v in _writes(row, sets).items() if k != "well"})
    out["id"] = _hash([
        key, [(s["col"], s["new"]) for s in out["sets"]], (append or {}).get("values"), out.get("tab"), out.get("modem") or out.get("row")])[:10]
    choices = [c for c in choices if c["writes"] or c["append"]]
    out["choices"] = list({c["id"]: c for c in choices}.values())
    about = [r for r in ([row] if row else []) + list(rows)]
    out["rows"] = list({(r["tab"], r["row"]): {"tab": r["tab"], "row": r["row"], "heads": r.get("heads", []), "cells": r.get("cells", [])} for r in about}.values())
    notes = list(dict.fromkeys(f"{_where(r)}: " + " ".join(r["comments"].split())[:150] for r in about if r.get("comments")))
    out["comments"] = notes[:3]
    out["once"] = once
    for k in ("remark", "quote"):
        out[k] = (fact or {}).get(k, "")
    return out


def tail(cell):
    """The end of a Well cell, where the change is: 'A/B/C' -> '…/C'."""
    names = history(cell)
    return ("…/" if len(names) > 1 else "") + names[-1] if names else ""


def changes(x):
    """What a recommendation or an answer changes, cell by cell: [{where, col, old, new}]. A new row has no old values."""
    show = lambda v: re.sub(r"\s+", " ", str(v)).strip()  # noqa: E731
    out = []
    for w in x.get("writes") or ([x] if x.get("sets") else []):
        for c in w["sets"]:
            old, new = show(c.get("old", "")), show(c.get("new", ""))
            if c["col"] == "well":
                added = len(history(new)) > len(history(old))
                old, new = tail(old), ("…/" + "/".join(history(new)[-2:]) if added and len(history(new)) > 2 else new if added else tail(new))
            out.append({"where": f"{w.get('tab', '')} row {w.get('row', '')}", "col": NAMES.get(c["col"], c["col"]), "old": old or "empty", "new": new or "empty"})
    a = x.get("append")
    if a:
        names = a.get("names") or [""] * len(a["values"])
        out += [{"where": f"{a['tab']} new row", "col": n or "", "old": "new row", "new": show(v)} for n, v in zip(names, a["values"]) if v != ""]
    return out


_SAID = re.compile(r"^(?:set Status\b|add /|(?:" + "|".join(map(re.escape, NAMES.values())) + r")(?::| ))", re.I)


def told(x):
    """(title, other lines) of a recommendation, without the steps that `changes` already shows cell by cell."""
    head, *more = steps(x["text"])
    exact = any("old" in c for c in x.get("sets") or []) or (x.get("append") or {}).get("names")
    return head, [m for m in more if not (exact and _SAID.match(m))]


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
    if text.startswith(("Please check this email", "BEACON is waiting")):        # an email's subject is never cut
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


def recommend(rows, pl_wells=(), facts=(), unclear=(), pl_before=None, pl_company="KHALDA PETROLEUM COMPANY", ignored=()):
    """What should change in the sheet, compared with what it says now. pl_wells: every well ProductionLink lists for
    pl_company; pl_before: its list in the last run (a well must be missing twice before it is called removed; None = there
    was no run before); ignored: ids the user does not want to see. Where more than one change is possible, the
    recommendation is a question with `choices`. It disappears by itself once the sheet is right."""
    out, done, held = [], set(), set()
    pl = {well_key(w): w for w in pl_wells}
    seen = {well_key(w) for w in pl_before or ()}
    current = {}
    for r in rows:
        current.setdefault(well_key(r["now"]), []).append(r)
    home = _tab_for(pl_company, rows)
    at = lambda r: (r["tab"], r["row"])  # noqa: E731
    on, off = (lambda r: ("status", _word(rows, r["tab"], True))), (lambda r: ("status", _word(rows, r["tab"], False)))

    def add(rec, *hold):
        """hold: rows this one decides about, so that no second recommendation contradicts it (unless it is ignored)."""
        out.append(rec)
        if rec["id"] not in ignored:
            held.update(at(r) for r in hold)

    def status(r, k, online):
        """The Status change to `online`, if one is needed. Where ProductionLink's own list is known it decides:
        an email can be weeks old."""
        if r["online"] == online or "status" not in r["cols"] or (pl and r["tab"] == home and (k in pl) != online):
            return []
        return [on(r) if online else off(r)]

    def moved_cell(r, name):
        return ("well", (r["raw"]["well"].rstrip().rstrip("/") + "/" + name).lstrip("/"))

    def place_sets(r, name, f):
        """Everything that changes when this module is now on `name`."""
        return [moved_cell(r, name)] + (_setup_sets(f, r, True) if f and f["kind"] == "setup" else []) + [on(r)]

    def new_row(tab, vals, **kw):
        some = next(r for r in rows if r["tab"] == tab)
        cols = some["cols"]
        line = [""] * (max(cols.values()) + 1)
        for c, v in vals.items():
            if c in cols:
                line[cols[c]] = v
        heads = (some.get("heads") or []) + [""] * len(line)
        return {"tab": tab, "values": line, "names": heads[:len(line)], "well_at": cols["well"], **kw}

    def next_no(tab):
        nums = [int(r["no"]) for r in rows if r["tab"] == tab and r.get("no", "").isdigit()]
        return max(nums) + 1 if nums else ""

    def replaced(f, k, keep):
        """The well got another module: its old row must not stay Online."""
        for x in current.get(k, []):
            if x["online"] and x is not keep and x.get("modem"):
                add(_rec(["swap", k, x["modem"]], f"{f['well']} ({_where(x)}): module {x['modem']} was replaced by "
                         f"{f.get('modem') or 'the one in the email'}, set Status to Inactive", f"Email \"{f['subject']}\"",
                         [off(x)], x, "confirmed by BEACON" if f.get("confirmed") else "asked, not confirmed yet", fact=f), x)

    def place(key, k, name, text, why, state, f=None):
        """Question: which module is `name` on? First the module of the well that was switched off in the same email, then
        modules that were on it before, then Online modules whose well left ProductionLink. None known: False."""
        busy = lambda r: bool(pl) and r["online"] and r["tab"] == home and well_key(r["now"]) in pl  # noqa: E731
        sure = [r for r in current.get(well_key((f or {}).get("after")), []) if r.get("modem")] if (f or {}).get("after") else []
        sure += [r for r in rows if k in map(well_key, r["names"][:-1]) and r.get("modem") and not busy(r)]
        free = [r for r in rows if pl and r["tab"] == home and r["online"] and r.get("modem") and well_key(r["now"]) not in pl
                and well_key(r["now"]) not in done]
        picks = list({at(r): r for r in sure + free if at(r) not in held}.values())[:4]
        opts = [_opt(f"{name} is on module {r['modem']} now ({_where(r)}, {'Online' if r['online'] else 'Inactive'} on {r['now'] or 'no well'} in the sheet)",
                     (r, place_sets(r, name, f))) for r in picks]
        nowhere = k not in pl and not any(k in map(well_key, r["names"]) for r in rows)      # else: it has moved on since
        if opts or key[0] == "pl-new" or nowhere:
            add(_rec(key, text, why, state=state, choices=opts, rows=picks, fact=f), *[r for r in picks if r in sure])
        return bool(opts) or nowhere

    last = {}
    for f in facts:                                    # facts are oldest first: the newest about a well wins,
        last[well_key(f["well"])] = f                  # and the newest about a module wins
    newest_module = {}
    for f in last.values():
        for col in ("modem", "sim"):
            if _digits(f.get(col)):
                newest_module[_digits(f[col])] = f["time"]

    for k, f in sorted(last.items(), key=lambda x: x[1]["kind"] == "deactivate"):     # a module that moved on is not switched off
        why = f"Email \"{f['subject']}\""
        state = "confirmed by BEACON" if f.get("confirmed") else "asked, not confirmed yet"
        here = sorted(current.get(k, []), key=lambda r: not r["online"])
        if f["kind"] == "deactivate":
            for r in here:
                if status(r, k, False) and at(r) not in held:
                    add(_rec(["off", k], f"{f['well']} ({_where(r)}): set Status to Inactive", why, [off(r)], r, state, fact=f), r)
                    done.add(k)
            continue
        if f["kind"] == "activate":
            if len(here) > 1 and not here[0]["online"] and status(here[0], k, True):
                add(_rec(["which", k, f["time"]], f"{f['well']} was activated, but it is the last well of {len(here)} modules and none is Online. "
                         "Which module is it on?", why, state=state, rows=here, fact=f, choices=[
                             _opt(f"Module {r['modem'] or '(no number)'} ({_where(r)})", (r, [on(r)])) for r in here[:4]]), *here)
                done.add(k)
                continue
            for r in here[:1]:
                if status(r, k, True):
                    add(_rec(["on", k], f"{f['well']} ({_where(r)}): set Status to Online", why, [on(r)], r, state, fact=f), r)
                    done.add(k)
            if not here and place(["place", k, f["time"]], k, f["well"], f"{f['well']} was activated, but no module has it as its last well in the sheet. "
                                  "Which module is on it?", why, state, f):
                done.add(k)
            continue
        tab = _tab_for(f.get("company"), rows) or (here[0]["tab"] if here else None)
        module = _find_module(f, rows, tab)
        if any(newest_module.get(_digits(f.get(c)), "") > f["time"] for c in ("modem", "sim")):
            continue                                   # the module has moved on to another well since
        name = f["well"]
        share = [g["well"] for g in last.values() if g is not f and g["time"] == f["time"] and any(
            _digits(f.get(c)) and _digits(f.get(c)) == _digits(g.get(c)) for c in ("modem", "sim"))]
        if share:                                      # a dual well: one module, two wells, each on its own row
            if module and k not in current:
                m = module[0]
                line = new_row(m["tab"], {"well": name, "status": on(m)[1], "sensor": f.get("sensor", ""),
                                          "equip": _equip_text(f) if f.get("drive_kind") else "", "rtu": _rtu_text(f, "") if f.get("drive_rtu") else ""},
                               modem=m["modem"], below=True)
                add(_rec(["dual", k, f["time"]], f"{_where(m)} ({m['modem']}): this module also has {name} "
                         f"(same module as {', '.join(share)}). How should the sheet show it?", why, state=state, rows=[m], fact=f, choices=[
                             _opt(f"Add a row for {name} right under row {m['row']}, with Modem SN and SIM left empty (as in your other tabs)", append=line)]), m)
            done.add(k)
            continue
        if module and f.get("modem") and _digits(module[0]["modem"]) != _digits(f["modem"]):
            m = module[0]
            if well_key(m["now"]) == k:
                opts = [_opt(f"The email is right: the modem was changed to {f['modem']}", (m, [("modem", f["modem"])]))]
            else:
                opts = [_opt(f"The module number in the sheet is right: {m['modem']} is on {name} now", (m, place_sets(m, name, f))),
                        _opt(f"The module number in the email is right: this row is now {f['modem']}, on {name}", (m, [("modem", f["modem"])] + place_sets(m, name, f)))]
            add(_rec(["sim", k, f["time"]], f"{name}: the email says module {f['modem']}, but its SIM {f['sim']} is on "
                     f"{_where(m)} with module {m['modem']}. Which one is right?", why, state=state, choices=opts, rows=[m], fact=f, once=True), m)
            done.add(k)
            continue
        if not module and not here:                    # a corrected name, without a module number in the email
            module = [r for r in rows if r["online"] and r["tab"] == (tab or r["tab"]) and well_key(r["now"]) not in pl and (
                well_key(r["now"]) == well_key(f.get("old")) if f.get("old") else looks_renamed(r["now"], name))]
            module = module if len(module) == 1 else []
        if module:
            r = next((x for x in module if well_key(x["now"]) == k), module[0])
            now, was_here = well_key(r["now"]), k in map(well_key, r["names"][:-1])
            # the well on the module now was switched off, or ProductionLink no longer has it: the email is the newer one
            left = last.get(now, {}).get("kind") == "deactivate" and last[now]["time"] >= f["time"] or \
                bool(pl) and r["tab"] == home and now not in pl and k in pl
            if now == k:
                rival = [x for x in here if x["online"] and x is not r and x.get("modem")]
                if rival:                              # two modules for one well: the sheet may be newer than the email
                    if r["online"]:
                        both = [r] + rival
                        add(_rec(["two", k, f["time"]], f"{name}: {len(both)} modules are Online for this well: {r['modem']} (the one in the "
                                 f"email) and {', '.join(x['modem'] for x in rival)}. Which one is really there?", why, state=state, rows=both, fact=f,
                                 choices=[_opt(f"Only {x['modem']} is there ({_where(x)})", *[(y, [off(y)]) for y in both if y is not x]) for x in both[:4]]), *both)
                    done.add(k)
                    continue
                sets = _setup_sets(f, r, False) + status(r, k, True)
                if sets:
                    add(_rec(["set", k], f"{name} ({_where(r)}) — {_words(sets, r)}", why, sets, r, state, fact=f), r)
            elif tab and r["tab"] != tab:
                line = new_row(tab, {**{c: r.get(c, "") for c in ("modem", "sim", "sensor", "equip", "ip", "rtu")},
                                     **{c: v for c, v in _setup_sets(f, r, True)}, "no": next_no(tab), "well": name, "status": _word(rows, tab, True)},
                               modem=r["modem"])
                old_off = [(r, [off(r)])] if r["online"] else []       # one module cannot stay Online in two places
                add(_rec(["tab", k, f["time"]], f"Module {r['modem']} now belongs to {name}: its place is the {tab} tab. It is on "
                         f"{_where(r)} ({r['now']}). What should I do?", why, state=state, rows=[r], fact=f, choices=[
                             _opt(f"Add it to {tab}" + (f" and set the old row ({r['now']}) to Inactive" if old_off else ""), *old_off, append=line)]), r)
            elif was_here and not left:                # it was here before: the sheet is probably newer than the email
                add(_rec(["back", k, f["time"]], f"{_where(r)} ({r['modem']}): the email puts this module on {name}, but the sheet says it has "
                         f"moved on to {r['now']}. Which one is right?", why, state=state, rows=[r], fact=f, choices=[
                             _opt(f"The email: the module is on {name} now", (r, place_sets(r, name, f)))]), r)
            else:
                rename = not was_here and (looks_renamed(r["now"], name) or now == well_key(f.get("old"))) and now not in pl
                cell = re.sub(re.escape(r["now"]) + r"\s*$", name, r["raw"]["well"].rstrip()) if rename else moved_cell(r, name)[1]
                sets = [("well", cell)] + _setup_sets(f, r, not rename) + status(r, k, True)
                head = f"{_where(r)} ({r['modem']}): well name {r['now']} → {name}" if rename else \
                    f"{_where(r)} ({r['modem']}): module moved from {r['now'] or 'no well'} {'back ' if was_here else ''}to {name}, add /{name} to the Well column"
                rest = _words(sets[1:], r)
                replaced(f, k, r)
                add(_rec(["move", k], head + (f"; {rest}" if rest else ""), why, sets, r, state, fact=f), r)
            done.add(k)
        elif f.get("modem") or f.get("sim"):
            if not tab:
                add(_rec(["new", k], f"New module {f.get('modem') or f.get('sim')} on {name}: no tab for {f.get('company') or 'its company'}", why, state=state, fact=f))
            else:
                vals = {"no": next_no(tab), "well": name, "status": _word(rows, tab, True) if not pl or tab != home or k in pl else "", "modem": f.get("modem", ""),
                        "sim": f"# {f['sim'].lstrip('# ')}" if f.get("sim") else "", "sensor": f.get("sensor", ""), "ip": f.get("ip", ""),
                        "equip": _equip_text(f) if f.get("drive_kind") else "", "rtu": _rtu_text(f, "") if f.get("drive_rtu") else ""}
                cols = next(r["cols"] for r in rows if r["tab"] == tab)
                replaced(f, k, None)
                add(_rec(["new", k], f"{tab}: add a new row for {name} — " + ", ".join(
                    f"{NAMES[c]} {str(v).strip()}" for c, v in vals.items() if v and c in cols and c not in ("well", "no")), why, state=state,
                    append=new_row(tab, vals, modem=f.get("modem") or f.get("sim")), fact=f))
            done.add(k)
        elif here:
            r = here[0]
            sets = _setup_sets(f, r, False) + status(r, k, True)
            if sets:
                add(_rec(["set", k], f"{name} ({_where(r)}) — {_words(sets, r)}", why, sets, r, state, fact=f), r)
                done.add(k)
        elif place(["place", k, f["time"]], k, name, f"{name}: the email gives its {'new name' if f['kind'] == 'rename' else 'setup'}, but not the module, and no module has it as its last well "
                   "in the sheet. Which module is on it?", why, state, f):
            done.add(k)

    # ---- the list of wells in ProductionLink against the company's tab
    if pl and home:
        why, tab_rows = "ProductionLink list of wells", [r for r in rows if r["tab"] == home]
        named = {well_key(s["new"].split("/")[-1]) for x in out for s in x["sets"] if s["col"] == "well"}
        named |= {well_key(x["append"]["values"][x["append"]["well_at"]]) for x in out if x["append"]}
        in_pl_now = {}
        for r in tab_rows:
            in_pl_now.setdefault(well_key(r["now"]), []).append(r)
        renamed = set()
        for k, w in pl.items():
            mine = in_pl_now.get(k, [])
            live = [r for r in mine if r["online"] and r.get("modem")]
            if k in named or k in done:
                continue
            if len({_digits(r["modem"]) for r in live}) > 1:
                add(_rec(["twice", k, sorted(_digits(r["modem"]) for r in live)], f"{w}: {len(live)} modules are Online for this well: "
                         f"{', '.join(r['modem'] + ' (row ' + str(r['row']) + ')' for r in live)}. Which one is really there?", "The sheet itself", rows=live,
                         choices=[_opt(f"Only {x['modem']} is there ({_where(x)})", *[(y, [off(y)]) for y in live if y is not x]) for x in live[:4]]), *live)
                continue
            if any(r["online"] for r in mine):
                continue
            if mine and last.get(k, {}).get("kind") == "deactivate":
                continue                               # switched off on request; ProductionLink may list it a little longer
            if len(mine) > 1:
                add(_rec(["pl-which", k, [r["modem"] for r in mine]], f"{w} is in ProductionLink, but it is the last well of {len(mine)} modules and none is "
                         "Online. Which module is it on?", why, rows=mine,
                         choices=[_opt(f"Module {r['modem'] or '(no number)'} ({_where(r)})", (r, [on(r)])) for r in mine[:4]]), *mine)
                continue
            if mine:
                r = mine[0]
                add(_rec(["pl-on", k], f"{w} ({_where(r)}): it is in ProductionLink, set Status to Online", why, [on(r)], r), r)
                continue
            like = [r for r in tab_rows if r["online"] and looks_renamed(r["now"], w) and well_key(r["now"]) not in pl and at(r) not in held]
            if len(like) == 1:
                r = like[0]
                renamed.add(well_key(r["now"]))
                cell = re.sub(re.escape(r["now"]) + r"\s*$", w, r["raw"]["well"].rstrip())
                add(_rec(["pl-name", k], f"{_where(r)} ({r['modem']}): well name {r['now']} → {w}, as in ProductionLink. "
                         "Is it the same well?", why, rows=[r], choices=[
                             _opt(f"Yes, the same well: correct the name to {w}", (r, [("well", cell)])),
                             _opt(f"No, two wells: the module moved from {r['now']} to {w}", (r, [moved_cell(r, w)]))]), r)
                continue
            before = [r for r in tab_rows if k in map(well_key, r["names"][:-1])]
            f = last.get(k)
            place(["pl-new", k], k, w, f"{w} is in ProductionLink but no module in the {home} tab has it now"
                  + (f". It had {', '.join(r['modem'] for r in before)} before ({', '.join('row ' + str(r['row']) for r in before)})" if before else "")
                  + ". Which module is on it?", why, "", f if f and f["kind"] != "deactivate" else None)
        for r in tab_rows:
            k = well_key(r["now"])
            if pl_before is not None and r["online"] and k and k not in pl and k not in seen and k not in done and k not in renamed and \
                    (k not in last or last[k]["kind"] == "deactivate" or last[k].get("confirmed")) and at(r) not in held:
                add(_rec(["pl-off", k], f"{r['now']} ({_where(r)}): Online in the sheet but not in ProductionLink, set Status to Inactive", why,
                         [off(r)], r), r)

    # ---- one module Online on two different wells, in any tab. Two rows under each other are a shared module, as usual
    by_modem = {}
    for r in rows:
        if r["online"] and len(_digits(r.get("modem"))) >= 5 and r["now"]:
            by_modem.setdefault(_digits(r["modem"]), []).append(r)
    for d, mine in by_modem.items():
        close = all(a["tab"] == b["tab"] and b["row"] - a["row"] == 1 for a, b in zip(mine, mine[1:]))
        if len({well_key(r["now"]) for r in mine}) > 1 and not close and not any(at(r) in held for r in mine):
            add(_rec(["shared", d, sorted(well_key(r["now"]) for r in mine)], f"Module {mine[0]['modem']} is Online on {len(mine)} wells: "
                     + " and ".join(f"{r['now']} ({_where(r)})" for r in mine) + ". Where is it really?", "The sheet itself", rows=mine,
                     choices=[_opt(f"On {x['now']} ({_where(x)})", *[(y, [off(y)]) for y in mine if y is not x]) for x in mine[:4]]), *mine)

    about = {well_key(x["now"]) for r in out for x in rows if any((y["tab"], y["row"]) == at(x) for y in r["rows"])} | done
    for u in unclear:
        day, quote = u["time"][:10], u.get("quote", "")
        if u.get("question"):
            out.append(_rec(["asks", u["subject"], u["time"]], f"BEACON is waiting for an answer: \"{u['subject']}\" ({day})",
                            "Nobody of your team answered this email yet", fact={"remark": u["question"]}))
            continue
        keys = [well_key(w) for w in u.get("wells", [])]
        if keys and not u.get("partial") and all(k in about for k in keys) and not re.search(r"\bSG\s?\d{4,}|\b89\d{3}", quote, re.I):
            continue                                   # its wells are already in a change or a question above
        mine = [r for k in dict.fromkeys(keys) for r in current.get(k, []) if at(r) not in held][:4]
        flip = lambda r: (r, [off(r) if r["online"] else on(r)])  # noqa: E731
        word = lambda r: f"{r['now']} to {'Inactive' if r['online'] else 'Online'}"  # noqa: E731
        both = [_opt("All of these: " + ", ".join(map(word, mine)), *map(flip, mine))] if len(mine) > 1 else []
        out.append(_rec(["mail", u["subject"], u["time"]], f"Please check this email by hand: \"{u['subject']}\" ({day})",
                        "The attached form could not be read completely" if u.get("partial") else "It is about a module, but the bot could not read what changed",
                        rows=mine, fact={"quote": quote}, once=True, choices=both + [_opt(f"Only set {word(r)} ({_where(r)})" if both else f"Set {word(r)} ({_where(r)})", flip(r)) for r in mine]))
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


def _new_row(a, token, below=None):
    """(row number, cells to write) of a new row: right under row `below`, else under the last used row of the tab. The
    empty row is added to the sheet first if that is needed."""
    from urllib.parse import quote
    meta = _call("GET", "", token, params={"fields": "sheets.properties(sheetId,title,gridProperties.rowCount)"})
    p = next(s["properties"] for s in meta["sheets"] if s["properties"]["title"] == a["tab"])
    if below:
        _call("POST", ":batchUpdate", token, json={"requests": [{"insertDimension": {"inheritFromBefore": True, "range": {
            "sheetId": p["sheetId"], "dimension": "ROWS", "startIndex": below, "endIndex": below + 1}}}]})
    row = below + 1 if below else len(_call("GET", f"/values/{quote(_a1(a['tab'], 'A1:Z2000'), safe='')}", token).get("values", [])) + 1
    if not below and row > p["gridProperties"]["rowCount"]:
        _call("POST", ":batchUpdate", token, json={"requests": [
            {"appendDimension": {"sheetId": p["sheetId"], "dimension": "ROWS", "length": 1}}]})
    return row, [{"range": _a1(a["tab"], f"{_letter(i)}{row}"), "values": [[v]]} for i, v in enumerate(a["values"]) if v != ""]


def load_tabs(token=None):
    token = token or _token()
    meta = _call("GET", "", token, params={"fields": "sheets.properties.title"})
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    got = _call("GET", "/values:batchGet", token, params=[("ranges", _a1(t, "A1:Z2000")) for t in titles])
    return {t: v.get("values", []) for t, v in zip(titles, got["valueRanges"])}


def _find(w, rows):
    """The row a change was made for, found again by its well, module and old values."""
    hits = [r for r in rows if r["tab"] == w["tab"] and r["raw"].get("well", "") == w["well"] and _digits(r.get("modem")) == _digits(w["modem"])
            and all(r["raw"].get(s["col"], "") == s["old"] for s in w["sets"])]
    hits = [r for r in hits if r["row"] == w["row"]] or hits
    if len(hits) != 1:
        raise SheetError("the row changed since the report, nothing was written. Press 🔄 to compare again")
    return hits[0]


def apply(rec, token=None, choice=None):
    """Write one approved recommendation, or one answer (`choice`) of a question. Every row is found again by its module,
    and every old value must still be there: if someone changed the sheet meanwhile, nothing at all is written.
    All cells go out in one request. Returns a text of what was written."""
    part = choice or rec
    writes, a = part.get("writes") or ([rec] if not choice and rec["sets"] else []), part.get("append")
    if not writes and not a:
        raise SheetError("this one has to be done by hand")
    token = token or _token()
    rows = read_tabs(load_tabs(token))
    found = [(_find(w, rows), w) for w in writes]
    below = None
    if a and a.get("below"):                           # a second well on the same module: its row goes under the first one
        mine = [r for r in rows if r["tab"] == a["tab"] and _digits(r.get("modem")) == _digits(a["modem"])]
        name = a["values"][a["well_at"]]
        if len(mine) != 1 or any(r["tab"] == a["tab"] and well_key(r["now"]) == well_key(name) for r in rows):
            raise SheetError("the rows of this module changed since the report, nothing was written. Press 🔄 to compare again")
        below = mine[0]["row"]
    elif a and any(r["tab"] == a["tab"] and _digits(a["modem"]) in (_digits(r.get("modem")), _digits(r.get("sim"))) for r in rows):
        raise SheetError("this module is already in the sheet, nothing was written")
    data = [{"range": _a1(r["tab"], f"{_letter(r['cols'][s['col']])}{r['row']}"), "values": [[s["new"]]]} for r, w in found for s in w["sets"]]
    done = [f"{_where(r)}: " + "; ".join(f"{NAMES.get(s['col'], s['col'])} '{s['old'].strip()}' → '{s['new'].strip()}'" for s in w["sets"]) for r, w in found]
    if a:
        row, cells = _new_row(a, token, below)
        data += cells
        done.append(f"new row {row} in {a['tab']}")
    _call("POST", "/values:batchUpdate", token, json={"valueInputOption": "RAW", "data": data})
    return "\n".join(done)
