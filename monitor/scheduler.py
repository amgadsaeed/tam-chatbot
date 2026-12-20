"""Runs the Khalda export + report on a timer inside the Telegram bot, and the /monitor control panel.

Wiring (bot.py):  monitor.scheduler.setup(<bot module>)  then add  monitor_handlers()  to the app and
start  loop(app)  from post_init.
"""
import asyncio
import html
import os
import shutil
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from . import analyze as A
from . import mailer, report, state
from .export_flow import export_company_zip

TZ = ZoneInfo(os.environ.get("MONITOR_TZ", "Africa/Cairo"))
CHAT_ID = int(os.environ["MONITOR_CHAT_ID"]) if os.environ.get("MONITOR_CHAT_ID", "").strip() else None
RETRY_AFTER_ERROR_MIN = 20
INTERVALS = [60, 120, 180, 240, 360]
WINDOWS = [12, 24, 48]
CHANGE_KEYS = ("amps_pct", "hz", "pip", "pd", "temp", "vib")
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


async def run_once(bot, reason="scheduled"):
    """Export → analyse → Telegram + email. Never raises."""
    global _running
    if _running:
        return
    _running = True
    work = None
    status = None
    steps = []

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
            status = await bot.send_message(CHAT_ID, steps[0])

            login_ui = B.LoginUI(bot, CHAT_ID)
            zip_path = None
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

            await notify("🔎 Analysing the export...")
            r = await asyncio.to_thread(A.analyze, zip_path, wells, {"keys": st["keys"]}, st["limits"], now())
            r["warnings"] = warns
            text = report.to_telegram(r)
            if warns:
                text = "⚠️ " + html.escape(" ".join(warns)) + "\n\n" + text
            xlsx = await asyncio.to_thread(
                report.to_xlsx, r, os.path.join(work, f"Khalda_ESP_report_{started:%Y%m%d_%H%M}.xlsx"))
            for part in report.split_message(text):
                await bot.send_message(CHAT_ID, part, parse_mode="HTML")
            with open(xlsx, "rb") as f:
                await bot.send_document(CHAT_ID, f, filename=os.path.basename(xlsx))

            n_new = len(r["new_keys"])
            subject = (f"Khalda ESP monitor {started:%d %b %H:%M} — "
                       + (f"{n_new} new item(s)" if n_new else "no new items"))
            if mailer.configured():
                try:
                    await asyncio.to_thread(mailer.send_email, subject, report.to_html(r), [xlsx])
                    await notify("📧 Email sent")
                except Exception as e:
                    await notify(f"⚠️ Email failed: {str(e)[:300]}")
            else:
                await notify("ℹ️ Email not set up yet (SMTP secrets missing); Telegram only.")

            st = state.load()       # settings may have changed while we ran
            st.update(last_run=started.isoformat(timespec="minutes"), keys=r["keys"],
                      last_report_text=text, last_result=f"OK — {n_new} new item(s)")
            state.save(st)
            await notify("✅ Done")
        except Exception as e:
            kind = _kind(e)
            msg = str(e) or e.__class__.__name__
            await notify(f"❌ Run failed: {msg[:1500]}" + _where(e))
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
def _panel(st):
    lim = st["limits"]
    preset = next((k for k, f in PRESETS.items()
                   if all(abs(lim[c] - A.DEFAULT_LIMITS[c] * f) < 1e-9 for c in CHANGE_KEYS)), "custom")
    text = (
        "<b>🛢 Khalda ESP monitor</b>\n"
        f"State: {'⏸ Paused' if st['paused'] else '▶️ Running'}{' (a run is in progress)' if _running else ''}\n"
        f"Every {st['interval_min'] // 60 if st['interval_min'] % 60 == 0 else st['interval_min']}"
        f"{' h' if st['interval_min'] % 60 == 0 else ' min'} · data window {st['window_h']} h · alert limits: {preset}\n"
        f"Last run: {st.get('last_run') or '—'} — {html.escape(st.get('last_result') or '—')}\n"
        f"Next run: {next_run_text(st)}\n"
        f"Email: {'on' if mailer.configured() else 'not set up'}"
    )
    kb = [
        [InlineKeyboardButton("▶️ Resume" if st["paused"] else "⏸ Pause", callback_data="m|toggle"),
         InlineKeyboardButton("🔄 Run now", callback_data="m|run")],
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
          [InlineKeyboardButton(mark(all(abs(st["limits"][c] - A.DEFAULT_LIMITS[c] * f) < 1e-9 for c in CHANGE_KEYS),
                                     name.title()), callback_data=f"m|pre|{name}") for name, f in PRESETS.items()],
          [InlineKeyboardButton("⬅️ Back", callback_data="m|back")]]
    lim = st["limits"]
    text = ("<b>⚙️ Monitor settings</b>\nRow 1: how often · Row 2: how many hours each export covers · "
            "Row 3: how big a change must be to be flagged\n\n"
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
    elif parts[1] == "pre":
        f = PRESETS[parts[2]]
        for c in CHANGE_KEYS:
            st["limits"][c] = A.DEFAULT_LIMITS[c] * f
        view = "settings"; note = f"{parts[2].title()} limits saved"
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
    text, kb = _settings(st) if view == "settings" else _panel(st)
    try:
        await q.edit_message_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass


def monitor_handlers():
    return [CommandHandler("monitor", cmd_monitor), CommandHandler("monitor_set", cmd_set),
            CallbackQueryHandler(on_button, pattern=r"^m\|")]
