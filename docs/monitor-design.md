# Khalda ESP auto-monitor — design (approved 2026-12-18)

## Why
Every 2 hours, catch anything on the 70 Khalda ESP wells that a manual routine check could miss:
shutdowns, sudden parameter changes, readings that went silent, wells missing from the export.

## Decided by the user
- Runs in the cloud (GitHub Actions), controlled from phone or desktop.
- Login code (Okta): reuse the saved login; when it expires, the bot asks for the code on Telegram.
- Report: Telegram summary + email to amgad.saeed@tamoilfield.com from a separate sender
  address (e.g. a Gmail account made for this), with the Excel attached.

## Approach (chosen)
Build it into the existing Telegram bot, which already runs all day on GitHub Actions and already
has the Okta login, export and download code.
- Rejected: a separate GitHub workflow (would fight the bot for the same login and runner, and has
  no easy pause/settings from the phone); a Claude cloud scheduled task (12 AI runs a day cost money
  and results would not be repeatable).

## Flow (each run)
1. Open ProductionLink, log in if needed (Telegram code prompt only if the session expired).
2. KHALDA PETROLEUM COMPANY → Grid View → Facility Parameters → Export (4 s wait after each click).
3. History Data, start = now − window (default 24 h, Cairo time), end = now, Raw.
4. Tick all wells; confirm the count reads N/N. Check the tag count (expect 19); warn if different.
5. Excel → Export. Then poll Export Status (from 60 s, every 15 s, up to 10 min) until the first row
   is a KHALDA_PETROLEUM_COMPANY_ file created after the click with status Success. Download it.
6. Analyse, send Telegram summary + email.

## Report (most important first)
1. Wells missing from the export (compared with the well list in the export dialog).
2. Shutdowns / new shutdown reasons (existing shift-sds Last SD + downtime rules), and wells whose
   motor is stopped now (Status-Motor / Hz 0 / amps 0).
3. Lost readings: a live tag (amps, Hz, intake/discharge pressure, motor/intake temp, vibration X/Y)
   that had values earlier in the window but nothing in the last 45 min; whole-well comms loss
   when every live tag is silent (e.g. MENES-05 in the sample).
4. Sudden changes: median of the last 30 min vs the 2 h before, flagged past these limits
   (adjustable): amps 15 %, Hz 2 Hz, PIP 100 psi, Pd 150 psi, motor temp 10 °F, vibration 0.3 G.
   Plus the existing shift-sds sensor-event and PIP/vibration tables.
5. One-line status for every well.
"NEW" marks items not in the previous run's report (state saved between runs).

## Controls (Telegram /monitor)
Buttons: Pause, Resume, Run now, Settings (interval, time window, alert limits), Last report.
Settings survive the bot's 5-hour restarts (saved and restored by the workflow).

## Left to the builder
Exact selectors and frame handling, report formatting, state file format.
