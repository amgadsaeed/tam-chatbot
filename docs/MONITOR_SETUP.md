# Khalda ESP auto-monitor — setup and use

The Telegram bot now also exports Khalda's Facility Parameters from ProductionLink every 2 hours,
analyses them, and sends you a summary on Telegram plus an email with the Excel report.

## 1. Put the new files in your GitHub repo

Copy these into the `tam-chatbot` repository (same folders) and commit to `main`:

- `bot.py` (small changes at the top, in `browser_page`, `handle_request` and the last lines)
- the whole `monitor/` folder
- `requirements.txt` (adds `pandas` and `python-calamine`)
- `.github/workflows/run_bot.yml` (keeps the monitor settings between restarts, passes the new secrets)
- optional: `tests/` and `docs/`

Pushing to `main` restarts the bot automatically.

## 2. Find your Telegram chat id

Send `/monitor` to the bot. Because the monitor is not switched on yet, it replies with your chat id
(a number).

## 3. Make a sender email (Gmail)

1. Create a Gmail account just for these reports (e.g. `khalda.esp.monitor@gmail.com`).
2. Turn on 2-Step Verification for it (Google Account → Security).
3. Google Account → Security → App passwords → create one called "ESP monitor".
   Google shows a 16-letter password. Copy it.

## 4. Add the secrets in GitHub

Repository → Settings → Secrets and variables → Actions → New repository secret:

| Name | Value |
|---|---|
| `MONITOR_CHAT_ID` | the number from step 2 |
| `SMTP_USER` | the Gmail address from step 3 |
| `SMTP_PASS` | the 16-letter app password (no spaces) |
| `REPORT_TO` | optional — defaults to amgad.saeed@tamoilfield.com; several addresses separated by commas |

Then Actions → "Run ESP Telegram Bot 24/7" → Run workflow, to restart the bot with the new secrets.
The first run starts about a minute after the bot comes online.

> Tip: check your company mailbox's Junk folder for the first email and mark the sender as safe.

## 5. Using it (phone or desktop)

Send `/monitor` to the bot:

- **⏸ Pause / ▶️ Resume** — stop or restart the automatic runs.
- **🔄 Run now** — run immediately (also works while paused).
- **⚙️ Settings** — how often (1, 2, 3, 4 or 6 h), how many hours of data each export covers
  (12/24/48 h), and how sensitive the alerts are (Sensitive / Normal / Relaxed).
- **📄 Last report** — shows the last summary again.

Fine-tune one limit with `/monitor_set <name> <number>`, e.g. `/monitor_set pip 80`.
Names: `amps_pct` (15 %), `hz` (2), `pip` (100 psi), `pd` (150 psi), `temp` (10 °F), `vib` (0.3 G),
`silent_min` (45 min without a value = "reading lost"), `silent_x_interval` (6),
`zero_min` (5 min at exactly 0 on a running well).

Only your chat (MONITOR_CHAT_ID) can use these buttons.

## What the report flags (most important first)

1. **Missing from export** — wells in the export list with no file in the zip.
2. **Stopped now** — with the shutdown reason; and **stops / starts** during the period.
3. **No data at all** — every reading of the well went silent (comms lost?).
4. **Readings lost** — one reading went silent while others still report (e.g. no motor amps).
   A reading that never had values for that well is not counted.
5. **Gauges reading 0 on a running well** — e.g. intake pressure and vibration dropped to 0.
6. **Sudden changes** — last 30 min vs the 2 hours before, beyond the limits above.
7. Your existing shift-SD tables: shutdown reason changes, downtime indicator changes, sensor events,
   PIP/vibration start-stop changes.

Items that were not in the previous report are marked 🆕 (NEW in the email).

## When the login code is needed

The bot reuses its saved ProductionLink login. When Okta asks for a code (usually only after the
login expires), the bot messages you on Telegram — open the email from Okta and send the 6-digit code to
the bot within 5 minutes. If you miss it, that run fails and it tries again 20 minutes later.

## If a run fails

You get the error on Telegram with a screenshot of the page at that moment. It retries 20 minutes later.
If the same step keeps failing (for example ProductionLink changed a button), send the screenshot to
whoever maintains the bot.
