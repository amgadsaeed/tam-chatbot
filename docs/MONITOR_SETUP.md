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
- **⚙️ Settings** — how often (1, 2, 3, 4 or 6 h) and how many hours of data each export covers (12/24/48 h).
- **📄 Last report** — shows the last summary again (even when Telegram reports are off).
- **✅/⬜ Email** and **✅/⬜ Telegram** — where the reports go. At the start: email only. One of the two must stay on;
  to stop all reports use ⏸ Pause. With Telegram off, scheduled runs send nothing there except login-code questions
  and errors. If an email cannot be sent, that report goes to Telegram instead, so it is never lost.
- **✅/⬜ Charts** — attach the 1-day ProductionLink charts (see below).
- **⚡ Sudden-change limits** — press Amps, Hz, PIP, Pd, Temperature or Vibration and pick a new limit, or use a
  ready-made set (Sensitive / Normal / Relaxed). Smaller number = more alerts. It applies from the next run.

Fine-tune one limit with `/monitor_set <name> <number>`, e.g. `/monitor_set pip 80`.
Names: `amps_pct` (15 %), `hz` (2), `pip` (100 psi), `pd` (150 psi), `temp` (10 °F), `vib` (0.3 G),
`silent_min` (45 min without a value = "reading lost"), `silent_x_interval` (6),
`zero_min` (5 min at exactly 0), `frozen_min` (60 min unchanged), `frozen_temp_min` (480 min for intake temperature).

Shutdown and restart-attempt limits (also changeable with `/monitor_set`):
`vib_stop_g` (0.15 G: at or below = stopped vibration), `vib_run_g` (0.20 G), `pip_rise_stop_psi` (3 psi),
`min_stop_sec` (90 s: shorter shutdowns are ignored), `min_attempt_sec` (60 s: shortest restart attempt, measured
from the last stopped reading before it to the first stopped reading after it),
`attempt_min_signals` (2 signs needed for an attempt seen on the gauges), `attempt_window_min` (2 min),
`attempt_pip_fall_psi` (5 psi), `attempt_pd_rise_psi` (20 psi), `attempt_tm_rise_f` (1 °F),
`restart_ok_min` (10 min), `restart_pip_recover_pct` (50 %), `short_run_min` (30 min), `long_stop_h` (6 h),
`frequent_trips` (3), `abnormal_window_min` (30 min), `abnormal_amps_high_pct` (120 %), `abnormal_amps_low_pct` (50 %),
`abnormal_pip_drop_psi` (10 psi), `sensor_confirm_psi` (10 psi), `power_confirm_min` (10 min),
`reason_grace_min` (15 min), `shutdown_gap_min` (10 min), `outage_gap_min` (60 min).

Only your chat (MONITOR_CHAT_ID) can use these buttons.

## 1-day charts

For every well with restart attempts, no data, data gaps, readings lost, changes without power data or sudden changes,
the bot opens the well in ProductionLink, presses **1 D** and attaches the chart (`WELL_1D.jpg`). This takes about a
minute per well, so the report arrives later, and well requests to the bot wait until it is done.
A chart is only attached when the name in the chart's header is the right well and the period is 1 day. Charts that
could not be taken are listed at the end of the report with the reason; the report is sent anyway. Limits: 30 wells and
25 minutes per run (`MONITOR_CHART_MAX_WELLS`, `MONITOR_CHART_MAX_MIN` environment variables in the workflow).

## What the report flags

Every section is sorted newest first; inside one well, events run from oldest to newest. Next to each well name, in
every section, is its **status now**: 🔴 STOPPED since …, 🟢 RUNNING (restarted …), 🟡 JUST RESTARTED (running again for
less than about 10 minutes, too early to confirm), ⚫ NO DATA since …, 🟠 LOOKS STOPPED,
⚪ UNKNOWN (no power data to tell).

1. **Missing from export** — wells in the export list with no file in the zip.
2. **Stopped now** — each stopped well with its whole story: stops, restart attempts and restarts in time order;
   ⏰ when it has been stopped 6 h or more. **Shut down, then restarted** — the same story for wells that came back.
   They list every shutdown with start, end, duration and reason, judged from the power
   data (Status-Motor, Hz, amps) AND the downhole gauges on every well, because often only vibration, PIP, Pd and
   temperatures change. A shutdown seen on the gauges starts at the minute PIP started rising while vibration is
   ≤ 0.15 G. If the power data still says running, it is reported "power data did not show it" and the power data
   is flagged as suspect. Shutdowns under 90 s are ignored. A stop inside a data gap starts at the last data before
   the gap; if the data ends while stopped, the duration counts to the end of the data ("data ends hh:mm").
   Inside a shutdown, every **restart attempt** gets its own line ("⚠️ 18:48 restart attempt → tripped 19:01
   (13 min) — Motor Current OL Alarm"). An attempt is: one power reading of running (Status-Motor Running,
   Hz > 0.1 or amps > 5); or at least 2 of these on the gauges within 2 min — vibration back above 0.15 G, PIP falls
   5 psi, Pd rises 20 psi, motor temp rises; or a new shutdown reason while stopped. A run ends the shutdown only
   if it lasts 10 min or more, does not end in a trip and PIP comes back at least half way to its level before the
   stop (or if it lasts 30 min or more); a restart that stops again within 30 min is marked "⚠️ short run".
   Also shown: "🔁 N restart attempts, all failed", "⚠️ frequent trips (N)" (3 or more shutdowns), "no reason
   logged", "↩️ backspin seen" (Status-Backspin or negative Hz) and "⚠️ abnormal restart" (in the first 30 min:
   amps above 120 % or below 50 % of before the stop, or PIP not dropping). Stops, restarts and attempts seen on the
   gauges also appear in the Last SD table, and everything is on the Shutdowns sheet of the Excel file.
   **Data gaps** (60 min or more, data came back) and **Trend alerts** (dashboard rules: PIP rising > 25 psi,
   PIP drop ≥ 50 psi, PIP below 200 psi, vibration above 2 G or doubled, motor temp rising > 5 °F) are listed too.
3. **No data at all** — every reading of the well went silent (comms lost?).
4. **Readings lost** — one reading went silent while others still report (e.g. no motor amps).
   A reading that never had values for that well is not counted.
5. **Gauges reading 0** on a running well or a well without power data — recent ones (🔸 started …) first.
6. **Frozen readings** — the exact same value for 1 h or more (intake temperature: 8 h; Hz is not checked,
   fixed speed is normal). A temperature stuck at 14.0 °F is marked "sensor fault value". Recent ones first.
7. **Changes on wells without power data** — wells whose export has no Hz / amps; their pressure,
   temperature and vibration changes get their own section, with a hint (vibration ≈ 0 → "looks stopped").
8. **Sudden changes** — a 30-min level vs the 2 hours before, beyond the limits above, followed by the last value and
   whether it is back to normal, partly back, or still high / low.
9. Your existing shift-SD tables: shutdown reason changes, downtime indicator changes, sensor events,
   PIP/vibration start-stop changes.

10. **Long-standing gauge problems (whole period)** — gauges reading 0 or frozen for the whole period, and wells
   whose shutdowns cannot be judged, grouped at the end with one line per well.

The first line of the report counts each kind of finding (🛑 stopped now · 🔁 restarted · ⚠️ restart attempts · ...).
Things a shutdown already explains are left out: the Hz / amps of a stopped well, sudden changes during a shutdown,
and shutdown-reason and start/stop rows of wells already listed with a shutdown (they stay in the Last SD sheet).

Items that were not in the previous report are marked 🆕 (NEW in the email). Problems that cover the whole period,
and values carried over from before the period, keep the same label when the period moves, so they are only new once.

In the Excel file, rows are colored: red = stopped / shutdowns / missing / no data, orange = readings lost, zeros,
frozen, trend alerts, data gaps, restart attempts; yellow = sudden changes; green = restarted / running;
grey = long-standing problems or no power data; NEW cells in bold red.

Big exports: ProductionLink may show an "Export Notification" popup and build the file in the background
(status Queued / Accepted). The bot presses OK and waits up to 30 minutes, showing one "Not ready yet" line that
updates. To change the wait, set the `MONITOR_EXPORT_WAIT_MIN` environment variable in the workflow.

## When the login code is needed

The bot reuses its saved ProductionLink login. When Okta asks for a code (usually only after the
login expires), the bot messages you on Telegram — open the email from Okta and send the 6-digit code to
the bot within 5 minutes. If you miss it, that run fails and it tries again 20 minutes later.

## If a run fails

You get the error on Telegram with a screenshot of the page at that moment. It retries 20 minutes later.
If the same step keeps failing (for example ProductionLink changed a button), send the screenshot to
whoever maintains the bot.
