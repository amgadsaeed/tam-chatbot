"""BEACON emails read from the bot's own Gmail over IMAP.

A Power Automate flow forwards each BEACON email from the work mailbox to this Gmail. The forwarded copy
carries a hidden line at the top of its body with the original sender, time, message id and conversation
(ESP-META::FROM=..|DATE=..|ID=..|CONV=..::), and the request forms ride along as the .xlsx attachments
they already were. We find our copies by that marker in the body, and read them with the same Gmail app
password that sends the reports (SMTP_USER / SMTP_PASS). Only read: this never sends or deletes anything.
The same mail shape as monitor/inbox.py, so the rest of the bot does not care which route is used.
"""
import email
import imaplib
import io
import os
import re
import zipfile
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header

from .beacon import read_form
from .mailbox import plain

HOST = "imap.gmail.com"
TAG = "[ESPBOT] "
_META = re.compile(r"ESP-META::(.*?)::", re.S)
_PREFIX = re.compile(r"^(?:\s*(?:FW:|FWD:|\[ESPBOT\]))+\s*", re.I)   # strip the forward tag (keep a real Re:)

# The From/Sent/To/Subject block Outlook puts on top when it forwards. It has to go: the reader takes everything below a
# "From:" line for an older, quoted email. Only the first block, at the very top; the ones further down do mark old emails.
_HEAD = re.compile(r"\A\s*(?:_{8,}\s*)?From:[^\n]*\n(?:[^\n]*\n){0,12}?[ \t]*Subject:[^\n]*(?:\n[ \t]*Importance:[^\n]*)?", re.I)


def configured():
    return all(os.environ.get(k, "").strip() for k in ("BEACON_GMAIL", "SMTP_USER", "SMTP_PASS"))


def _dec(s):
    """A mail header, with any =?utf-8?...?= parts turned back into normal text."""
    try:
        return str(make_header(decode_header(s or "")))
    except Exception:
        return s or ""


def _time(s):
    """'2026-12-28T12:11:00+00:00' (or with a space) -> aware UTC time, or None."""
    m = re.search(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)", str(s))
    try:
        return datetime.fromisoformat(f"{m[1]}T{m[2]}").replace(tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


def _meta(body):
    """The hidden ESP-META line -> {from, date, id, conv}."""
    m = _META.search(body or "")
    out = {}
    if m:
        for p in m[1].split("|"):
            if "=" in p:
                k, v = p.split("=", 1)
                out[k.strip().lower()] = v.strip()
    return out


def _forms(datas):
    """(forms, complete?). A cut .xlsx (no longer a valid zip) makes it incomplete; a whole workbook that is no request form is ignored."""
    out, whole = [], 0
    for data in datas:
        try:
            whole += zipfile.is_zipfile(io.BytesIO(data))      # an .xlsx is a zip: a cut one has lost its end
            out.append(read_form(data))
        except Exception:
            pass
    return [f for f in out if f], whole >= len(datas)


def _body_and_files(msg):
    """(body text, was it HTML?, list of .xlsx attachment bytes)."""
    html_body, text_body, files = "", "", []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        name = _dec(part.get_filename() or "")
        if name.lower().endswith(".xlsx"):
            try:
                files.append(part.get_payload(decode=True) or b"")
            except Exception:
                files.append(b"")
            continue
        if "attachment" in str(part.get("Content-Disposition") or "").lower():
            continue
        try:
            txt = (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:
            txt = ""
        if part.get_content_type() == "text/html":
            html_body += txt
        elif part.get_content_type() == "text/plain":
            text_body += txt
    return (html_body, True, files) if html_body else (text_body, False, files)


def beacon_mails(days=30, _conn=None):
    """(BEACON emails of the last `days`, oldest first; how many had no readable time). _conn is for tests."""
    M = _conn
    if M is None:
        M = imaplib.IMAP4_SSL(HOST)
        M.login(os.environ["SMTP_USER"].strip(), os.environ["SMTP_PASS"].strip())
    try:
        M.select("INBOX", readonly=True)
        data = M.search(None, "BODY", "ESP-META")[1]           # our forwarded copies all carry this marker
        nums = data[0].split() if data and data[0] else []
        since, out, bad = datetime.now(timezone.utc) - timedelta(days=days), {}, 0
        for num in nums:
            raw = M.fetch(num, "(RFC822)")[1]
            if not raw or not raw[0]:
                continue
            msg = email.message_from_bytes(raw[0][1])
            body, is_html, files = _body_and_files(msg)
            meta = _meta(body)
            t = _time(meta.get("date"))
            if t is None:
                bad += 1
                continue
            if t < since:
                continue
            text = plain({"contentType": "html" if is_html else "text", "content": _META.sub("", body)})
            text = _HEAD.sub("", text).strip()
            forms, whole = _forms(files)
            mid = meta.get("id") or _dec(msg.get("Message-ID") or num.decode(errors="ignore"))
            addr = re.search(r"[\w.+\-']+@[\w.\-]+", meta.get("from", ""))
            out[mid] = {"id": mid, "conv": meta.get("conv") or mid, "time": f"{t:%Y-%m-%dT%H:%M:%SZ}",
                        "sender": addr[0] if addr else "", "subject": _PREFIX.sub("", _dec(msg.get("Subject", ""))).strip(),
                        "forms": forms, "partial": bool(files) and not whole, "text": text}
        return sorted(out.values(), key=lambda m: m["time"]), bad
    finally:
        if _conn is None:
            try:
                M.logout()
            except Exception:
                pass
