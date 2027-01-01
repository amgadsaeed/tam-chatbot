"""Reads the emails between TAM and BEACON support and turns them into facts about wells and SCADA modules.

Input: plain message dicts {id, conv, time (ISO), sender, subject, text, forms: [form dict]}.
Output: facts {well, kind, confirmed, time, subject, ...}. Nothing here touches the network.
Email text is only searched for known patterns; it is never followed as an instruction.
"""
import io
import re

BEACON = "beacon@bakerhughes.com"

_SUPPORT = re.compile(r"beacon[\w.\-]*@bakerhughes\.com$", re.I)      # they also answer from a second address
_CUT = re.compile(r"^\s*(?:_{8,}|-{5,}.*|from:\s.*|\*from:\*.*|on .{5,120} wrote:)\s*$", re.I | re.M)
_LINK = re.compile(
    r"\b(?P<kind>VSD|VFD|SWB|switch\s?board|zenith|sensor)\b(?P<name>[^\n/.;:]{0,60}?)\s*(?:to be |is |are |be )*(?:connected|(?:the )?same)\s*"
    r"(?:to |on |with |via )*(?P<port>RS\s?-?\s?\d{3})\s*[/,-]?\s*(?:on )?RTU\s*[-#:]?\s*(?P<rtu>\d+)", re.I)
_DRIVE_WORD = re.compile(r"\b(VSD|VFD|SWB|switch\s?board)\b", re.I)
_QUOTED = re.compile(r"[\"“”]\s*([A-Za-z][^\"“”\n]{1,200}?)\s*[\"“”]")
_RENAME = re.compile(r"\b(?:rename\b|(?:change|correct|update)\b[^\n.]{0,40}\bname\b)[^\n.]{0,40}?\b(?:to be|to|as)\s+[\"“”]?\s*(?P<new>[A-Za-z][\w.\-]*\d[\w.\-]*)"
                     r"|\bwell name is\s+[\"“”]?\s*(?P<new2>[A-Za-z][\w.\-]*\d[\w.\-]*)[\"“”]?,?\s+(?:and )?not\s+[\"“”]?\s*(?P<old>[A-Za-z][\w.\-]*\d[\w.\-]*)", re.I)
_NOT_A_WELL = re.compile(r"(?:RS|SG|RTU|K0?9|AK|UMK|UMKA|ADV|SWB|VSD|VFD)[-_]?\w*\d|Z\d+$", re.I)       # ports, serials and drive models
_DETAIL = re.compile(r"\b(?:de|re)?activat(?:e|ing)\b|\bSG\s?\d{4,}|\bRS\s?-?\d{3}\b|\bRTU\s*\d|\b89\d{3}[-\d]{8,}", re.I)
_VERB = re.compile(r"\b(?:re-?)?activat(?:e|ing)\b|\bcreate\b|\bmodule\b|\bmodem\b|\bmoved to\b|\bconnected\b", re.I)
_NAMELIKE = re.compile(r"^(?=.{3,24}$)(?=.*\d)[A-Za-z][A-Za-z0-9_.]*(?:[ -][A-Za-z0-9_.]+){0,4}$")
_DONE = re.compile(
    r"\b(?:has|have) been (?:\w+ )?(?:done|created|commissioned|activated|deactivated|changed|updated|completed|added|renamed|marked|moved to (?:the |an )?inactive)"
    r"|\bis now available\b|\b(?:we )?have (?:changed|updated|created|marked|activated|deactivated|added|renamed|completed)\b"
    r"|\bwell created\b|\bname changed\b", re.I)
_NOT_YET = re.compile(r"\b(?:case|ticket|unable|cannot|not|once|will|could you|can you|would you|please provide|awaiting|if)\b", re.I)
_SWITCH = re.compile(r"\b(?:(?P<off>deactivat\w*)|(?:re-?)?activat\w*|creat(?:e|ing))\b", re.I)
_CAVEAT = re.compile(r"\b(?:unable|not able|cannot|can't|couldn't|could not|no (?:values|data|readings?|communication|response)|not (?:communicating|responding|polling|reading|reachable)"
                     r"|failed|offline)\b", re.I)                          # "done, but we are unable to ping the modem"
_ASKS = re.compile(r"\b(?:(?:could|can|would|will) you|please (?:confirm|provide|advise|check|clarify|share|send))\b", re.I)
_POLITE = re.compile(r"\blet (?:us|me) know if\b|\bif (?:you have )?any|\banything else\b", re.I)
_TOPIC = re.compile(r"\b(?:scada|modem|sim card|new well|template|rtu|deactivate|move to inactive)\b", re.I)


def new_text(text):
    """Only what the sender typed: the quoted older messages below are dropped, or old values would come back."""
    m = _CUT.search(text or "")
    return (text[:m.start()] if m else text or "").replace("\xa0", " ").strip()


def _sentences(text):
    """The sentences of a message, without the greeting and everything from the signature on."""
    text = re.split(r"^\s*(?:(?:thanks|best|kind|warm)\b[^\n]{0,20})?\bregards\b", text, maxsplit=1, flags=re.I | re.M)[0]
    out = [re.sub(r"\s+", " ", x).strip(" \t*\u2022-") for x in re.split(r"(?<=[.!?])\s+|\n", text)]
    return [x for x in out if x and not re.match(r"(?:hi|hello|dear|team|good (?:morning|evening|afternoon))\b[^.]{0,25}$", x, re.I)]


def _short(text, n=200):
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _quote(text, well=""):
    """The sentence of an email that shows what was asked: the one naming the well, else one with a setting, else the first."""
    s = _sentences(text)
    hit = next((x for x in s if well and well.lower() in x.lower() and len(x) > len(well) + 8), None) or next((x for x in s if _DETAIL.search(x)), None) or (s[0] if s else "")
    return _short(hit)


def _proof(text, f, others=()):
    """The sentence naming the well, then the lines its settings were read from: what the user approves must be in it."""
    said = _quote(text, f["well"])
    part = _part_about(f["well"], text, others) if len(others) > 1 else text
    lines = [_short(x) for x in _sentences(part) if _LINK.search(x)] if any(k in f for k in ("drive_rtu", "sensor_rtu")) else []
    said = " / ".join(dict.fromkeys([said] + [x for x in lines if x not in said]))
    return said + (" (the values are in the attached form)" if f.get("form") else "")


def remark(text):
    """What a BEACON reply says is still not working, or what it asks for. '' when there is nothing of the kind."""
    parts = [y.strip() for x in _sentences(text) for y in re.split(r";\s+", x)]
    return _short(" ".join(x for x in parts if (_CAVEAT.search(x) or _ASKS.search(x)) and not _POLITE.search(x)), 260)


def _sides(text, names):
    """(wells to switch off, wells to switch on) of an email that asks for both: each name belongs to the verb before it.
    ([], []) when that is not clear for every name."""
    marks, low = [(m.start(), bool(m["off"])) for m in _SWITCH.finditer(text)], text.lower()
    out = {True: [], False: []}
    for n in names:
        at = [m.start() for m in re.finditer(r"(?<![\w-])" + re.escape(n.lower()) + r"(?![\w-])", low)] or [m.start() for m in re.finditer(r"\bsubject well\b", low)]
        side = {next((off for pos, off in reversed(marks) if pos < a), None) for a in at}
        if len(side) != 1 or None in side:
            return [], []
        out[side.pop()].append(n)
    return out[True], out[False]


def read_form(data):
    """The 'New Well/Modify Well Request' Excel form -> {well, company, system, model, modem, sim, ip, rtu, sensor}."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    out = {}
    labels = {"company name": "company", "well name": "well", "surface system type": "system", "surface system model": "model",
              "ip address": "ip", "port/rtu": "rtu", "icc-id": "sim", "modem serial number": "modem"}
    clean = lambda v: re.sub(r"\s+", " ", str(v)).strip()  # noqa: E731
    label = lambda s: next((k for t, k in labels.items() if s.lower().lstrip("* ").startswith(t)), None)  # noqa: E731
    for row in ws.iter_rows(max_row=80, max_col=20, values_only=True):
        cells = [clean(v) for v in row if v not in (None, "")]
        for i, c in enumerate(cells):
            m = re.match(r"sensor\s*:\s*(.+)", c, re.I)
            if m:
                out["sensor"] = m.group(1).strip()
            k = label(c)
            if k and k not in out and i + 1 < len(cells) and not label(cells[i + 1]) and not cells[i + 1].startswith("*"):
                out[k] = cells[i + 1]
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", out.get("ip", "")):
        out.pop("ip", None)
    for k, least in (("modem", 5), ("sim", 15)):              # "N/A", or a number Excel has rounded
        if len(re.sub(r"\D", "", out.get(k, ""))) < least or re.search(r"e\+", out.get(k, ""), re.I):
            out.pop(k, None)
    return out if out.get("well") else {}


def _links(text):
    """'VSD ADV to be connected RS485/RTU 2' ... -> {drive_kind, drive_name, drive_port, drive_rtu, sensor_port, sensor_rtu}."""
    out = {}
    for m in _LINK.finditer(text):
        port = "RS" + re.sub(r"\D", "", m["port"])
        if m["kind"].lower() in ("zenith", "sensor"):
            out.update(sensor_port=port, sensor_rtu=m["rtu"])
            continue
        kind, name = m["kind"], m["name"]
        inner = list(_DRIVE_WORD.finditer(name))              # "from VSD to be SWB K095": the last one is what it becomes
        if inner:
            before = name[inner[-2].end() if len(inner) > 1 else 0:inner[-1].start()]
            kind, name = inner[-1].group(0), name[inner[-1].end():]
            if not name.strip():                              # "to be K095 SWB": the model stands before the word
                name = re.split(r"\bto be\b|\bto\b|\bwith\b", before)[-1]
        if re.search(r"\bto be\s+\S", name, re.I):           # "template for well X to be INSTRUCT"
            name = re.split(r"\bto be\b", name, flags=re.I)[-1]
        if re.search(r"\b(?:of|the|for|subject|well|this)\b", name, re.I):
            name = ""                                         # "the VSD of the subject well": no model given
        out.update(drive_kind="VSD" if kind.upper() in ("VSD", "VFD") else "SWB",
                   drive_name=re.sub(r"\s+", " ", re.sub(r"\b(?:to|be|is)\b", " ", re.split(r"\+|&|\band\b", name)[0])).strip(" -,"),
                   drive_port=port, drive_rtu=m["rtu"])
    return out


def _part_about(well, text, others):
    """The part of an email that is about this well, when one email sets up several wells under their own headings."""
    low = text.lower()
    a = low.find(well.lower())
    if a < 0:
        return ""
    ends = [i for i in (low.find(o.lower(), a + len(well)) for o in others if o != well) if i > 0]
    return text[a:min(ends)] if ends else text[a:]


def _names(subject, text):
    """Well names given in quotes, or alone on a line (bullet lists)."""
    out = [p.strip() for q in _QUOTED.findall(subject + "\n" + text) for p in re.split(r"\s*(?:,|;|&|\band\b)\s*", q)
           if re.search(r"\d", p) and len(p) <= 31]
    for line in [y for x in text.splitlines() for y in (x, x.rpartition(":")[2] if ":" in x else "")]:
        line = line.strip(" \t*•·-–o\u2022").strip()
        if _NAMELIKE.match(line) and not re.search(r"\b(?:RS\d|RTU|SG ?\d)", line, re.I):
            out.append(line)
    return list(dict.fromkeys(out))


def _request(msg):
    """Facts asked for in one message from our side."""
    subject, text = msg["subject"], new_text(msg["text"])
    both = subject + "\n" + text
    base = {"time": msg["time"], "subject": re.sub(r"^(?:(?:re|fw|fwd):\s*)+", "", subject, flags=re.I).strip()}
    links, names = _links(text), _names(subject, text)
    if re.search(r"\bdeactivat", text, re.I) or (re.search(r"\bdeactivat", subject, re.I) and not _VERB.search(text)):
        if not _VERB.search(text):
            return [{**base, "kind": "deactivate", "well": w, "quote": _quote(text, w)} for w in names]
        forms = [f for f in msg.get("forms") or [] if f.get("well")]
        off, on = _sides(text, list(dict.fromkeys(names + [f["well"] for f in forms if f["well"].upper() not in {n.upper() for n in names}])))
        if not (off and on) or any(f["well"].upper() in {n.upper() for n in off} for f in forms) or (links and len(on) > 1):
            return []                           # wells moved, or not clear which is which: a person has to read this one
        rest = [x for w in on for x in _setup(base, [f for f in forms if f["well"].upper() == w.upper()], links, text) or
                [{**base, **links, "kind": "setup" if links else "activate", "well": w}]]
        for f in rest:
            f["quote"] = _proof(text, f, [x["well"] for x in msg.get("forms") or [] if x.get("well")])
            if len(off) == len(on) == 1:        # one off, one on: the module may simply have moved
                f["after"] = off[0]
        return [{**base, "kind": "deactivate", "well": w, "quote": _quote(text, w)} for w in off] + rest
    out = _ask(base, msg, text, both, links, names)
    for f in out:
        f["quote"] = _proof(text, f, [x["well"] for x in msg.get("forms") or [] if x.get("well")])
    return out


def _setup(base, forms, links, text):
    """One setup fact per attached form."""
    out = []
    for f in forms:
        extra = {k: f[k] for k in ("modem", "sim", "ip", "sensor", "company") if f.get(k)}
        mine = links if len(forms) == 1 else _links(_part_about(f["well"], text, [x["well"] for x in forms]))
        if not mine and f.get("model"):
            mine = {"drive_kind": "SWB" if "switch" in f.get("system", "").lower() else "VSD", "drive_name": f["model"],
                    **({"drive_rtu": f["rtu"]} if str(f.get("rtu", "")).isdigit() else {})}
        out.append({**base, "kind": "setup", "well": f["well"], **extra, **mine, "form": bool(extra)})
    return out


def _ask(base, msg, text, both, links, names):
    """Facts of a message that only asks for setups, names or wells to switch on."""
    out = _setup(base, [f for f in msg.get("forms") or [] if f.get("well")], links, text)
    if out:
        return out
    m = _RENAME.search(text)
    new = (m["new"] or m["new2"]).rstrip(".") if m else ""
    if new and not _NOT_A_WELL.match(new):
        olds = [m["old"].rstrip(".")] if m["old"] else [n for n in names if n.upper() != new.upper()]
        return [{**base, **links, "kind": "rename", "well": new, "old": olds[0] if olds else ""}]
    if links and len(names) == 1:
        return [{**base, "kind": "setup", "well": names[0], **links}]
    if re.search(r"\binstead of\b", text, re.I) and len(names) > 1:
        return []                               # "activate A instead of B": B must not be switched on
    if re.search(r"\bactivate\b", both, re.I) and names:
        return [{**base, "kind": "activate", "well": w} for w in names]
    if links:                                   # a setup without a clear well name: the subject may hold it
        return [{**base, "kind": "setup", "well": "", **links}]
    return []


def _confirms(text):
    return any(_DONE.search(s) and not _NOT_YET.search(_DONE.sub("", s)) for s in re.split(r"(?<=[.!?])\s+|\n|, | but ", text))


def read_mails(msgs, *own_domains):
    """(facts, unclear). Later messages of a conversation replace earlier values; a BEACON 'done' confirms what was
    asked before it, and what it says does not work is kept as `remark`. unclear: {time, subject, wells, quote, ...} of
    messages about modules that could not be read, and of BEACON questions nobody answered (`question`)."""
    def look(m, **kw):
        text = new_text(m["text"])
        names = [n for n in dict.fromkeys(_names(m["subject"], text) + [f["well"] for f in m.get("forms") or [] if f.get("well")]) if not _NOT_A_WELL.match(n)]
        return {"time": m["time"], "subject": m["subject"], "wells": names[:6], "quote": _quote(text), **kw}

    convs = {}
    for m in sorted(msgs, key=lambda m: m["time"]):
        convs.setdefault(m["conv"], []).append(m)
    facts, unclear = [], []
    for items in convs.values():
        got, topic, open_q = {}, None, None
        for m in items:
            sender = m["sender"].lower()
            if re.match(r"(?:recall:|your case|case solution|comments for case)", m["subject"], re.I):
                continue
            if _SUPPORT.match(sender):
                said, note = new_text(m["text"]), remark(new_text(m["text"]))
                sure = _confirms(said)
                for f in got.values():
                    f["confirmed"] = f["confirmed"] or sure
                    if f["kind"] != "deactivate" and (sure or note):
                        f["remark"] = note
                open_q = look(m, question=note) if _ASKS.search(note) else None
                continue
            if sender.split("@")[-1] not in [d.lower() for d in own_domains]:
                continue
            open_q = None                          # our side wrote after the question
            # an attached form that could not be read completely: a person has to look, half a setup would be wrong
            new = [] if m.get("partial") else _request(m)
            if m.get("partial") or not new and _DETAIL.search(new_text(m["text"])):      # a serial number or port we could not place
                unclear.append(look(m, partial=bool(m.get("partial"))))
            elif not new and _TOPIC.search(m["subject"] + "\n" + new_text(m["text"])):
                topic = topic or m
            for f in new:
                if f["kind"] == "rename":              # same setup as before, under the corrected name
                    others = [k for k in got if k != f["well"].upper()]
                    k = f["old"].upper() if f["old"].upper() in got else others[0] if len(others) == 1 else ""
                    before = got.pop(k, {})
                    f["old"] = f["old"] or before.get("well", "")
                    if not f["old"]:
                        topic = topic or m
                        continue
                    f = {**before, **f, "kind": "setup"}
                if not f["well"]:
                    known = list(dict.fromkeys(x["well"] for x in got.values()))
                    if len(known) != 1:
                        topic = topic or m
                        continue
                    f["well"] = known[0]
                k = f["well"].upper()
                old = got.get(k, {})
                keep = old if old.get("kind") == f["kind"] else {}
                got[k] = {**keep, **f, "confirmed": False, "remark": ""}
        facts += got.values()
        if topic and not got:
            unclear.append(look(topic))
        if open_q and (got or topic):
            unclear.append(open_q)
    return sorted(facts, key=lambda f: f["time"]), unclear
