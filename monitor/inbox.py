"""BEACON emails from the "Beacon inbox" Google Sheet, which a Power Automate flow fills (docs/MONITOR_SETUP.md).

First row = headings: Id, Time, From, Subject, Conversation, Body, Forms, Form1, Form2 ... One row per email.
Body is the start of the email as HTML. Forms is the number of attached .xlsx files; Form1, Form2 ... are the pieces of
those files (base64, files joined with "|"), because one cell holds at most 50 000 characters. Every piece starts with
"b64:", so that Google cannot take it for a formula. Only read, never written.
"""
import base64
import io
import os
import re
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from . import scada
from .beacon import read_form
from .mailbox import plain

NEEDED = ("id", "time", "from", "subject", "body")


def configured():
    return bool(os.environ.get("BEACON_SHEET_ID", "").strip() and os.environ.get("GOOGLE_SA_JSON", "").strip())


def _time(cell):
    """'UTC 2026-12-28T12:11:00+00:00' -> aware UTC time, or None."""
    m = re.search(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)", str(cell))
    try:
        return datetime.fromisoformat(f"{m[1]}T{m[2]}").replace(tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


def _forms(pieces, count):
    """(forms, complete?). A cut or missing file makes it incomplete; a whole workbook that is no request form does not."""
    files, out, whole = [f for f in "".join(pieces).split("|") if f], [], 0
    for f in files:
        try:
            data = base64.b64decode(f, validate=True)
            whole += zipfile.is_zipfile(io.BytesIO(data))        # an .xlsx is a zip: a cut one has lost its end
            out.append(read_form(data))
        except Exception:
            pass
    return [f for f in out if f], whole >= count


def beacon_mails(days=30, token=None):
    """(emails of the last days, oldest first; how many rows had no readable time)."""
    token, sid = token or scada._token(), os.environ["BEACON_SHEET_ID"].strip()

    def get(path, **kw):
        return scada._call("GET", path, token, sheet=sid, **kw)
    tab = get("", params={"fields": "sheets.properties.title"})["sheets"][0]["properties"]["title"]
    rng = lambda a: scada._a1(tab, a)  # noqa: E731
    heads = [str(h).strip().lower() for h in (get("/values/" + quote(rng("A1:Z1"), safe="")).get("values") or [[]])[0]]
    missing = [h for h in NEEDED if h not in heads]
    if missing:
        raise scada.SheetError("the Beacon inbox sheet has no column " + ", ".join(m.capitalize() for m in missing))
    col = scada._letter(heads.index("time"))
    times = get("/values/" + quote(rng(f"{col}2:{col}"), safe="")).get("values", [])
    since, want, bad = datetime.now(timezone.utc) - timedelta(days=days), [], 0
    for i, v in enumerate(times, 2):
        t = _time(v[0]) if v else None
        bad += bool(v) and t is None
        if t and t >= since:
            want.append(i)
    out = {}
    for a in range(0, len(want), 20):            # the bodies are big: only the recent rows, a few at a time
        got = get("/values:batchGet", params=[("ranges", rng(f"A{i}:Z{i}")) for i in want[a:a + 20]])
        for vr in got["valueRanges"]:
            line = (vr.get("values") or [[]])[0]
            r = {h: str(line[i]) if i < len(line) else "" for i, h in enumerate(heads) if h}
            n = int(r.get("forms", "")) if r.get("forms", "").strip().isdigit() else 0
            forms, whole = _forms([r[h].strip().removeprefix("b64:") for h in heads if re.fullmatch(r"form\d+", h)], n)
            addr = re.search(r"[\w.+\-']+@[\w.\-]+", r["from"])
            out[r["id"]] = {"id": r["id"], "conv": r.get("conversation") or r["id"], "time": f"{_time(r['time']):%Y-%m-%dT%H:%M:%SZ}",
                            "sender": addr[0] if addr else "", "subject": r["subject"], "forms": forms, "partial": n > 0 and not whole,
                            "text": plain({"contentType": "html", "content": r["body"]}).strip()}
    return sorted(out.values(), key=lambda m: m["time"]), bad
