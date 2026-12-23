"""Send the report by email over SMTP (e.g. a Gmail account with an app password).

Settings come from environment variables (GitHub secrets):
  SMTP_USER, SMTP_PASS        sender login (Gmail address + 16-letter app password)
  SMTP_HOST=smtp.gmail.com    SMTP_PORT=587 (STARTTLS) or 465 (SSL)
  REPORT_TO                   one or more addresses, comma separated
"""
import mimetypes
import os
import smtplib
import ssl
from email.message import EmailMessage

DEFAULT_TO = "amgad.saeed@tamoilfield.com"


def configured():
    return bool(os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASS"))


def recipients():
    raw = os.environ.get("REPORT_TO") or DEFAULT_TO
    return [a.strip() for a in raw.split(",") if a.strip()] or [DEFAULT_TO]


def send_email(subject, html_body, attachments):
    if not configured():
        raise RuntimeError("Email is not set up (SMTP_USER / SMTP_PASS secrets are missing).")
    user, pwd = os.environ["SMTP_USER"], os.environ["SMTP_PASS"]
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    to = recipients()

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("SMTP_FROM", user)
    msg["To"] = ", ".join(to)
    msg.set_content("This report is best viewed as HTML. The Excel file is attached.")
    msg.add_alternative(html_body, subtype="html")
    for p in attachments:
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        main, sub = ctype.split("/", 1)
        with open(p, "rb") as f:
            msg.add_attachment(f.read(), maintype=main, subtype=sub, filename=os.path.basename(p))

    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=180) as s:
            s.login(user, pwd)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=180) as s:
            s.starttls(context=ctx)
            s.login(user, pwd)
            s.send_message(msg)
