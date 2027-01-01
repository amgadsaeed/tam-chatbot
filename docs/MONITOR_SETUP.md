# Khalda ESP auto-monitor — setup and use

The Telegram bot now also exports Khalda's Facility Parameters from ProductionLink every 2 hours,
analyses them, and sends you a summary on Telegram plus an email with the Excel report.

## 1. Put the new files in your GitHub repo

Copy these into the `tam-chatbot` repository (same folders) and commit to `main`:

- `bot.py` (small changes at the top, in `browser_page`, `handle_request` and the last lines)
- the whole `monitor/` folder
- `requirements.txt` (adds the packages the monitor needs)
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
| `BEACON_GMAIL` | optional — set to `1` to read BEACON emails from the Gmail (see *BEACON emails to the bot's Gmail*) |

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
- **✅/⬜ Other companies** — the second email (see below).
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
`power_quiet_min` (30 min), `slow_stop_min` (5 min),
`attempt_pip_fall_psi` (5 psi), `attempt_pd_rise_psi` (20 psi),
`restart_ok_min` (10 min), `restart_pip_recover_pct` (50 %), `short_run_min` (30 min), `long_stop_h` (6 h),
`frequent_trips` (3), `abnormal_window_min` (30 min), `abnormal_amps_high_pct` (120 %), `abnormal_amps_low_pct` (50 %),
`abnormal_pip_drop_psi` (10 psi), `sensor_confirm_psi` (10 psi), `power_confirm_min` (10 min),
`reason_grace_min` (15 min), `shutdown_gap_min` (10 min), `outage_gap_min` (60 min).

Only your chat (MONITOR_CHAT_ID) can use these buttons.

## 1-day charts

For every well named in any section of the report (all except *All wells*), most urgent first, the bot opens the well in ProductionLink, presses **1 D** and attaches the chart (`WELL_1D.jpg`). ProductionLink's 1 D view
runs from yesterday 00:00 to now, so it shows 24 to 48 hours. Six tabs work side by side. If wells fail, the bot tries them
again with three tabs, then one at a time. Well requests to the bot wait until the charts are done.
A chart is only attached when the name in the chart's header is the right well and the period is the 1 D view. Charts that
could not be taken are listed at the end of the report with the reason; the report is sent anyway. The bot waits up to a minute for
the trends: the readings the export has for the well (Hz, amps, PIP, Pd, motor temperature) must be on the picture. If one is
missing it tries that well again; if it is still missing the picture is sent and the report says which trend is not on it. If 3 or more fail, a
picture of the ProductionLink page (`charts_error.png`) comes with the report. `/monitor` shows how long the last run took, step by step.
Limits (environment variables in the workflow): `MONITOR_CHART_TABS` (6; use 3 or 1 if many charts fail),
`MONITOR_CHART_MAX_WELLS` (60), `MONITOR_CHART_MAX_MIN` (20). At the time limit the report goes out with the charts that are ready.

## The other companies email

After each Khalda report is sent, the bot exports every other company your ProductionLink login can see and sends one
separate email. It starts with a list of the companies, then comes the full report of each one, made the same way as Khalda's:
the same sections, NEW marks, 1-day charts, limits and "All wells" table, and one Excel file per company. Only the SCADA sheet part
is not repeated. The charts of all companies are taken together at the end: at most 60 (`MONITOR_CHART_MAX_WELLS`), wells
without any data last. The chart switch in `/monitor` counts for both emails. The first email after an update marks everything as NEW.
It needs the Email switch on, and it goes to the same addresses (`REPORT_TO`).
Up to 5 companies are exported at the same time, each in its own browser tab. To change this number, set
`MONITOR_OTHERS_TABS` in `run_bot.yml` (1 = one after the other). If a well request comes in from Telegram meanwhile, no new
company is started until the request had its turn; it waits for the open tabs to finish. If companies fail with "not ready"
or "wells of another company", set the number to 3.
It stops 10 minutes before the next Khalda run is due, and never takes more than 60 minutes (`MONITOR_OTHERS_MAX_MIN`).
Companies it had no time for are named in the email and go first next time. A company that fails is tried once more alone,
then named with the reason. New companies are found automatically. `/monitor` shows how the last one went.

## How the report is laid out

**Email:** one small table per type of finding (Well | Detail | NEW), then *All wells*. The first line of every detail is the
well's status now. The 1 D charts are shown inside the email, each
under the first table that names the well.

**Telegram and the Excel *Summary*:** each well appears **once**, with everything that happened to it in time order, in one of these groups:
**Stopped now** · **Was down, running now** · **No data** · **Needs a look** (sudden changes, readings lost, data gaps, zero or
frozen gauges) · **Slow trends**. Wells are newest first. Whole-period gauge problems are one short list at the end, by
problem. In the Excel file: *Shutdowns* = every stop and
restart attempt, *All wells* = every well with its status, *Details* = every finding by type.

## How running, stopped and restarted are decided

- **Restarted** on the gauges = vibration back above 0.15 G **and** (PIP dropping **or** Pd increasing) compared with the
  last stopped readings. Motor temperature is not used: it also rises after a stop. Vibration alone, or a PIP drop alone,
  is not a restart, and neither is a PIP / Pd that was already moving that way while stopped.
- Every restart shows its proof, e.g. "Restarted after 6.3 h — Vib 0.01 → 0.36 G, PIP 1086 → 932 psi". If only the power data
  says so, the report says "power data only", or "the gauges do NOT confirm it".
- **Stopped** on the gauges = vibration at or below 0.15 G and PIP rising (or Pd falling), also when it moves slowly.
- Power data that has been silent for 30 min says nothing about now; the gauges decide.
- A set speed (Hz) alone, with no "Running" and no amps while the vibration stays at stopped level, is not a restart.
- One single stopped-level reading between running readings is not a stop.

## What the report flags

Next to each well name is its **status now**: 🔴 STOPPED since …, 🟢 RUNNING (restarted …), 🟡 JUST RESTARTED (running again for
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
   Hz > 0.1 or amps > 5); or, on the gauges, vibration back above 0.15 G and (PIP falls 5 psi or Pd rises 20 psi);
   or a new shutdown reason while stopped. A run ends the shutdown only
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

The first lines of the *Summary* sheet count each kind of finding (🛑 stopped now · 🔁 restarted · ⚠️ restart attempts · ...).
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

With the mailbox linked and *automatic code* on (next chapter), the bot reads the code by itself and only tells you.
It asks for one automatic code per login. If no code email arrives in about 100 seconds, or the code is refused, it asks you as before.

## Default user

In the monitor's own chat the bot uses your own user (the one whose email gets the reports) without asking. In other chats it asks
once and keeps the user you choose.
`/account` shows it and changes it. The bot has one shared browser login, so a new choice counts from the next login.

## BEACON emails to the bot's Gmail (`/email`)

What it is for: the bot reads the emails to and from beacon@bakerhughes.com without a link to your mailbox. A Power Automate
flow called "Beacon inbox" forwards each of those emails to the bot's own Gmail (the same address that sends the reports). The
bot only reads that Gmail. Login codes do not come this way: the bot asks for them on Telegram.

How the flow works: every hour it takes the BEACON emails of the last 3 hours from your *Inbox* and *Sent Items*. For each one
it forwards a copy to the bot's Gmail — the request forms travel along as the Excel files they are, and a tiny hidden line at the
top of the copy carries who the email was from and when. **Five minutes later the flow removes that copy from your Sent folder**
(it moves it to *Deleted Items*, so you can still get it back there for about 30 days). The same email can be copied two or
three times; the bot counts it once.

Why Gmail and not a Google Sheet: an earlier version copied the emails into a Google Sheet, but Google kept answering "too many
requests" and the emails arrived very slowly. Gmail has none of that limit, and the forms arrive as real Excel files instead of
being cut into pieces.

Setup on the bot's side:

1. The bot already has the Gmail from *Make a sender email (Gmail)* above (`SMTP_USER` and `SMTP_PASS`). Nothing new to make.
   The bot reads the Gmail with the same app password it uses to send — Gmail's IMAP is on by default, so there is nothing to switch on.
2. Add the GitHub secret `BEACON_GMAIL` with the value `1`. This tells the bot to read BEACON emails from the Gmail. Restart the bot.
   (If you had the old sheet route, you can remove `BEACON_SHEET_ID` afterwards. While both are set, the Gmail is used.)
3. In the flow (see below), the **To** of the "Forward an email" step must be the bot's Gmail address.
4. Send `/email` to the bot. It shows how many emails it can read and the newest one.

Good to know:

- Company emails are copied to the bot's Gmail this way. Keep that Gmail private.
- Only emails that arrive while the flow is on are copied. Older ones, or ones missed while it was off for more than 3 hours,
  are not in the Gmail, so the bot does not know them.
- The 5-minute removal is not permanent: the copy goes to your *Deleted Items*, where you or IT can still find it. If you would
  rather it be deleted for good, say so and the flow's delete step can be set to permanent.
- To stop it: https://make.powerautomate.com → *My flows* → "Beacon inbox" → *Turn off*.
- No new emails? Open the flow there and look at *28-day run history*. If your work password changed, press *Fix connection*.

## Link your mailbox directly (`/email`)

Only if IT allows it. Not needed when the Gmail route above is in use.

What it is for: the ProductionLink login code, and the emails to and from beacon@bakerhughes.com.
What it can do: only read. It cannot send, change or delete. But Microsoft's permission covers the **whole** mailbox.

Before you start: check that the GitHub repository is **private**, and ask IT whether this is allowed. An automatic
login code means the second login step no longer needs a person.

1. Open https://entra.microsoft.com → *App registrations* → *New registration*. Name: "ESP monitor".
   Account type: *this organization only*. No redirect address. (If the page is blocked for you, IT has to do steps 1 to 3.)
2. In the app: *Authentication* → *Allow public client flows* → **Yes** → Save.
3. *API permissions* → *Add* → *Microsoft Graph* → *Delegated* → `Mail.Read` → Add. If it says that admin consent is
   needed, IT presses *Grant admin consent*. No client secret is needed.
4. From the app's *Overview* page copy two values into GitHub secrets: *Application (client) ID* → `MS_CLIENT_ID`,
   *Directory (tenant) ID* → `MS_TENANT_ID`. Restart the bot.
5. Send `/email` to the bot → **🔗 Link my mailbox** → open the page, type the code, sign in with your work email.
6. Optional: press **🔑 Turn automatic code on**. It works only in the monitor's own chat and only for the user whose
   email is the linked mailbox.

The link is stored encrypted together with the monitor settings. The code itself is never stored or shown.
To end it: `/email` → *Remove the link*, and remove the app at https://myapps.microsoft.com.
If the link is not used for 90 days, or your password changes, link again.

## The SCADA sheet (`/sheet`)

With every report the bot compares the SCADA Modules sheet with (1) the list of wells in ProductionLink and (2) the last 30 days
of BEACON emails, including the attached request forms. The recommended changes are the **last** part of the email. New
ones also come on Telegram with an **Apply** and an **Ignore** button. Nothing is written until you press Apply.

- The last name in the *Well* cell is the module's well now. A moved module gets the new well added at the end; the history stays.
- A removed well becomes *Inactive*. Rows are never deleted. A well must be missing from ProductionLink in two runs first.
- On the Khalda tab ProductionLink decides about Online and Inactive, because an email can be weeks old.
- If a well got another module, the bot also recommends *Inactive* for the old module's row.
- Each change shows the column, the value now and the new value, with the sentence from the email and any warning from BEACON.
- **Questions:** when more than one answer is possible, the bot sends one message per question with a picture of the rows.
  Each answer (A, B, C...) shows exactly what it writes. Press one and it is written at once. The last answer always leaves the
  sheet as it is, and the bot does not ask again. At most 4 questions come after one report; `/sheet` shows the rest.
- A question about an email is asked only once: after your answer it does not come back.
- **Points to look at:** every run also checks every column of every tab for values that look wrong (a modem or SIM number with a
  wrong length, text in the wrong column, the same SIM or well on two modules, empty cells on Online rows). New ones are in the email;
  the button **Points to look at** under `/sheet` shows all of them. The bot never changes these itself.
- The picture is drawn from the sheet's data; it is not a photo of the Google page. Yellow cells change: red is now, green is after.
- An email the bot cannot read for certain is listed as "Please check this email by hand".
- Changes of drive, switchboard or connection can only come from the emails: the ProductionLink export does not show them.
- Each line says "confirmed by BEACON" or "asked, not confirmed yet".
- Only the Khalda tab is compared with ProductionLink. Emails are used for all tabs.
- Before writing, the bot checks that the well name and the old values are still the same. If somebody changed the row meanwhile, it writes nothing.

Setup:

1. Open https://console.cloud.google.com → make a project → *APIs & Services* → enable **Google Sheets API**.
2. *Credentials* → *Create credentials* → *Service account* (a robot user with its own email address) → open it → *Keys* →
   *Add key* → JSON. A file is downloaded. Keep it private.
3. In the sheet press *Share* and add the service account's email address as **Editor**.
4. GitHub secrets: the whole text of the JSON file → `GOOGLE_SA_JSON`; the part of the sheet's address between `/d/` and
   `/edit` → `SCADA_SHEET_ID`. Restart the bot, delete the downloaded file, press **🔄 Run now**.

## If a run fails

You get the error on Telegram with a screenshot of the page at that moment. It retries 20 minutes later.
If the same step keeps failing (for example ProductionLink changed a button), send the screenshot to
whoever maintains the bot.
