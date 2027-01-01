"""Looks at every column of every tab of the SCADA sheet for values that cannot be right: a number with a digit too many,
a note in the wrong column, one SIM on two modules... It only reports; nothing here writes.

Kept out on purpose, because they are normal in this sheet: a module that is Inactive in one tab and Online in another (its
history), rows under a module with Modem SN and SIM left empty (several wells on one module), and spelling differences.
"""
import hashlib
import json
import re
from collections import Counter

from .scada import NAMES, OFF, ON, _digits, _where, tail, well_key

_IP = re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])")
_RTU = re.compile(r"RTU|VSD|SWB|\bZ|RS\s?-?\d|485|23\d|TCP|^\W*\d{1,3}\W*$", re.I)


def _n(x):
    return len(re.sub(r"\D", "", str(x or "")))


def _usual(rows, col):
    """The number of digits nearly all values of this column have; 0 when there is no clear rule."""
    c = Counter(_n(r.get(col)) for r in rows if _n(r.get(col)))
    n, hits = c.most_common(1)[0] if c else (0, 0)
    return n if hits >= 10 and hits >= 0.8 * sum(c.values()) else 0


def _sim_cards(tabs):
    """The 'Sim Cards' tab: [(row number, SIM, module)]. It has its own headers."""
    for tab, rows in tabs.items():
        low = [str(c).strip().lower() for c in rows[0]] if rows else []
        if "module sn" in low:
            sim = next((i for i, c in enumerate(low) if c.startswith("sim card")), None)
            if sim is not None:
                m = low.index("module sn")
                return tab, [(i, str(r[sim]), str(r[m])) for i, r in enumerate(rows[1:], 2) if len(r) > max(sim, m)]
    return "", []


def columns(rows):
    """Every column name of the tabs, in order of first appearance."""
    return list(dict.fromkeys(h for r in rows for h in r.get("heads", []) if h and h != "#"))


def inspect(rows, tabs=None):
    """[{id, where, well, col, now, problem}], the surest problems first."""
    out = []

    def say(r, col, problem, now=None):
        out.append({"where": _where(r), "well": tail(r["well"]), "col": NAMES.get(col, col), "now": " ".join(str(r.get(col, "") if now is None else now).split())[:80],
                    "problem": problem})

    usual = {c: _usual(rows, c) for c in ("modem", "sim")}
    for r in rows:
        for c, what in (("modem", "module number"), ("sim", "SIM number")):
            if r.get(c) and usual[c] and _n(r[c]) != usual[c]:
                say(r, c, f"{_n(r[c])} digits; a {what} in this sheet has {usual[c]}")
        ip = _IP.search(r.get("ip", ""))
        if r.get("ip") and not (ip and all(int(x) < 256 for x in ip.groups())):
            say(r, "ip", "this is not an IP address" + (": it looks like the RTU text" if re.search(r"VSD|SWB|RS\s?\d{3}", r["ip"], re.I) else ""))
        if r.get("rtu") and not _RTU.search(r["rtu"]):
            say(r, "rtu", "this is not an RTU or port: it looks like a comment")
        st = r.get("status", "").lower()
        if st not in ON + OFF + ("other",):
            say(r, "status", "no status" if not st else "unknown status word")
        empty = [NAMES[c] for c in ("sim", "sensor", "equip", "rtu") if c in r["cols"] and not r.get(c)] if r["online"] and r.get("modem") else []
        if empty:
            say(r, " + ".join(empty), "empty, although the module is Online", "empty")

    live = [r for r in rows if r["online"] and r.get("modem")]
    beside = lambda a, b: a["tab"] == b["tab"] and abs(a["row"] - b["row"]) == 1  # noqa: E731
    for c, key, what in (("sim", lambda r: _digits(r.get("sim")), "SIM"), ("ip", lambda r: (_IP.search(r.get("ip", "")) or [""])[0], "IP address")):
        groups = {}
        for r in live:
            if len(key(r)) > 6:
                groups.setdefault(key(r), []).append(r)
        for g in groups.values():
            for r in g[1:]:
                if _digits(r["modem"]) != _digits(g[0]["modem"]):
                    say(r, c, f"the same {what} is also on module {g[0]['modem']} ({_where(g[0])}), both Online")
    wells = {}
    for r in live:
        wells.setdefault(well_key(r["now"]), []).append(r)
    for g in wells.values():
        for r in g[1:]:
            if r["now"] and _digits(r["modem"]) != _digits(g[0]["modem"]):
                say(r, "well", f"this well is also Online on module {g[0]['modem']} ({_where(g[0])})", r["now"])
            elif r["now"] and not beside(r, g[0]):
                say(r, "well", f"the same well and module are Online twice, also in {_where(g[0])}", r["now"])

    tab, cards = _sim_cards(tabs or {})
    by_module = {}
    for r in sorted(rows, key=lambda r: r["online"]):           # the Online row of a module counts
        if r.get("modem") and len(_digits(r.get("sim"))) > 6:
            by_module[_digits(r["modem"])] = r
    for i, sim, module in cards:
        r = by_module.get(_digits(module))
        if r and len(_digits(sim)) > 6 and _digits(sim) != _digits(r["sim"]):
            say(r, "sim", f"the {tab} tab (row {i}) gives another SIM for this module: {' '.join(sim.split())}")
    for x in out:
        x["id"] = hashlib.sha1(json.dumps([x["where"].rsplit(" row ", 1)[0], x["well"], x["col"], x["now"], x["problem"].split(" (")[0]]).encode()).hexdigest()[:10]
    return out
