"""Runs the Khalda export + report on a timer inside the Telegram bot, and the /monitor control panel.

Wiring (bot.py):  monitor.scheduler.setup(<bot module>)  then add  monitor_handlers()  to the app and
start  loop(app)  from post_init.
"""
import asyncio
import html
import os
import shutil
import time
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from . import analyze as A
from . import links, mailer, others, report, sheetpic, state
from .export_flow import export_company_zip
from .screenshots import capture_charts, sizes

TZ = ZoneInfo(os.environ.get("MONITOR_TZ", "Africa/Cairo"))
CHAT_ID = int(os.environ["MONITOR_CHAT_ID"]) if os.environ.get("MONITOR_CHAT_ID", "").strip() else None
RETRY_AFTER_ERROR_MIN = 20
INTERVALS = [60, 120, 180, 240, 360]
WINDOWS = [12, 24, 48]
CHANGE_KEYS = ("amps_pct", "hz", "pip", "pd", "temp", "vib")
CHANGE_NAMES = {"amps_pct": ("Amps", "%"), "hz": ("Hz", " Hz"), "pip": ("PIP", " psi"), "pd": ("Pd", " psi"),
                "temp": ("Temperature", " °F"), "vib": ("Vibration", " G")}
CHANGE_CHOICES = {"amps_pct": (5, 10, 15, 20, 30, 50), "hz": (1, 2, 3, 5, 10), "pip": (25, 50, 75, 100, 150, 200, 300),
                  "pd": (50, 75, 100, 150, 200, 300, 500), "temp": (5, 10, 15, 20, 30),
                  "vib": (0.1, 0.15, 0.2, 0.3, 0.5, 1)}
PRESETS = {"sensitive": 0.5, "normal": 1.0, "relaxed": 2.0}

B = None          # the running bot module (bot.py)
_running = False
_run_now = None   # asyncio.Event set by the "Run now" button


def setup(bot_module):
    global B, _run_now
    B = bot_module
    _run_now = asyncio.Event()


def now():
    return datetime.now(TZ).replace(tzinfo=None)


def _due(st):
    if st["paused"]:
        return False
    if not st.get("last_run"):
        return True
    return now() - datetime.fromisoformat(st["last_run"]) >= timedelta(minutes=st["interval_min"])


def next_run_text(st):
    if st["paused"]:
        return "paused"
    if not st.get("last_run"):
        return "within a minute"
    t = datetime.fromisoformat(st["last_run"]) + timedelta(minutes=st["interval_min"])
    return "within a minute" if t <= now() else t.strftime("%d %b %H:%M")


# ----------------------------------------------------------------------------------- one run
PASSWORD_ERRORS = ("login failed", "password step came back", "verification code was rejected")
WAITING_ERRORS = ("timed out waiting for your", "cancelled by you", "login did not complete", "session ended")


def _kind(err):
    """'password' (stop: could lock the account), 'waiting' (nobody answered the login code), or 'other'."""
    msg = str(err).lower()
    if any(k in msg for k in PASSWORD_ERRORS):
        return "password"
    if (B is not None and isinstance(err, getattr(B, "SessionEndedException", ()))) or \
            any(k in msg for k in WAITING_ERRORS):
        return "waiting"
    return "other"


def _where(err):
    """'📍 shutdowns.py line 557 (trend_alerts)': the innermost line of our own code, so an error can be fixed from
    the Telegram message alone."""
    frames = [f for f in traceback.extract_tb(err.__traceback__)
              if "site-packages" not in f.filename and "dist-packages" not in f.filename]
    if not frames:
        return ""
    f = frames[-1]
    return f"\n📍 {os.path.basename(f.filename)} line {f.lineno} ({f.name})"


async def _send_telegram(bot, notify, text, xlsx, charts, shot=None):
    for part in report.split_message(text):
        await bot.send_message(CHAT_ID, part, parse_mode="HTML")
    with open(xlsx, "rb") as f:
        await bot.send_document(CHAT_ID, f, filename=os.path.basename(xlsx))
    items = list(charts.items())
    for i in range(0, len(items), 10):               # Telegram albums hold 2 to 10 pictures
        try:                                         # the report itself is out: a picture problem must not repeat it
            media = []
            for well, path in items[i:i + 10]:
                with open(path, "rb") as f:
                    media.append((f.read(), f"{well} — 1 D view"))
            if len(media) == 1:
                await bot.send_photo(CHAT_ID, media[0][0], caption=media[0][1])
            else:
                await bot.send_media_group(CHAT_ID, [InputMediaPhoto(d, caption=c) for d, c in media])
        except Exception as e:
            await notify(f"⚠️ Some charts could not be sent: {str(e)[:200]}")
    if shot:
        try:
            with open(shot, "rb") as ph:
                await bot.send_photo(CHAT_ID, ph, caption="📷 Several charts could not be taken. This is the "
                                                          "ProductionLink page at the last failure.")
        except Exception:
            pass


async def _deliver(bot, notify, r, text, xlsx, charts, subject, shot=None):
    """Send the report where the switches say. If the email cannot go out, Telegram gets it, so it is never lost."""
    st = state.load()                                # the switches may have been pressed during the run
    problem = ""
    sent = False
    if st["email_on"]:
        if mailer.configured():
            try:
                await asyncio.to_thread(mailer.send_email, subject, report.to_html(r), [xlsx, *([shot] if shot else [])],
                                        {**{report.chart_id(w): p for w, p in charts.items()},
                                         **({report.SHEET_PIC: r["sheet_pic"]} if r.get("sheet_pic") else {})})
                sent = True
                await notify("📧 Email sent")
            except Exception as e:
                problem = f"⚠️ Email failed: {str(e)[:300]}"
        else:
            problem = "ℹ️ Email is not set up yet (SMTP secrets missing)."
    if problem:
        await notify(problem)
        if not st["telegram_on"]:
            await bot.send_message(CHAT_ID, problem + "\nSending this report here instead.")
    if st["telegram_on"] or not sent:
        try:
            await _send_telegram(bot, notify, text, xlsx, charts, shot)
        except Exception as e:
            if not sent:
                raise
            await notify(f"⚠️ Telegram report failed: {str(e)[:300]}")


async def _other_companies(bot, notify, work, started, khalda_wells):
    """The second email. The Khalda report is already out and saved: nothing here may fail the run."""
    login, sent = None, False
    before = state.load()["others_result"]
    try:
        result, login = await others.run(B, notify, B.LoginUI(bot, CHAT_ID), _kind, work, now, started, khalda_wells)
    except Exception as e:
        print(traceback.format_exc())
        result = f"Failed — {str(e)[:300] or e.__class__.__name__}" + _where(e)
    if not result:                                   # switched off
        return
    sent = "companies, " in result                   # an email that went out names its own failures
    with state.change() as st:
        st["others_result"] = f"{started:%d %b %H:%M}: {result}"
        if login and login.args[0] == "password":
            st.update(paused=True, last_result="Paused — login rejected while exporting the other companies")
    await notify(f"🏢 Other companies: {result}")
    tell = ""
    if login and login.args[0] == "password":
        tell = ("🔒 ProductionLink rejected the login while exporting the other companies, so I paused the monitor to avoid "
                "locking your account. Check the password, then press ▶️ Resume in /monitor.")
    elif not sent and before.partition(": ")[2] != result:       # told once, not every 2 hours
        tell = f"🏢 The other companies email: {result}"
    if tell:
        await bot.send_message(CHAT_ID, tell)


async def run_once(bot, reason="scheduled"):
    """Export → analyse → charts → email and/or Telegram. Never raises. A scheduled run is silent on Telegram when
    Telegram reports are off; errors and login questions always show there."""
    global _running
    if _running:
        return
    _running = True
    work = None
    status = None
    steps = []
    finished = False

    async def notify(text):
        if text.startswith("⏳") and steps and steps[-1].startswith("⏳"):
            steps[-1] = text                      # one waiting line that updates, not one line per check
        else:
            steps.append(text)
        if status is None:
            return
        try:
            await status.edit_text("\n".join(steps)[-3500:])
        except Exception:
            pass

    try:
        st = state.load()
        started = now()
        work = os.path.abspath(f"monitor_runs/{started:%Y%m%d_%H%M%S}")
        os.makedirs(work, exist_ok=True)
        debug_path = os.path.join(work, "error.png")
        try:
            steps.append(f"🛢 Khalda monitor run ({reason}) — {started:%d %b %H:%M}")
            if st["telegram_on"] or reason != "scheduled":
                status = await bot.send_message(CHAT_ID, steps[0])

            login_ui = B.LoginUI(bot, CHAT_ID)
            zip_path = None
            clock = [time.monotonic()]                   # start, then the end of each step
            for attempt in (1, 2):
                try:
                    if B.BROWSER_LOCK.locked():
                        await notify("⏳ Waiting for a well request in progress to finish...")
                    async with B.browser_page(debug_path) as page:   # takes BROWSER_LOCK
                        zip_path, wells, tags, warns = await export_company_zip(
                            B, page, notify, login_ui, st["window_h"], work, now)
                    break
                except Exception as e:
                    if attempt == 2 or _kind(e) != "other":
                        raise          # never repeat a login problem: it could lock the account
                    await notify(f"⚠️ Attempt 1 failed ({str(e)[:200]}); trying once more...")
                    await asyncio.sleep(30)

            clock.append(time.monotonic())
            await notify("🔎 Analysing the export...")
            r = await asyncio.to_thread(A.analyze, zip_path, wells, {"keys": st["keys"]}, st["limits"], now())
            r["warnings"] = warns
            clock.append(time.monotonic())
            charts, shot = {}, None
            want = report.chart_wells(r) if st["charts_on"] else []
            if want:
                await notify(f"📷 Taking 1-day charts of {len(want)} well(s)...")
                try:
                    charts, r["charts_failed"] = await capture_charts(
                        B, want, work, notify, values={w["well"]: w.get("values", "") for w in r["wells"]})
                except Exception as e:               # the report matters more than its pictures
                    r["charts_failed"] = {w: str(e)[:120] for w in want}
                r["charts"], r["chart_px"] = {w: os.path.basename(p) for w, p in charts.items()}, sizes(charts)
                await notify(f"📷 {len(charts)} of {len(want)} charts ready")
                page_pic = os.path.join(work, "charts_error.png")
                tried = [w for w in want if w not in r["missing_wells"]]       # a missing well may simply have no chart
                if sum(w not in charts for w in tried) >= 3 and os.path.exists(page_pic):    # most likely the page changed: show it
                    shot = page_pic
            clock.append(time.monotonic())
            try:
                fresh = await asyncio.wait_for(links.check_for_report(r, wells, notify), 240)
            except Exception as e:                       # the report never waits for, or fails on, the sheet
                fresh, r["sheet_notes"] = [], [f"The SCADA sheet was not checked: {str(e)[:200] or 'it took too long'}"]
            if r.get("sheet"):
                pic = os.path.join(work, "sheet_rows.jpg")
                r["sheet_pic_px"] = await asyncio.to_thread(sheetpic.try_draw, r["sheet"], pic)
                r["sheet_pic"] = pic if r["sheet_pic_px"] else ""
            text = report.to_telegram(r)
            if warns:
                text = "⚠️ " + html.escape(" ".join(warns)) + "\n\n" + text
            xlsx = await asyncio.to_thread(
                report.to_xlsx, r, os.path.join(work, f"Khalda_ESP_report_{started:%Y%m%d_%H%M}.xlsx"))
            n_new = report.new_count(r)
            subject = (f"Khalda ESP monitor {started:%d %b %H:%M} — "
                       + (f"{len(r['stopped'])} stopped, " if r["stopped"] else "")
                       + (f"{n_new} with something new" if n_new else "nothing new"))
            await _deliver(bot, notify, r, text, xlsx, charts, subject, shot)
            await links.announce(bot, CHAT_ID, fresh)

            mins = [(b - a) / 60 for a, b in zip(clock, clock[1:])]
            took = (f"{(time.monotonic() - clock[0]) / 60:.1f} min: export {mins[0]:.1f}, analysis {mins[1]:.1f}, "
                    f"charts {mins[2]:.1f}")
            st = state.load()       # settings may have changed while we ran
            st.update(last_run=started.isoformat(timespec="minutes"), keys=r["keys"],
                      last_report_text=text, last_result=f"OK — {n_new} well(s) with something new ({took})")
            state.save(st)
            await notify(f"✅ Done in {took}")
            finished = True
        except Exception as e:
            kind = _kind(e)
            msg = str(e) or e.__class__.__name__
            fail = f"❌ Run failed: {msg[:1500]}" + _where(e)
            await notify(fail)
            if status is None:                       # silent run: the error must still be seen
                try:
                    await bot.send_message(CHAT_ID, f"{steps[0]}\n{fail}")
                except Exception:
                    pass
            print(traceback.format_exc())
            if os.path.exists(debug_path):
                try:
                    with open(debug_path, "rb") as ph:
                        await bot.send_photo(CHAT_ID, ph, caption="📸 Screen at the moment of the error")
                except Exception:
                    pass
            st = state.load()
            if kind == "password":
                st.update(paused=True, last_result=f"Paused — login rejected: {msg[:150]}")
                tell = ("🔒 ProductionLink rejected the login, so I paused the monitor to avoid locking your "
                        "account. Update the password in the CREDENTIALS_JSON secret, restart the bot, then press "
                        "▶️ Resume in /monitor.")
            elif kind == "waiting":
                st.update(last_run=started.isoformat(timespec="minutes"),
                          last_result="Skipped — no login code received")
                tell = (f"⏭ No login code received, so this run was skipped. Next try {next_run_text(st)} "
                        "— or press 🔄 Run now in /monitor when you are ready.")
            else:
                retry_at = now() - timedelta(minutes=st["interval_min"]) + timedelta(minutes=RETRY_AFTER_ERROR_MIN)
                st.update(last_run=retry_at.isoformat(timespec="minutes"), last_result=f"Failed — {msg[:200]}")
                tell = f"🔁 I'll try again in {RETRY_AFTER_ERROR_MIN} minutes. Use /monitor to pause or run now."
            state.save(st)
            try:
                await bot.send_message(CHAT_ID, tell)
            except Exception:
                pass
        if finished:                                 # the Khalda report is sent and saved before this starts
            try:
                await _other_companies(bot, notify, work, started, wells)
            except Exception:
                print(traceback.format_exc())
    except BaseException:
        print(traceback.format_exc())
        raise
    finally:
        _running = False
        if work:
            shutil.rmtree(work, ignore_errors=True)


async def loop(app):
    if CHAT_ID is None:
        print("ℹ️ MONITOR_CHAT_ID not set: the Khalda monitor is off. Send /monitor to the bot to get your chat id.")
        return
    await asyncio.sleep(20)
    while True:
        try:
            st = state.load()
            if _run_now.is_set() or _due(st):
                reason = "requested" if _run_now.is_set() else "scheduled"
                _run_now.clear()
                await run_once(app.bot, reason)
        except Exception:
            print(traceback.format_exc())
        try:
            await asyncio.wait_for(_run_now.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


# ----------------------------------------------------------------------------------- /monitor panel
def _where_to(st):
    out = []
    if st["email_on"]:
        out.append("email" if mailer.configured() else "email (not set up yet, so Telegram)")
    if st["telegram_on"]:
        out.append("Telegram")
    return " + ".join(out) or "Telegram"


def _val(key, v):
    return f"{v:g}{CHANGE_NAMES[key][1]}"


def _limits(st):
    """How big a change must be to be reported: one button per reading, then ready-made sets."""
    lim = st["limits"]
    b = [InlineKeyboardButton(f"{CHANGE_NAMES[k][0]}: {_val(k, lim[k])}", callback_data=f"m|lim|{k}") for k in CHANGE_KEYS]
    kb = [b[i:i + 2] for i in range(0, len(b), 2)]
    kb.append([InlineKeyboardButton(("✅ " if _is_preset(lim, f) else "") + name.title(), callback_data=f"m|pre|{name}")
               for name, f in PRESETS.items()])
    kb.append([InlineKeyboardButton("⬅️ Back", callback_data="m|back")])
    return ("<b>⚡ Sudden-change limits</b>\nA change is reported when a reading moves by at least this much "
            "within about 30 minutes, compared with the 2 hours before.\n\nPress a reading to change its limit, or pick a "
            "ready-made set: Sensitive = half of Normal, Relaxed = double.\n"
            "Smaller number = more alerts."), InlineKeyboardMarkup(kb)


def _limit_choice(st, key):
    cur = st["limits"][key]
    b = [InlineKeyboardButton(("✅ " if abs(cur - v) < 1e-9 else "") + _val(key, v), callback_data=f"m|setl|{key}|{v:g}")
         for v in CHANGE_CHOICES[key]]
    kb = [b[i:i + 3] for i in range(0, len(b), 3)] + [[InlineKeyboardButton("⬅️ Back", callback_data="m|limits")]]
    return (f"<b>⚡ {CHANGE_NAMES[key][0]}</b>\nNow: {_val(key, cur)}. Report a change of at least:\n\n"
            f"For another number send e.g. <code>/monitor_set {key} {CHANGE_CHOICES[key][1]:g}</code>"), InlineKeyboardMarkup(kb)


def _is_preset(lim, f):
    return all(abs(lim[c] - A.DEFAULT_LIMITS[c] * f) < 1e-9 for c in CHANGE_KEYS)


def _panel(st):
    lim = st["limits"]
    preset = next((k for k, f in PRESETS.items() if _is_preset(lim, f)), "custom")
    text = (
        "<b>🛢 Khalda ESP monitor</b>\n"
        f"State: {'⏸ Paused' if st['paused'] else '▶️ Running'}{' (a run is in progress)' if _running else ''}\n"
        f"Every {st['interval_min'] // 60 if st['interval_min'] % 60 == 0 else st['interval_min']}"
        f"{' h' if st['interval_min'] % 60 == 0 else ' min'} · data window {st['window_h']} h · alert limits: {preset}\n"
        f"Last run: {st.get('last_run') or '—'} — {html.escape(st.get('last_result') or '—')}\n"
        f"Next run: {next_run_text(st)}\n"
        f"Reports go to: {_where_to(st)}\n"
        f"1-day charts: {'on' if st['charts_on'] else 'off'}\n"
        f"Other companies email: {'on' if st['others_on'] else 'off'}"
        f"{' — last ' + html.escape(st['others_result']) if st['others_on'] and st['others_result'] else ''}\n"
        "<i>Login codes and errors always come here.</i>\n"
        "/account default user · /email mailbox link · /sheet SCADA sheet"
    )
    sw = lambda on, name: f"{'✅' if on else '⬜'} {name}"  # noqa: E731
    kb = [
        [InlineKeyboardButton("▶️ Resume" if st["paused"] else "⏸ Pause", callback_data="m|toggle"),
         InlineKeyboardButton("🔄 Run now", callback_data="m|run")],
        [InlineKeyboardButton(sw(st["email_on"], "Email"), callback_data="m|mail"),
         InlineKeyboardButton(sw(st["telegram_on"], "Telegram"), callback_data="m|tg"),
         InlineKeyboardButton(sw(st["charts_on"], "Charts"), callback_data="m|charts")],
        [InlineKeyboardButton(sw(st["others_on"], "Other companies"), callback_data="m|others")],
        [InlineKeyboardButton("⚡ Sudden-change limits", callback_data="m|limits")],
        [InlineKeyboardButton("⚙️ Settings", callback_data="m|settings"),
         InlineKeyboardButton("📄 Last report", callback_data="m|last")],
    ]
    return text, InlineKeyboardMarkup(kb)


def _settings(st):
    def mark(ok, label):
        return ("✅ " if ok else "") + label
    kb = [[InlineKeyboardButton(mark(st["interval_min"] == m, f"{m // 60}h" if m % 60 == 0 else f"{m}m"),
                                callback_data=f"m|int|{m}") for m in INTERVALS],
          [InlineKeyboardButton(mark(st["window_h"] == h, f"{h}h data"), callback_data=f"m|win|{h}") for h in WINDOWS],
          [InlineKeyboardButton("⚡ Sudden-change limits", callback_data="m|limits")],
          [InlineKeyboardButton("⬅️ Back", callback_data="m|back")]]
    lim = st["limits"]
    text = ("<b>⚙️ Monitor settings</b>\nRow 1: how often · Row 2: how many hours each export covers\n\n"
            f"Current limits: amps {lim['amps_pct']:g}% · Hz {lim['hz']:g} · PIP {lim['pip']:g} psi · "
            f"Pd {lim['pd']:g} psi · temp {lim['temp']:g} °F · vib {lim['vib']:g} G · "
            f"reading lost after {lim['silent_min']:g} min\n\n"
            "Fine-tune one limit by sending e.g. <code>/monitor_set pip 80</code> "
            f"(names: {', '.join(A.DEFAULT_LIMITS)}).")
    return text, InlineKeyboardMarkup(kb)


def _allowed(update):
    return CHAT_ID is not None and update.effective_chat and update.effective_chat.id == CHAT_ID


async def cmd_monitor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if CHAT_ID is None:
        await update.message.reply_text(
            f"The monitor is not switched on yet. Your chat id is {update.effective_chat.id}.\n"
            "Add it as the MONITOR_CHAT_ID secret in GitHub, then restart the bot.")
        return
    if not _allowed(update):
        return
    text, kb = _panel(state.load())
    await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


async def cmd_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _allowed(update):
        return
    args = context.args or []
    st = state.load()
    if len(args) != 2 or args[0] not in st["limits"]:
        await update.message.reply_text("Use: /monitor_set <name> <number>\nNames: " + ", ".join(st["limits"]))
        return
    try:
        val = float(args[1])
        if val <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("The value must be a positive number.")
        return
    st["limits"][args[0]] = val
    state.save(st)
    await update.message.reply_text(f"✅ {args[0]} set to {val:g}. It applies from the next run.")


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _allowed(update):
        await q.answer()
        return
    parts = q.data.split("|")
    st = state.load()
    note = None
    view = "panel"
    if parts[1] == "toggle":
        st["paused"] = not st["paused"]
        note = "Paused" if st["paused"] else "Resumed"
    elif parts[1] == "run":
        if _running:
            note = "A run is already in progress"
        else:
            _run_now.set()
            note = "Starting a run now"
    elif parts[1] == "settings":
        view = "settings"
    elif parts[1] == "int":
        st["interval_min"] = int(parts[2]); view = "settings"; note = "Interval saved"
    elif parts[1] == "win":
        st["window_h"] = int(parts[2]); view = "settings"; note = "Data window saved"
    elif parts[1] in ("mail", "tg"):
        key, other, name = (("email_on", "telegram_on", "Email") if parts[1] == "mail"
                            else ("telegram_on", "email_on", "Telegram"))
        if st[key] and not st[other]:
            note = "One of the two must stay on. To stop all reports use ⏸ Pause."
        else:
            st[key] = not st[key]
            note = f"{name} reports {'on' if st[key] else 'off'}"
    elif parts[1] == "charts":
        st["charts_on"] = not st["charts_on"]
        note = f"Charts {'on' if st['charts_on'] else 'off'}"
    elif parts[1] == "others":
        st["others_on"] = not st["others_on"]
        note = f"Other companies email {'on' if st['others_on'] else 'off'}"
    elif parts[1] == "limits":
        view = "limits"
    elif parts[1] == "lim" and parts[2] in CHANGE_KEYS:
        view = parts[2]
    elif parts[1] == "setl":
        view = "limits"
        if parts[2] in CHANGE_KEYS and float(parts[3]) in CHANGE_CHOICES[parts[2]]:
            st["limits"][parts[2]] = float(parts[3])
            note = f"{CHANGE_NAMES[parts[2]][0]} limit: {_val(parts[2], float(parts[3]))}, from the next run"
    elif parts[1] == "pre":
        f = PRESETS[parts[2]]
        for c in CHANGE_KEYS:
            st["limits"][c] = A.DEFAULT_LIMITS[c] * f
        view = "limits"; note = f"{parts[2].title()} limits saved"
    elif parts[1] == "last":
        await q.answer()
        for part in report.split_message(st.get("last_report_text") or "No report yet."):
            await q.message.reply_text(part, parse_mode="HTML")
        return
    state.save(st)
    try:
        await q.answer(note or "")
    except Exception:
        pass
    text, kb = (_settings(st) if view == "settings" else _limits(st) if view == "limits"
                else _limit_choice(st, view) if view in CHANGE_KEYS else _panel(st))
    try:
        await q.edit_message_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass


def monitor_handlers():
    return [CommandHandler("monitor", cmd_monitor), CommandHandler("monitor_set", cmd_set),
            CallbackQueryHandler(on_button, pattern=r"^m\|"), *links.handlers()]
