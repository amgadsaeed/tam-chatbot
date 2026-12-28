"""Read-only link to the user's Microsoft 365 mailbox (Microsoft Graph, permission Mail.Read).

The user signs in once on Microsoft's own page; the bot never sees the password. Microsoft gives the bot a renewable
key, which is stored encrypted (the encryption key comes from the TELEGRAM_TOKEN secret, which is never stored).
Used for two things only: the ProductionLink login code, and the emails to and from BEACON support.
"""
import base64
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import state
from .beacon import BEACON, read_form

LOGIN = "https://login.microsoftonline.com/"
GRAPH = "https://graph.microsoft.com/v1.0/me/"
SCOPE = "openid profile offline_access https://graph.microsoft.com/Mail.Read"
CODE_SENDER = "loginsupport@sso.bakerhughes.com"
CODE_SUBJECT = "one-time verification code"
MAX_MAILS = 200


class MailError(Exception):
    pass


def configured():
    return bool(os.environ.get("MS_CLIENT_ID", "").strip() and os.environ.get("MS_TENANT_ID", "").strip()
                and os.environ.get("TELEGRAM_TOKEN"))


def _box():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("mail-link|" + os.environ.get("TELEGRAM_TOKEN", "")).encode()).digest()))


def linked():
    """The linked email address, or ''."""
    st = state.load()
    return st.get("mail_user", "") if st.get("mail_key") and configured() else ""


def unlink():
    with state.change() as st:
        st.update(mail_key="", mail_user="", auto_code=False)


def _post(path, data):
    r = httpx.post(f"{LOGIN}{os.environ['MS_TENANT_ID'].strip()}/oauth2/v2.0/{path}",
                   data={"client_id": os.environ["MS_CLIENT_ID"].strip(), **data}, timeout=30)
    try:
        return r.json()
    except ValueError:
        raise MailError(f"Microsoft's sign-in service answered {r.status_code}")


def _why(d):
    """Microsoft's own short reason, without anything secret."""
    text = str(d.get("error_description") or d.get("error") or "unknown reason").split("\r\n")[0].split(" Trace ID")[0]
    hint = " → your IT admin has to approve the app" if re.search(r"AADSTS(?:65001|90094|90095|650\d\d)", text) else \
        " → your company blocks this way of signing in; ask IT" if re.search(r"AADSTS(?:53003|530\d\d|50105)", text) else ""
    return text[:250] + hint


def _keep(tokens, user=None):
    with state.change() as st:
        if user is None and not st["mail_key"]:
            return                                   # the link was removed while the key was being renewed
        if tokens.get("refresh_token"):
            st["mail_key"] = _box().encrypt(tokens["refresh_token"].encode()).decode()
        if user is not None:
            st["mail_user"] = user


def start_link():
    """{user_code, verification_uri, device_code, interval, expires_in}: the user opens the page and types the code."""
    d = _post("devicecode", {"scope": SCOPE})
    if "device_code" not in d:
        raise MailError(_why(d))
    return d


def finish_link(d, sleep=time.sleep):
    """Wait until the user has signed in. Returns the linked address."""
    wait, end = int(d.get("interval", 5)), time.monotonic() + int(d.get("expires_in", 900))
    while time.monotonic() < end:
        sleep(wait)
        t = _post("token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": d["device_code"]})
        if t.get("access_token"):
            if not t.get("refresh_token"):
                raise MailError("Microsoft gave no renewable key, so the link would end within an hour")
            user = ""
            try:
                part = t["id_token"].split(".")[1]
                user = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("preferred_username", "")
            except (KeyError, IndexError, ValueError):
                pass
            if not user:
                raise MailError("Microsoft did not say which mailbox this is")
            _keep(t, user)
            return user
        if t.get("error") == "slow_down":
            wait += 5
        elif t.get("error") != "authorization_pending":
            raise MailError(_why(t))
    raise MailError("the sign-in was not finished in time")


def _access():
    from cryptography.fernet import InvalidToken
    st = state.load()
    if not st.get("mail_key"):
        raise MailError("the mailbox is not linked")
    try:
        key = _box().decrypt(st["mail_key"].encode()).decode()
    except InvalidToken:
        raise MailError("the mailbox link can no longer be opened (the bot token changed): link it again with /email")
    t = _post("token", {"grant_type": "refresh_token", "refresh_token": key, "scope": SCOPE})
    if not t.get("access_token"):
        raise MailError("the mailbox link has ended, link it again with /email: " + _why(t))
    _keep(t)
    return t["access_token"]


def _get(url, token, params=None, raw=False):
    r = httpx.get(url if url.startswith("https://graph.microsoft.com/") else GRAPH + url, params=params, timeout=60,
                  headers={"Authorization": f"Bearer {token}", "Prefer": 'outlook.body-content-type="text"'})
    if r.status_code >= 400:
        raise MailError(f"the mailbox answered {r.status_code}")
    return r.content if raw else r.json()


def plain(body):
    """Text of a message body, whichever way Microsoft sent it."""
    text = (body or {}).get("content") or ""
    if (body or {}).get("contentType", "").lower() == "html":
        text = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", text)
        text = re.sub(r"\s*[\r\n]+\s*", " ", text)        # Outlook breaks the source lines in the middle of a sentence
        text = re.sub(r"(?i)<hr\b[^>]*>", "\n" + "_" * 32 + "\n", text)
        text = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|tr|h\d|td)>", "\n", text)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
    return text.replace("\r", "").replace("\xa0", " ")


# ----------------------------------------------------------------------------------- the login code
def find_code(msgs, since):
    """The 6-digit code of the newest genuine code mail that arrived after `since` (UTC), or ''."""
    good = []
    for m in msgs:
        at = datetime.fromisoformat(m["receivedDateTime"][:19]).replace(tzinfo=timezone.utc)
        if at < since or (m.get("from") or {}).get("emailAddress", {}).get("address", "").lower() != CODE_SENDER \
                or m.get("subject", "").strip().lower() != CODE_SUBJECT:
            continue
        hit = re.search(r"code for verification:\s*(\d{6})(?!\d)", plain(m.get("body")))
        if hit:
            good.append((at, hit.group(1)))
    return max(good)[1] if good else ""


def wait_for_code(since, seconds=100, sleep=time.sleep):
    """Look for the code mail for a while; '' when none came. The code is only returned, never stored or written down."""
    token, end = _access(), time.monotonic() + seconds
    since = since - timedelta(seconds=5)                 # clocks may differ a little
    while True:
        d = _get("messages", token, {
            "$filter": f"receivedDateTime ge {since:%Y-%m-%dT%H:%M:%SZ} and from/emailAddress/address eq '{CODE_SENDER}'",
            "$orderby": "receivedDateTime desc", "$top": "5", "$select": "receivedDateTime,from,subject,body"})
        code = find_code(d.get("value", []), since)
        if code or time.monotonic() >= end:
            return code
        sleep(5)


# ----------------------------------------------------------------------------------- BEACON emails
def beacon_mails(days=30):
    """Emails from and to BEACON support, with the Excel request forms already read. Oldest first."""
    token = _access()
    day = datetime.now(timezone.utc) - timedelta(days=days)
    d = _get("messages", token, {"$search": f'"participants:{BEACON} AND received>={day:%Y-%m-%d}"', "$top": "50",
                                 "$select": "id,conversationId,receivedDateTime,from,subject,body,uniqueBody,hasAttachments,isDraft"})
    items = d.get("value", [])
    while d.get("@odata.nextLink") and len(items) < MAX_MAILS:
        d = _get(d["@odata.nextLink"], token)
        items += d.get("value", [])
    out = []
    for m in items:
        if m.get("isDraft"):
            continue
        sender = (m.get("from") or {}).get("emailAddress", {}).get("address", "")
        forms = []
        if m.get("hasAttachments") and sender.lower() != BEACON:
            for a in _get(f"messages/{m['id']}/attachments", token, {"$select": "id,name,size"}).get("value", []):
                if a.get("name", "").lower().endswith(".xlsx") and a.get("size", 0) < 3_000_000:
                    try:
                        forms.append(read_form(_get(f"messages/{m['id']}/attachments/{a['id']}/$value", token, raw=True)))
                    except MailError:
                        raise
                    except Exception:            # not a readable request form
                        pass
        out.append({"id": m["id"], "conv": m.get("conversationId") or m["id"], "time": m["receivedDateTime"], "sender": sender,
                    "subject": m.get("subject") or "", "text": plain(m.get("uniqueBody")).strip() or plain(m.get("body")),
                    "forms": [f for f in forms if f]})
    return sorted(out, key=lambda m: m["time"])
