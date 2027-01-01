import os
import re
import csv
import json
import shutil
import zipfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import html as html_lib
import asyncio
import calendar
import itertools
import nest_asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, date, timezone
from zoneinfo import ZoneInfo
from PIL import Image
import openpyxl
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)
from playwright.async_api import async_playwright
from google import genai
from google.genai import types
from monitor import state as monitor_state

nest_asyncio.apply()

# =====================================================================================
# Settings
# =====================================================================================
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GEMINI_KEY = os.environ["GEMINI_KEY"]

# Primary model + active multimodal fallbacks (all support Image + Text -> JSON)
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

DEFAULT_FALLBACK_MODELS = ",".join([
    # Gemini 3 & 4 Series (Active Stable & Preview Multimodal Models)
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-4-argon",
    "gemini-3.1-pro-preview",
    "gemini-3-flash-preview",

    # Gemini 2.5 Series (Legacy Active Fallbacks)
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
])

GEMINI_FALLBACKS = [
    m.strip()
    for m in os.environ.get("GEMINI_FALLBACKS", DEFAULT_FALLBACK_MODELS).split(",")
    if m.strip()
]

GEMINI_FALLBACKS = [
    m.strip()
    for m in os.environ.get("GEMINI_FALLBACKS", DEFAULT_FALLBACK_MODELS).split(",")
    if m.strip()
]
GEMINI_FULL_RETRY_ROUNDS = 2       # retries the entire list again if all models fail
GEMINI_MODEL_TIMEOUT_SEC = 60      # max seconds per single model attempt

# Login (Okta): accounts live in credentials.json (or CREDENTIALS_JSON env var)
CREDENTIALS_FILE = os.environ.get("CREDENTIALS_FILE", "credentials.json")
if os.environ.get("CREDENTIALS_JSON") and not os.path.exists(CREDENTIALS_FILE):
    with open(CREDENTIALS_FILE, "w", encoding="utf-8") as _f:
        _f.write(os.environ["CREDENTIALS_JSON"])

STATE_FILE = "session_state.json"      # browser session saved after each successful run
USER_REPLY_TIMEOUT_SEC = 300           # how long to wait for a button press / reply

# Time zone used by the date picker in Telegram ("Today", "Now", the calendar).
CHART_TZ = os.environ.get("CHART_TZ", "Africa/Cairo")

# Report parameters: exact order and names used in the WhatsApp report
PARAM_ORDER = ["PIP", "PD", "Motor Amp", "Tm"]
PARAM_FULL = {
    "PIP": "Pump Intake Pressure / Press-Pump Intake (or Press-Suction)",
    "PD": "Press-Pump Discharge",
    "Motor Amp": "Pwr-Motor Amps Ph B (or Pwr-Output Amps Ph B)",
    "Tm": "Temp-Motor",
}

# Grid View > Facility Parameters for standard ESP wells
ESP_GRID_PARAMS = [
    "Status-Motor",
    "Status-Hz",
    "Shutdown-Current SD Reason",
    "Shutdown-Last Shutdown Reason",
    "Press-Pump Intake (Pi)",
    "Press-Pump Discharge",
    "Status-Pump Delta Pressure",
    "Temp-Motor",
    "Temp-Pump Intake",
    "Vib-Pump X axis",
    "Vib-Pump Y axis",
    "Pwr-Motor Amps Ph B",
    "Power DHG - System Volts",
    "Pwr DHG-System Current",
]

# Grid View > Facility Parameters for HPUMP wells (HPS / SHAHD / ZAHRAA)
HPUMP_GRID_PARAMS = [
    "Status-Motor",
    "Status-Hz",
    "Shutdown-Current SD Reason",
    "Shutdown-Last Shutdown Reason",
    "Press-Suction",
    "Press-Pump Discharge",
    "Temp-Motor Fwd Bearing Hpump",
    "Temp-Motor Rear Bearing Hpump",
    "Vib-HPump",
    "Temp-Motor PH A Hpump",
    "Temp-HTC",
    "Pwr-Output Amps Ph B",
    "Pwr-Motor Amps Ph B",
    "Pwr-Output Volts AB",
]

# Well search retries (verifies via breadcrumb li.current a)
MAX_SEARCH_ATTEMPTS = 3

# Browser size
VIEWPORT_W = 1500
VIEWPORT_H = 732

# Chart points: two clicks on the Highcharts plot area (start and end of the lines)
PLACE_POINTS = True
POINT_WAIT_SEC = 3                 # wait after each click
POINT_Y_FRAC = 0.70                # fallback vertical position (0 = top, 1 = bottom)
START_CLICK_FROM_LEFT_PX = 10      # first click: 10 px inside the plot's left edge
END_CLICK_FROM_RIGHT_PX = 4        # second click: 4 px inside the plot's right edge
CROP_RIGHT_PX = 35

# Export data wait time (seconds) before checking Export Status
EXPORT_BG_WAIT_SEC = 50

# Custom date range: waits (seconds) so the page can keep up
CUSTOM_OPEN_ATTEMPTS = 5           # tries to open the date picker
CUSTOM_AFTER_OPEN_SEC = 5          # after clicking the date picker icon
CUSTOM_BEFORE_START_SEC = 3        # before entering the start date and time
CUSTOM_BEFORE_END_SEC = 3          # before entering the end date and time
CUSTOM_CHAR_DELAY_SEC = 0.2        # pause between typed characters
CUSTOM_AFTER_TYPE_SEC = 1.5        # after typing a value, before checking it
CUSTOM_AFTER_SET_SEC = 12          # after clicking "Set"

# Page selectors (supports both ESP and HPUMP curve tag names)
TRENDS_TAB = "a[onclick*='showTrends']"
GRID_TAB = "a[onclick*='showTabularView']"
FACILITY_TAB = 'a[onclick*="getTableData"][onclick*="Facility Parameter"]'
CHART_SEL = 'div[data-dojo-type="ProductionChart"]'
POINT_TARGET_SELECTOR = 'rect.highcharts-background'
PD_TAG_SEL = (
    'div.tagContainer[name="Press-Pump Discharge"], '
    'div.tagContainer[channeldisplay="Press-Pump Discharge"]'
)
PIP_TAG_SEL = (
    'div.tagContainer[name*="Press-Pump Intake"], '
    'div.tagContainer[channeldisplay*="Press-Pump Intake"], '
    'div.tagContainer[name*="Press-Suction"], '
    'div.tagContainer[channeldisplay*="Press-Suction"]'
)

# Export selectors
EXPORT_ICON_SEL = 'img[id$="dataExport"], div.export-icon-trendchart img[title="Export Chart"], div.export-icon-trendchart'
EXPORT_DATA_LI_SEL = 'li[id$="exportData"], li[title="Export Data"]'
EXPORT_STATUS_LI_SEL = 'li[id$="exportStatus"], li[title="Export Status"]'
EXPORT_OK_BTN_SEL = 'button#exportButtonOk, div[aria-describedby$="exportstartdownloaddiv"] button'
EXPORT_FIRST_ROW_DL_SEL = 'td#downloladStatusTd0 img[onclick*="downloadExportedFile"], td#downloladStatusTd0, tbody[id$="exportDownlaodStatusTbody"] img[onclick*="downloadExportedFile"]'

SITE_URL = "https://productionlink.bakerhughes.com/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

ai_client = genai.Client(api_key=GEMINI_KEY)

BROWSER_LOCK = asyncio.Lock()   # one browser job at a time (well requests and the Khalda monitor)

CHOICES = {}          # button-question id -> Future (resolved by a button press)
TEXT_WAITERS = {}     # chat id -> (Future, compiled regex, delete the reply?)
_req_counter = itertools.count(1)


# =====================================================================================
# Session Control & Asking the user (buttons / text)
# =====================================================================================
NOOP = "__noop__"
END_SESSION = "__end_session__"


class SessionEndedException(Exception):
    """Raised whenever the user chooses to end/stop the current session."""
    pass


async def ask_grid(bot, chat_id, text, rows, msg=None, timeout=USER_REPLY_TIMEOUT_SEC, allow_end=True):
    """Show a keyboard made of `rows` [[(label, value), ...], ...] and wait for a press.
    Always appends a '🛑 End Session' button unless allow_end=False."""
    req = str(next(_req_counter))
    rows_to_render = list(rows)
    if allow_end:
        has_end = any(val == END_SESSION for r in rows_to_render for _, val in r)
        if not has_end:
            rows_to_render.append([("🛑 End Session", END_SESSION)])

    flat, kb_rows = [], []
    for row in rows_to_render:
        kb_row = []
        for label, value in row:
            kb_row.append(InlineKeyboardButton(label, callback_data=f"c|{req}|{len(flat)}"))
            flat.append(value)
        kb_rows.append(kb_row)
    kb = InlineKeyboardMarkup(kb_rows)

    if msg is None:
        msg = await bot.send_message(chat_id, text, reply_markup=kb)
    else:
        try:
            res = await msg.edit_text(text, reply_markup=kb)
            if hasattr(res, "edit_text"):
                msg = res
        except Exception:
            pass

    loop = asyncio.get_running_loop()
    try:
        while True:
            fut = loop.create_future()
            CHOICES[req] = fut
            try:
                idx = await asyncio.wait_for(fut, timeout)
            except asyncio.TimeoutError:
                raise Exception("Timed out waiting for your answer.")
            chosen = flat[idx]
            if chosen == END_SESSION:
                try:
                    await msg.edit_text(f"{text}\n\n🛑 Ending session...")
                except Exception:
                    pass
                raise SessionEndedException("Session ended by user.")
            if chosen != NOOP:
                return chosen, msg
    finally:
        CHOICES.pop(req, None)


async def ask_choice(bot, chat_id, text, options, allow_end=True):
    """One button per option [(label, value), ...]; the message then shows your choice."""
    (label, value), msg = await ask_grid(
        bot, chat_id, text, [[(lab, (lab, val))] for lab, val in options], allow_end=allow_end
    )
    try:
        await msg.edit_text(f"{text}\n\n➡️ {label}")
    except Exception:
        pass
    return value


async def _safe_answer(q, text=None):
    """Answer a callback query safely, ignoring Telegram's 'Query is too old' error."""
    try:
        await q.answer(text)
    except Exception:
        pass


async def on_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        _, req, idx = q.data.split("|")
    except Exception:
        await _safe_answer(q)
        return

    if req.startswith("endtxt_"):
        chat_id = int(req.split("_", 1)[1])
        waiter = TEXT_WAITERS.get(chat_id)
        if waiter:
            fut, _, _ = waiter
            if not fut.done():
                fut.set_exception(SessionEndedException("Session ended by user."))
        await _safe_answer(q, "Ending session...")
        return

    fut = CHOICES.get(req)
    if fut and not fut.done():
        fut.set_result(int(idx))
        await _safe_answer(q)
    else:
        await _safe_answer(q, "This question has expired.")


async def ask_text(bot, chat_id, prompt, pattern, delete=False, timeout=USER_REPLY_TIMEOUT_SEC):
    """Send `prompt` (with an inline '🛑 End Session' button) and wait for the next message matching `pattern`."""
    fut = asyncio.get_running_loop().create_future()
    TEXT_WAITERS[chat_id] = (fut, re.compile(pattern), delete)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🛑 End Session", callback_data=f"c|endtxt_{chat_id}|0")]])
    prompt_msg = await bot.send_message(chat_id, prompt, reply_markup=kb)
    try:
        return await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        raise Exception("Timed out waiting for your reply.")
    finally:
        TEXT_WAITERS.pop(chat_id, None)
        try:
            await prompt_msg.edit_reply_markup(reply_markup=None)
        except Exception:
            pass


# =====================================================================================
# Pickers: view, period (presets / custom range), PD/PIP visibility, parameters to mark
# =====================================================================================
PRESETS = ["1 D", "3 D", "1 W", "2 W", "1 M", "2 M", "1 Y"]


def now_local():
    return datetime.now(ZoneInfo(CHART_TZ)).replace(second=0, microsecond=0, tzinfo=None)


def fmt_dt(dt):
    return dt.strftime("%d %b %Y %H:%M")


async def pick_date(bot, chat_id, title, msg):
    """Inline calendar. Returns (date, msg)."""
    today = now_local().date()
    year, month = today.year, today.month
    while True:
        rows = [
            [("◀", ("nav", -1)), (f"{calendar.month_abbr[month]} {year}", NOOP), ("▶", ("nav", 1))],
            [(d, NOOP) for d in ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")],
        ]
        for week in calendar.monthcalendar(year, month):
            rows.append([(str(d) if d else " ", ("day", d) if d else NOOP) for d in week])
        rows.append([("Today", ("date", today)), ("Yesterday", ("date", today - timedelta(days=1)))])
        rows.append([("❌ Cancel", ("cancel", None))])

        (kind, val), msg = await ask_grid(bot, chat_id, f"📅 {title}\nPick a date:", rows, msg)
        if kind == "nav":
            month += val
            if month == 0:
                month, year = 12, year - 1
            elif month == 13:
                month, year = 1, year + 1
        elif kind == "day":
            return date(year, month, val), msg
        elif kind == "date":
            return val, msg
        else:
            raise Exception("Cancelled by you.")


async def pick_time(bot, chat_id, title, msg, allow_now=False):
    """Quick times, or hour then minute grids. Returns (hour, minute, msg)."""
    quick = [
        [("00:00", (0, 0)), ("06:00", (6, 0)), ("12:00", (12, 0))],
        [("18:00", (18, 0)), ("23:59", (23, 59)), ("🕐 Other time", "other")],
    ]
    if allow_now:
        quick.insert(0, [("⏱ Now", "now")])
    quick.append([("❌ Cancel", "cancel")])

    value, msg = await ask_grid(bot, chat_id, f"🕐 {title}\nPick a time:", quick, msg)
    if value == "cancel":
        raise Exception("Cancelled by you.")
    if value == "now":
        n = now_local()
        return n.hour, n.minute, msg
    if value != "other":
        return value[0], value[1], msg

    hour_rows = [[(f"{h:02d}", ("h", h)) for h in range(r, r + 6)] for r in range(0, 24, 6)]
    (_, hour), msg = await ask_grid(bot, chat_id, f"🕐 {title}\nPick the hour:", hour_rows, msg)

    minute_rows = [[(f"{m:02d}", ("m", m)) for m in range(r, r + 20, 5)] for r in (0, 20, 40)]
    minute_rows.append([("✍️ Exact minute", ("type", None))])
    (kind, minute), msg = await ask_grid(
        bot, chat_id, f"🕐 {title}\nHour {hour:02d}: pick the minute:", minute_rows, msg
    )
    if kind == "type":
        minute = int(await ask_text(bot, chat_id, "✍️ Send the exact minute (0-59):", r"^[0-5]?\d$", delete=True))
    return hour, minute, msg


async def pick_period(bot, chat_id, well):
    """Which period to show on the chart:
    {"type": "default"} | {"type": "preset", "label": "1 W"} | {"type": "custom", "start": dt, "end": dt}"""
    rows = [
        [("⏩ Keep the chart's current view", ("default", None))],
        [(p, ("preset", p)) for p in PRESETS[:4]],
        [(p, ("preset", p)) for p in PRESETS[4:]],
        [("📅 Custom range", ("custom", None))],
    ]
    (kind, val), msg = await ask_grid(bot, chat_id, f"🗓 Which period for {well}?", rows)

    if kind == "default":
        await msg.edit_text("🗓 Period: the chart's current view")
        return {"type": "default"}
    if kind == "preset":
        await msg.edit_text(f"🗓 Period: {val.replace(' ', '')} (preset)")
        return {"type": "preset", "label": val}

    while True:
        d1, msg = await pick_date(bot, chat_id, "START date", msg)
        h, m, msg = await pick_time(bot, chat_id, f"START time ({d1:%d %b %Y})", msg)
        start = datetime(d1.year, d1.month, d1.day, h, m)

        d2, msg = await pick_date(bot, chat_id, "END date", msg)
        h, m, msg = await pick_time(bot, chat_id, f"END time ({d2:%d %b %Y})", msg, allow_now=True)
        end = datetime(d2.year, d2.month, d2.day, h, m)

        if end <= start:
            await bot.send_message(chat_id, "⚠️ The end must be after the start. Let's pick again.")
            continue

        answer, msg = await ask_grid(
            bot,
            chat_id,
            f"🗓 Custom range for {well}:\nStart: {fmt_dt(start)}\nEnd:   {fmt_dt(end)}\n\nUse it?",
            [[("✅ Use this range", "ok")], [("🔁 Pick again", "again"), ("❌ Cancel", "cancel")]],
            msg,
        )
        if answer == "ok":
            break
        if answer == "cancel":
            raise Exception("Cancelled by you.")

    await msg.edit_text(f"🗓 Period: {fmt_dt(start)} → {fmt_dt(end)}")
    return {"type": "custom", "start": start, "end": end}


async def ask_curves_to_remove(bot, chat_id, well):
    """Ask the user whether to remove PD, PIP, or both from the chart.
    Returns (remove_pip: bool, remove_pd: bool)."""
    return await ask_choice(
        bot,
        chat_id,
        f"📉 Which curves should be removed from the chart for {well}?",
        [
            ("✅ Keep all curves (PIP & PD)", (False, False)),
            ("🚫 Remove PD only", (False, True)),
            ("🚫 Remove PIP only", (True, False)),
            ("🚫 Remove BOTH (PIP & PD)", (True, True)),
        ],
    )


async def pick_view(bot, chat_id, well):
    """Ask whether the user wants Chart + Observation, Chart Screenshot Only, or Grid View."""
    value = await ask_choice(
        bot,
        chat_id,
        f"What do you need for {well}?",
        [
            ("📈 Chart + Observation (Excel + AI)", "trends_obs"),
            ("🖼️ Chart screenshot only", "trends_only"),
            ("🧾 Grid View (Facility Parameters)", "grid"),
        ],
    )
    return value


def format_alarm_badge(alarm_str: str) -> str:
    """Format an alarm class like 'LOW-LOW' or 'High' into a clear badge."""
    if not alarm_str:
        return ""
    up = alarm_str.upper()
    icon = "🚨" if ("HIGH-HIGH" in up or "LOW-LOW" in up) else "⚠️"
    return f" [{icon} {alarm_str}]"


async def pick_single_param_to_mark(bot, chat_id, available_items):
    """Single-select of a grid parameter. `available_items` is a list of result dicts.
    Shows any active alarm class (e.g. LOW-LOW, HIGH-HIGH, High, Low) next to the parameter name."""
    rows = []
    for i, item in enumerate(available_items):
        badge = format_alarm_badge(item.get("alarm", ""))
        rows.append([(f"⬜ {item['param']}{badge}", ("pick", i))])
    rows.append([("🛑 End Session", END_SESSION)])

    (kind, idx), msg = await ask_grid(
        bot,
        chat_id,
        "☑️ Select ONE parameter to mark (tick) in the grid:\n(All other parameters will be unchecked first)",
        rows,
        allow_end=False,
    )
    if kind == "skip" or idx is None:
        try:
            await msg.edit_text("⏭ Marking skipped")
        except Exception:
            pass
        return None

    chosen_item = available_items[idx]
    badge = format_alarm_badge(chosen_item.get("alarm", ""))
    try:
        await msg.edit_text(f"☑️ Selected parameter: {chosen_item['param']}{badge}")
    except Exception:
        pass
    return chosen_item["param"]


# =====================================================================================
# Login (Okta)
# =====================================================================================
def load_accounts():
    if not os.path.exists(CREDENTIALS_FILE):
        raise Exception(
            f"{CREDENTIALS_FILE} not found. Set CREDENTIALS_JSON in Environment Variables: "
            '{"accounts": [{"name": "...", "email": "...", "password": "..."}]}'
        )
    with open(CREDENTIALS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    accounts = data.get("accounts", []) if isinstance(data, dict) else data
    accounts = [a for a in accounts if a.get("email") and a.get("password")]
    if not accounts:
        raise Exception(f"{CREDENTIALS_FILE} has no account with both 'email' and 'password'.")
    return accounts


class LoginUI:
    """Everything the login flow needs to ask you in Telegram."""

    def __init__(self, bot, chat_id):
        self.bot = bot
        self.chat_id = chat_id
        self.account = None
        self.code_since = None      # when the automatic login code was asked for
        self.auto_used = False      # one automatic code per login, then a person decides

    async def choose_account(self, force=False):
        """The account this chat used last time, without asking. force=True always asks."""
        self.account = await self._pick_account(force)
        return self.account

    async def _pick_account(self, force):
        accounts = load_accounts()
        if len(accounts) == 1:
            return accounts[0]
        saved = monitor_state.load()["accounts"].get(str(self.chat_id), "").lower()
        if not saved:
            from monitor import links
            saved = links.owner_account(self.chat_id, [a["email"] for a in accounts])
        mine = next((a for a in accounts if a["email"].lower() == saved), None)
        if mine and not force:
            return mine
        options = [(f"{a.get('name') or 'Account'} — {a['email']}", a) for a in accounts]
        account = await ask_choice(self.bot, self.chat_id, "🔐 Login needed. Which email should I use?", options)
        self._keep(account)                 # already now: a login that is not finished must not ask again
        return account

    def _keep(self, account):
        with monitor_state.change() as st:
            if st["accounts"].get(str(self.chat_id)) != "ask":       # "Ask me at every login" in /account
                st["accounts"][str(self.chat_id)] = account["email"]

    def remember(self, account):
        """Called after a login that worked: this account becomes the default of this Telegram chat."""
        self.auto_used = False
        self._keep(account)

    def _auto_code(self):
        """Only for the owner's own chat and the owner's own account. Anyone else must type the code."""
        from monitor import links
        return links.auto_code_for(self.chat_id, (self.account or {}).get("email", ""))

    async def confirm_mfa_email(self, shown_text):
        self.code_since = None
        if not self.auto_used and self._auto_code():
            self.auto_used = True
            self.code_since = datetime.now(timezone.utc)
            return True
        return await ask_choice(
            self.bot,
            self.chat_id,
            f"📧 Verification step:\n{shown_text}\n\nShould I send the code to this email?",
            [("✅ Yes, send the code", True), ("❌ No, use another email", False)],
        )

    async def ask_code(self):
        since, self.code_since = self.code_since, None       # one automatic try, then the user is asked
        if since:
            from monitor import mailbox
            try:
                code = await asyncio.to_thread(mailbox.wait_for_code, since)
                problem = "" if code else "no code email arrived"
            except Exception as e:
                code, problem = "", str(e)[:200]
            await self.bot.send_message(self.chat_id, "🔑 Logging in to ProductionLink with the code from your mailbox."
                                        if code else f"⚠️ I could not read the login code from your mailbox: {problem}.")
            if code:
                return code
        return await ask_text(
            self.bot,
            self.chat_id,
            "🔢 Send me the 6-digit code from your email now (or send 'cancel').",
            r"^\d{6}$",
            delete=True,
        )


HEADING = 'h2[data-se="o-form-head"]'
EMAIL_INPUT = "#idp-discovery-username"
EMAIL_NEXT = "#idp-discovery-submit"
REMEMBER_INPUT = 'input[name="remember"]'
REMEMBER_LABEL = 'label[data-se-for-name="remember"]'
PASS_USER = "#okta-signin-username"
PASS_INPUT = "#okta-signin-password"
PASS_SUBMIT = "#okta-signin-submit"
MFA_TEXT = ".mfa-send-email-content"
MFA_SEND = 'input[type="submit"][value="Send me the code"]'
CODE_INPUT = 'input[name="answer"]'
DEVICE_INPUT = 'input[name="rememberDevice"]'
DEVICE_LABEL = 'label[data-se-for-name="rememberDevice"]'
CODE_VERIFY = 'input[type="submit"][value="Verify"]'
BACK_LINK = 'a[data-se="signout-link"]'
ERROR_BOX = '[data-se="o-form-error-container"]'


async def _visible(page, selector):
    try:
        return await page.locator(selector).first.is_visible()
    except Exception:
        return False


async def login_state(page):
    """Which Okta step is on screen right now (None if no known step)."""
    if await _visible(page, PASS_INPUT):
        return "password"
    if await _visible(page, EMAIL_INPUT):
        return "email"
    if await _visible(page, CODE_INPUT):
        return "mfa_code"
    if await _visible(page, MFA_SEND) or await _visible(page, MFA_TEXT):
        return "mfa_send"
    return None


async def logged_in(page):
    """True once the ProductionLink search icon exists in any frame."""
    for fr in page.frames:
        try:
            if await fr.query_selector("#assetSearch"):
                return True
        except Exception:
            pass
    return False


async def error_text(page):
    try:
        t = await page.locator(ERROR_BOX).first.inner_text(timeout=1000)
        return re.sub(r"\s+", " ", t or "").strip()
    except Exception:
        return ""


async def ensure_checked(page, input_sel, label_sel):
    """Make sure a (custom) checkbox is ticked: click its label, fall back to a JS click."""
    box = page.locator(input_sel).first
    try:
        if await page.locator(input_sel).count() == 0 or await box.is_checked():
            return
    except Exception:
        return
    try:
        await page.locator(label_sel).first.click(timeout=3000)
    except Exception:
        try:
            await box.evaluate("e => e.click()")
        except Exception:
            pass


async def click_back(page):
    try:
        await page.locator(BACK_LINK).first.click(timeout=5000)
    except Exception:
        pass
    await asyncio.sleep(2)


async def okta_login(page, ui, notify):
    account = None
    attempts = {"password": 0, "code": 0, "send": 0}

    for _ in range(150):
        if await logged_in(page):
            if account:
                ui.remember(account)
            await notify("✅ Login completed")
            return

        state = await login_state(page)
        if state is None:
            await asyncio.sleep(1.5)
            continue

        if account is None:
            account = await ui.choose_account()
            await notify(f"👤 Using account: {account['email']}")
        email = account["email"]

        if state == "email":
            await notify("✉️ Entering the email...")
            await page.fill(EMAIL_INPUT, email)
            await ensure_checked(page, REMEMBER_INPUT, REMEMBER_LABEL)
            await page.locator(EMAIL_NEXT).first.click()
            await asyncio.sleep(3)

        elif state == "password":
            attempts["password"] += 1
            if attempts["password"] > 3:
                raise Exception("The password step came back several times; stopped to avoid locking the account.")

            if await page.locator(PASS_USER).count():
                user_loc = page.locator(PASS_USER).first
                if (await user_loc.input_value()).strip().lower() != email.lower():
                    if await user_loc.is_enabled():
                        await user_loc.fill(email)
                    else:
                        await notify("↩️ The page shows another email, going back to sign in...")
                        await click_back(page)
                        continue

            await notify("🔑 Entering the password...")
            await page.fill(PASS_INPUT, account["password"])
            await ensure_checked(page, REMEMBER_INPUT, REMEMBER_LABEL)
            await page.locator(PASS_SUBMIT).first.click()
            await asyncio.sleep(3)
            err = await error_text(page)
            if err:
                raise Exception(f"Login failed: {err} (account {email}; /account changes it)")

        elif state == "mfa_send":
            try:
                shown = re.sub(r"\s+", " ", await page.locator(MFA_TEXT).first.inner_text(timeout=3000)).strip()
            except Exception:
                shown = "(could not read the masked email from the page)"
            if await ui.confirm_mfa_email(shown):
                attempts["send"] += 1
                if attempts["send"] > 3:
                    raise Exception("Login did not complete: the page asked to send the code again and again; stopped.")
                await notify("📨 Requesting the verification code...")
                await page.locator(MFA_SEND).first.click()
                await asyncio.sleep(3)
            else:
                await notify("↩️ Going back to choose another email...")
                await click_back(page)
                account = await ui.choose_account(force=True)
                await notify(f"👤 Using account: {account['email']}")

        elif state == "mfa_code":
            attempts["code"] += 1
            if attempts["code"] > 3:
                raise Exception("The verification code was rejected 3 times; stopped.")
            await page.fill(CODE_INPUT, await ui.ask_code())
            await ensure_checked(page, DEVICE_INPUT, DEVICE_LABEL)
            await page.locator(CODE_VERIFY).first.click()
            await asyncio.sleep(3)
            err = await error_text(page)
            if err:
                await notify(f"⚠️ The code was not accepted: {err}")

    try:
        heading = (await page.locator(HEADING).first.inner_text(timeout=2000)).strip()
    except Exception:
        heading = ""
    raise Exception(f"Login did not complete in time (page heading: '{heading}').")


async def ensure_logged_in(page, ui, notify):
    """Either already logged in, or on the Okta page (then run the login flow)."""
    await notify("🔐 Checking login status...")
    for _ in range(40):
        if await logged_in(page):
            await notify("✅ Already logged in")
            return
        if await login_state(page) is not None or await _visible(page, HEADING):
            await notify("🔐 Login page detected, signing in...")
            await okta_login(page, ui, notify)
            return
        await asyncio.sleep(2)


# =====================================================================================
# Page helpers & Verified Well Search (with Breadcrumb Confirmation)
# =====================================================================================
async def find_in_frames(page, selector, timeout=60, need_size=False):
    """Poll every frame (including nested ones) until `selector` exists. Returns (frame, element)."""
    for _ in range(int(timeout)):
        for fr in page.frames:
            try:
                el = await fr.query_selector(selector)
                if el and (
                    not need_size
                    or await el.evaluate(
                        "e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }"
                    )
                ):
                    return fr, el
            except Exception:
                pass
        await asyncio.sleep(1)
    return None, None


def frames_report(page):
    lines = [f"page.url = {page.url}"]
    for i, fr in enumerate(page.frames):
        lines.append(f"[{i}] name='{fr.name}' url={fr.url[:120]}")
    return "\n".join(lines)


async def click(el):
    """Real click, with a JS click as fallback."""
    try:
        await el.click(timeout=3000)
    except Exception:
        await el.evaluate("e => e.click()")


async def js_click(el):
    await el.evaluate("e => e.click()")


def clean_well_name(well_name: str) -> str:
    """Strips leading/trailing whitespace and any trailing periods or spaces from a well name."""
    name = str(well_name or "").strip()
    while name and name[-1] in (" ", "."):
        name = name[:-1].rstrip()
    return re.sub(r"^(?:ESP_|HPUMP_)", "", name, flags=re.I).strip()


KNOWN_PREFIX = {}      # well name -> "ESP_" or "HPUMP_", as ProductionLink itself showed it


def remember_prefix(full_name):
    """Keep the real beginning of a well's name ('ESP_SHAHD SE-60'), so that it does not have to be guessed."""
    m = re.match(r"\s*(ESP_|HPUMP_)", str(full_name or ""), re.I)
    if m:
        KNOWN_PREFIX[clean_well_name(full_name).upper()] = m.group(1).upper()


def well_prefixes(well_name):
    """The beginnings to search a well with. Some SHAHD and ZAHRAA wells are horizontal pumps, others are ESP wells:
    when it is not known, and the name does not say HPS, both are tried in turn."""
    first = get_well_prefix(well_name)
    upper = well_name.upper()
    if upper in KNOWN_PREFIX or "HPS" in upper or first == "ESP_":
        return [first]
    return [first, "ESP_"]


def get_well_prefix(well_name: str) -> str:
    """Returns 'HPUMP_' if the name contains 'HPS', 'SHAHD', or 'ZAHRAA' (case-insensitive), otherwise 'ESP_'."""
    upper_name = well_name.upper()
    if upper_name in KNOWN_PREFIX:
        return KNOWN_PREFIX[upper_name]
    if "HPS" in upper_name or "SHAHD" in upper_name or "ZAHRAA" in upper_name:
        return "HPUMP_"
    return "ESP_"


async def get_current_well_name(page):
    """Reads the breadcrumb (<li class="current"><a>ESP_WellName</a></li>) across frames
    to find out which well is actually open right now."""
    for fr in page.frames:
        try:
            for el in await fr.query_selector_all("li.current a"):
                txt = re.sub(r"\s+", " ", (await el.inner_text()) or "").strip()
                if txt and ("ESP_" in txt.upper() or "HPUMP_" in txt.upper()):
                    return txt
        except Exception:
            pass
    for fr in page.frames:
        try:
            el = await fr.query_selector("li.current a")
            if el:
                txt = re.sub(r"\s+", " ", (await el.inner_text()) or "").strip()
                if txt:
                    return txt
        except Exception:
            pass
    return None


async def close_search_box(page, frame=None):
    """Attempts to close/reset the search box via 'span.deleteiconAsset span' if visible."""
    frames_to_check = [frame] if frame else page.frames
    for fr in frames_to_check:
        if not fr:
            continue
        try:
            clear_icon = await fr.query_selector("span.deleteiconAsset span")
            if clear_icon and await clear_icon.is_visible():
                await click(clear_icon)
                await asyncio.sleep(0.5)
        except Exception:
            pass


async def open_search_box(page, frame):
    """Ensures the search input box (#assetSearchText) is open and returns it."""
    try:
        existing = await frame.query_selector("#assetSearchText")
        if existing and await existing.is_visible():
            return existing
    except Exception:
        pass

    search_icon = await frame.query_selector("#assetSearch")
    if not search_icon:
        frame, search_icon = await find_in_frames(page, "#assetSearch", timeout=20)
    if not search_icon:
        raise Exception("Search icon (#assetSearch) not found.")

    try:
        await search_icon.click(timeout=3000)
    except Exception:
        await js_click(search_icon)

    await asyncio.sleep(0.8)
    search_input = await frame.query_selector("#assetSearchText")
    if not search_input:
        _, search_input = await find_in_frames(page, "#assetSearchText", timeout=15, need_size=True)
    if not search_input:
        raise Exception("Search input (#assetSearchText) not found.")
    return search_input


async def click_well_result(page, search_term):
    """Click an element whose whole text equals the well name (case-insensitive)."""
    pattern = re.compile(rf"^\s*{re.escape(search_term)}\s*$", re.I)
    for fr in page.frames:
        try:
            loc = fr.get_by_text(pattern)
            for i in range(await loc.count()):
                if await loc.nth(i).is_visible():
                    await click(loc.nth(i))
                    await asyncio.sleep(1)
                    return f"frame '{fr.name}' match #{i}"
        except Exception:
            continue
    return None


async def dump_candidates(page, needle):
    """List elements whose text contains the well name (for error messages)."""
    out = []
    for fr in page.frames:
        try:
            rows = await fr.evaluate(
                """(needle) => {
                    const res = [];
                    const n = needle.toLowerCase();
                    for (const el of document.querySelectorAll('body *')) {
                        const t = (el.innerText || '').trim();
                        if (t && t.length < 80 && t.toLowerCase().includes(n) && el.children.length < 3) {
                            const r = el.getBoundingClientRect();
                            res.push(`<${el.tagName.toLowerCase()} id='${el.id}'> '${t}' visible=${r.width>0&&r.height>0}`);
                            if (res.length >= 8) break;
                        }
                    }
                    return res;
                }""",
                needle,
            )
            out += [f"[frame '{fr.name}'] {r}" for r in rows]
        except Exception:
            pass
    return "\n".join(out) if out else "(none found)"


ACTIVE_JS = """el => {
    const re = /(^|[\\s_-])(active|selected|current|on)([\\s_-]|$)/i;
    let n = el;
    for (let i = 0; i < 3 && n; i++, n = n.parentElement) {
        if (re.test(n.className || '')) return true;
        if (n.getAttribute && n.getAttribute('aria-selected') === 'true') return true;
    }
    return false;
}"""


async def ensure_tab_open(page, selector, name, notify, timeout=40, required=True):
    """Make sure the tab/link matching `selector` is the active one; click it if it isn't."""
    _, tab = await find_in_frames(page, selector, timeout=timeout)
    if not tab:
        if required:
            raise Exception(f"The '{name}' tab was not found.\n" + frames_report(page))
        await notify(f"ℹ️ {name} link not found; continuing (it may already be open)")
        return
    if await tab.evaluate(ACTIVE_JS):
        await notify(f"✅ {name} is already open")
        return
    await notify(f"📑 Opening {name}...")
    await click(tab)
    await asyncio.sleep(4)
    await notify(f"✅ {name} opened")


async def open_well(well_name, page, notify, login_ui):
    """Open ProductionLink (if not already open), search for the well, and verify via the
    breadcrumb (`li.current a`) that the requested well is confirmed open (up to MAX_SEARCH_ATTEMPTS)."""
    if not await logged_in(page):
        await notify("🌐 Opening ProductionLink...")
        await page.goto(SITE_URL, wait_until="domcontentloaded")
        await ensure_logged_in(page, login_ui, notify)

    frame, search_icon = await find_in_frames(page, "#assetSearch", timeout=90)
    if not search_icon:
        raise Exception("Search icon (#assetSearch) not found in any frame.\n" + frames_report(page))

    cleaned_name = clean_well_name(well_name)
    upper_name = cleaned_name.upper()
    names = [f"{p}{cleaned_name}" for p in well_prefixes(cleaned_name)]
    expected_well = names[0]

    already_open = await get_current_well_name(page)
    if already_open and already_open.strip().upper() in [n.strip().upper() for n in names]:
        expected_well = next(n for n in names if n.strip().upper() == already_open.strip().upper())
        remember_prefix(expected_well)
        await notify(f"✅ Well '{already_open}' is already confirmed open.")
        return expected_well, upper_name, "already_open"

    last_error = None
    last_seen_well = None
    clicked = None

    for attempt in range(1, MAX_SEARCH_ATTEMPTS + 1):
        expected_well = names[(attempt - 1) % len(names)]
        try:
            await notify(f"🔍 Searching '{expected_well}' (attempt {attempt}/{MAX_SEARCH_ATTEMPTS})...")
            await close_search_box(page, frame)
            await asyncio.sleep(0.3)

            search_input = await open_search_box(page, frame)
            await click(search_input)
            await asyncio.sleep(0.3)
            await search_input.evaluate("el => { el.value = ''; el.focus(); }")
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Delete")
            await page.keyboard.type(expected_well, delay=70)
            await asyncio.sleep(2.0)

            clicked = await click_well_result(page, expected_well)
            await page.keyboard.press("Enter")
            await asyncio.sleep(3.0)
            if not clicked:
                clicked = await click_well_result(page, expected_well)

            await find_in_frames(page, "#productionEventLink, li.current a", timeout=20)

            current_well = None
            for _ in range(8):
                current_well = await get_current_well_name(page)
                last_seen_well = current_well
                if current_well and current_well.strip().upper() == expected_well.strip().upper():
                    break
                await asyncio.sleep(1.0)

            if current_well and current_well.strip().upper() == expected_well.strip().upper():
                remember_prefix(expected_well)
                await notify(f"✅ Confirmed well open via breadcrumb: '{current_well}' (attempt {attempt})")
                await close_search_box(page, frame)
                return expected_well, upper_name, clicked or "enter_confirmed"

            await notify(
                f"⚠️ Attempt {attempt} mismatch — expected '{expected_well}', breadcrumb shows '{current_well}'."
            )

        except Exception as e:
            last_error = e
            await notify(f"⚠️ Search attempt {attempt} error: {str(e)[:120]}")

        await close_search_box(page, frame)
        await asyncio.sleep(1.0)

    if last_error is not None:
        raise Exception(
            f"Could not open well '{expected_well}' after {MAX_SEARCH_ATTEMPTS} attempts. Last error: {last_error}"
        )
    raise Exception(
        f"Could not open well '{expected_well}' after {MAX_SEARCH_ATTEMPTS} attempts. "
        f"Last well seen open was: '{last_seen_well}'."
    )


# =====================================================================================
# Trends: chart well title, period estimation ("Last Day" for 1 D, or hours/days), PD/PIP toggle
# =====================================================================================
async def get_chart_well_name(page, fallback=""):
    """Read the well name from <div id='Gauge_...chartHeader_Title' class='chart-header-title'>FAJR-48</div>."""
    for fr in page.frames:
        try:
            el = await fr.query_selector('div.chart-header-title, div[id$="chartHeader_Title"]')
            if el:
                t = re.sub(r"\s+", " ", (await el.inner_text()) or "").strip()
                if t:
                    return re.sub(r"^(?:ESP_|HPUMP_)", "", t, flags=re.I).strip()
        except Exception:
            pass
    bc = await get_current_well_name(page)
    if bc:
        return re.sub(r"^(?:ESP_|HPUMP_)", "", bc, flags=re.I).strip()
    return re.sub(r"^(?:ESP_|HPUMP_)", "", (fallback or "").strip(), flags=re.I)


async def get_range_text(page):
    """The 'Oct 12, 2026 00:23 - Oct 13, 2026 19:00' text shown above the chart."""
    for fr in page.frames:
        try:
            el = await fr.query_selector("div.data-range")
            if el:
                t = re.sub(r"\s+", " ", await el.inner_text()).strip()
                if t:
                    return t
        except Exception:
            pass
    return ""


def _parse_any_dt(s: str):
    """Parse date/time strings like 'Oct 14, 2026 18:00' or '10/14/2026 18:00:00'."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    for fmt in (
        "%b %d, %Y %H:%M:%S",
        "%b %d, %Y %H:%M",
        "%B %d, %Y %H:%M:%S",
        "%B %d, %Y %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%d %b %Y %H:%M",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _format_period_duration(total_hours: float) -> str:
    """If < 24 hours, format in hours (nearest 0.5h).
    If >= 24 hours, estimate in days (nearest 0.5d, or 'Last Day' for 1 day)."""
    if total_hours < 24.0:
        half_steps = max(1, round(total_hours * 2))
        val = half_steps / 2.0
        if val.is_integer():
            whole = int(val)
            unit = "Hour" if whole == 1 else "Hours"
            return f"Last {whole} {unit}"
        return f"Last {val:.1f} Hours"

    # 24 hours or more -> estimate to days (rounded to nearest 0.5 day)
    days_raw = total_hours / 24.0
    half_day_steps = max(2, round(days_raw * 2))
    days_val = half_day_steps / 2.0

    if days_val == 1.0:
        return "Last Day"
    elif days_val.is_integer():
        return f"Last {int(days_val)} Days"
    else:
        return f"Last {days_val:.1f} Days"


def compute_period_label(period: dict, range_text: str = "") -> str:
    """Return 'Last Day' for 1 D preset, hours if < 24h, or estimated days if >= 24h."""
    if period and period.get("type") == "preset":
        key = re.sub(r"\s+", "", period.get("label", "")).upper()
        preset_map = {
            "1D": "Last Day",
            "3D": "Last 3 Days",
            "1W": "Last 7 Days",
            "2W": "Last 14 Days",
            "1M": "Last 30 Days",
            "2M": "Last 60 Days",
            "1Y": "Last 365 Days",
        }
        if key in preset_map:
            return preset_map[key]

    if period and period.get("type") == "default":
        return "Last Day"

    # Parse actual timestamps from the chart header range text
    if range_text:
        clean_rng = re.sub(r"\(.*?\)", "", range_text).strip()
        parts = [p.strip() for p in re.split(r"\s+-\s+|\s+to\s+", clean_rng) if p.strip()]
        if len(parts) == 2:
            dt1, dt2 = _parse_any_dt(parts[0]), _parse_any_dt(parts[1])
            if dt1 and dt2 and dt2 > dt1:
                hours = (dt2 - dt1).total_seconds() / 3600.0
                return _format_period_duration(hours)

    # Fallback to user-selected custom start/end
    if period and period.get("type") == "custom" and period.get("start") and period.get("end"):
        hours = (period["end"] - period["start"]).total_seconds() / 3600.0
        if hours > 0:
            return _format_period_duration(hours)

    return "Last Day"


async def set_tag_visibility_on_chart(page, selector: str, label: str, remove_tag: bool, notify):
    """Ensure a chart tag (e.g. PIP or PD) is hidden (if remove_tag=True) or visible (if remove_tag=False)."""
    for fr in page.frames:
        try:
            await fr.evaluate("""() => {
                document.querySelectorAll('#freezeDataContainer img[id$="_close"]').forEach(b => b.click());
                const fc = document.getElementById('freezeDataContainer');
                if (fc) fc.style.pointerEvents = 'auto';
            }""")
        except Exception:
            pass
    await asyncio.sleep(0.4)

    async def check_tag_state():
        _, tag_el = await find_in_frames(page, selector, timeout=10, need_size=True)
        if not tag_el:
            return None, False
        is_hidden = await tag_el.evaluate("""(el) => {
            const valSpan = el.querySelector('.tagContainerValue');
            const lineEl = el.querySelector('svg line');
            const valColor = valSpan ? (valSpan.style.color || getComputedStyle(valSpan).color || '') : '';
            const strokeColor = lineEl ? (lineEl.style.stroke || lineEl.getAttribute('stroke') || '') : '';
            const combined = (valColor + ' ' + strokeColor).replace(/\\s+/g, '').toLowerCase();
            return combined.includes('204,204,204') || combined.includes('#ccc') || combined.includes('#cccccc');
        }""")
        return tag_el, is_hidden

    tag_el, currently_hidden = await check_tag_state()
    if not tag_el:
        if remove_tag:
            await notify(f"⚠️ {label} tag container not found on chart.")
        return

    want_hidden = bool(remove_tag)
    if currently_hidden == want_hidden:
        state_str = "removed from" if want_hidden else "visible on"
        await notify(f"✅ {label} is already {state_str} the chart.")
        return

    action_str = f"remove {label} from" if want_hidden else f"restore {label} on"
    await notify(f"📉 Clicking '{label}' tag to {action_str} the chart...")

    for attempt in range(1, 4):
        tag_el, currently_hidden = await check_tag_state()
        if not tag_el or currently_hidden == want_hidden:
            break

        await tag_el.scroll_into_view_if_needed()
        await asyncio.sleep(0.3)

        if attempt == 1:
            await click(tag_el)
        elif attempt == 2:
            inner = await tag_el.query_selector('span[id$="_tagName"], span.tagContainerValue')
            await click(inner or tag_el)
        else:
            await tag_el.evaluate("""(el) => {
                el.click();
                const sp = el.querySelector('span[id$="_tagName"]') || el.querySelector('.tagContainerValue');
                if (sp) sp.click();
            }""")

        await asyncio.sleep(3.5)

        _, currently_hidden = await check_tag_state()
        if currently_hidden == want_hidden:
            break
        await notify(f"🔁 {label} toggle check (attempt {attempt}/3): retrying click...")

    _, final_hidden = await check_tag_state()
    if final_hidden == want_hidden:
        await notify(f"✅ {label} {'removed from' if want_hidden else 'restored on'} the chart.")
    else:
        await notify(f"⚠️ {label} tag was clicked, but its color did not change as expected.")


async def find_preset_button(page, label, timeout=20):
    """The span.defaultFilter whose text is the label ('1 D', '3 D', ...; the page uses &nbsp;)."""
    want = re.sub(r"\s+", "", label)
    for _ in range(timeout):
        for fr in page.frames:
            try:
                for el in await fr.query_selector_all("span.defaultFilter"):
                    if re.sub(r"\s+", "", await el.inner_text()) == want:
                        return el
            except Exception:
                pass
        await asyncio.sleep(1)
    return None


async def open_date_picker(page, notify):
    """Click the date picker icon until the start-date box shows up. Returns that box."""
    for attempt in range(1, CUSTOM_OPEN_ATTEMPTS + 1):
        _, icon = await find_in_frames(page, "div.custom-duration-cal.trendsPlotDatePicker", timeout=4, need_size=True)
        if icon:
            await notify("📅 Opening the custom date picker...")
            await click(icon)
            await asyncio.sleep(CUSTOM_AFTER_OPEN_SEC)
            _, left = await find_in_frames(page, 'input[id$="_DateRangePickerLeftInput"]', timeout=4, need_size=True)
            if left:
                return left
        await notify(f"🔁 Date picker not open yet (attempt {attempt}/{CUSTOM_OPEN_ATTEMPTS})")
    raise Exception("failed to open the date picker")


async def type_date_cleanly(page, el, digits, label, notify):
    """Clear the box (JS click, empty value, Ctrl+A, Delete) and type the digits one by one."""
    for attempt in range(1, 4):
        await el.evaluate("e => { e.click(); e.focus(); }")
        await asyncio.sleep(1)
        await el.evaluate("e => { e.value = ''; }")
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await asyncio.sleep(1)
        for ch in digits:
            await page.keyboard.type(ch)
            await asyncio.sleep(CUSTOM_CHAR_DELAY_SEC)
        await asyncio.sleep(CUSTOM_AFTER_TYPE_SEC)
        shown = await el.input_value()

        shown_digits = re.sub(r"\D", "", shown)
        if shown_digits.startswith(digits):
            await notify(f"✅ {label} entered: {shown}")
            return
        await notify(f"⚠️ {label} shows '{shown}' (expected to start with {digits}), retry {attempt}/3")
    await notify(f"⚠️ {label} may be wrong; continuing anyway")


async def set_chart_dates(page, start, end, notify):
    """Custom range. The boxes take MMDDYYYYHHMM (seconds removed)."""
    start_s = start.strftime("%m%d%Y%H%M")
    end_s = end.strftime("%m%d%Y%H%M")

    left = await open_date_picker(page, notify)

    await asyncio.sleep(CUSTOM_BEFORE_START_SEC)
    await type_date_cleanly(page, left, start_s, "Start", notify)

    await asyncio.sleep(CUSTOM_BEFORE_END_SEC)
    _, right = await find_in_frames(page, 'input[id$="_DateRangePickerRightInput"]', timeout=10, need_size=True)
    if not right:
        raise Exception("the end date box was not found")
    await type_date_cleanly(page, right, end_s, "End", notify)

    _, set_btn = await find_in_frames(page, 'input[id$="_DateRangePickerSet"][value="Set"]', timeout=10, need_size=True)
    if not set_btn:
        raise Exception("the Set button was not found")
    await click(set_btn)
    await notify(f"⏳ Set clicked, waiting {CUSTOM_AFTER_SET_SEC}s for the chart...")
    await asyncio.sleep(CUSTOM_AFTER_SET_SEC)


async def apply_period(page, period, notify):
    """Apply the period chosen in Telegram (preset button or custom date range)."""
    if period["type"] == "preset":
        btn = await find_preset_button(page, period["label"])
        if btn:
            await notify(f"📅 Selecting preset {period['label'].replace(' ', '')}...")
            await click(btn)
            await asyncio.sleep(8)
        else:
            await notify(f"⚠️ Preset '{period['label']}' not found; keeping the current view")

    elif period["type"] == "custom":
        try:
            await set_chart_dates(page, period["start"], period["end"], notify)
        except Exception as e:
            await notify(f"⚠️ Could not set the custom range ({str(e)[:150]}). Cancelling the picker...")
            _, cancel = await find_in_frames(page, 'input[id$="_DateRangePickerCancel"]', timeout=3)
            if cancel:
                try:
                    await click(cancel)
                except Exception:
                    pass
            await asyncio.sleep(2)
            await notify("↩️ Continuing with the chart's current range")

    rng = await get_range_text(page)
    if rng:
        await notify(f"📅 Chart range: {rng}")
    return rng


# =====================================================================================
# Trends: Export Chart Data (.zip -> .xlsx), Unzip, Parse Exact Columns for Gemini
# =====================================================================================
async def _open_export_menu_and_click(page, item_selector: str, item_name: str, notify):
    """Click the Export Chart icon (id$='dataExport'), force its tooltip menu visible if needed,
    and click `item_selector` ('Export Data' or 'Export Status')."""
    fr, icon = await find_in_frames(page, EXPORT_ICON_SEL, timeout=15, need_size=True)
    if not icon:
        raise Exception("Export Chart icon (id$='dataExport') was not found.")

    await click(icon)
    await asyncio.sleep(1.0)

    try:
        await fr.evaluate("""() => {
            document.querySelectorAll('div.export-icon-trendchart .tooltip-links').forEach(d => {
                d.style.display = 'block';
            });
        }""")
    except Exception:
        pass
    await asyncio.sleep(0.5)

    _, menu_item = await find_in_frames(page, item_selector, timeout=10)
    if not menu_item:
        raise Exception(f"'{item_name}' option ({item_selector}) was not found.")

    await notify(f"📥 Clicking '{item_name}'...")
    await click(menu_item)


def _unzip_and_collect_excels(downloaded_path: str, extract_dir: str) -> list:
    """If `downloaded_path` is a .zip file, unzip it into `extract_dir` and return all .xlsx/.xls/.csv paths.
    If it is already an Excel/CSV file, return [downloaded_path]."""
    os.makedirs(extract_dir, exist_ok=True)
    excel_files = []

    if zipfile.is_zipfile(downloaded_path):
        with zipfile.ZipFile(downloaded_path, "r") as zf:
            zf.extractall(extract_dir)
        for root, _, files in os.walk(extract_dir):
            for f in sorted(files):
                if f.lower().endswith((".xlsx", ".xls", ".csv")) and not f.startswith("~$"):
                    excel_files.append(os.path.join(root, f))
    elif downloaded_path.lower().endswith((".xlsx", ".xls", ".csv")):
        dest = os.path.join(extract_dir, os.path.basename(downloaded_path))
        shutil.copy2(downloaded_path, dest)
        excel_files.append(dest)

    return excel_files


def _match_target_col(col_name: str):
    """Match an Excel column header to one of the 6 target ESP/HPUMP parameters."""
    c = re.sub(r"\s+", " ", (col_name or "").strip()).lower()
    if "press-pump intake" in c or "(pi)" in c or "press-suction" in c:
        return "PIP", col_name.strip() or "Press-Pump Intake (Pi)[psi]"
    if "press-pump discharge" in c:
        return "PD", col_name.strip() or "Press-Pump Discharge[psi]"
    if "pwr-motor amps" in c or "pwr-output amps" in c or "motor amps" in c:
        return "Motor Amp", col_name.strip() or "Pwr-Motor Amps Ph B[A]"
    if "status-hz" in c:
        return "Frequency (Hz)", col_name.strip() or "Status-Hz[Hz]"
    if "temp-motor" in c and "intake" not in c:
        return "Tm", col_name.strip() or "Temp-Motor[degF]"
    if "vib-pump x" in c or "vib-hpump" in c:
        return "Vibration (Vx)", col_name.strip() or "Vib-Pump X axis[G]"
    return None, None


def _to_float(val):
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if not s or s in ("-", "N/A", "null", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def extract_excel_text_for_ai(excel_paths: list, max_chars: int = 40000) -> str:
    """Read exported Excel/CSV files (with read_only=False), compute exact Start/End/Min/Max
    plus chronological phase breakdowns, and build per-parameter time series."""
    if not excel_paths:
        return ""

    chunks = []
    for path in excel_paths:
        fname = os.path.basename(path)
        try:
            all_rows = []
            if path.lower().endswith(".csv"):
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    for r in csv.reader(f):
                        if any(c is not None and str(c).strip() != "" for c in r):
                            all_rows.append(["" if c is None else str(c).strip() for c in r])
            else:
                wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
                for sheet_name in wb.sheetnames:
                    ws = wb[sheet_name]
                    for row in ws.iter_rows(values_only=True):
                        if any(c is not None and str(c).strip() != "" for c in row):
                            all_rows.append(["" if c is None else str(c).strip() for c in row])
                wb.close()

            if not all_rows:
                continue

            header_idx = 0
            for idx, r in enumerate(all_rows[:20]):
                joined = " ".join(r).lower()
                if any(
                    k in joined
                    for k in ("status-hz", "temp-motor", "press-pump", "press-suction", "pwr-motor", "pwr-output")
                ):
                    header_idx = idx
                    break

            headers = all_rows[header_idx]
            data_rows = all_rows[header_idx + 1 :]

            relevant_cols = {}
            for c_idx, h in enumerate(headers):
                short_name, canonical = _match_target_col(h)
                if short_name:
                    relevant_cols[c_idx] = (short_name, h or canonical)

            stats_lines = ["=== EXACT CALCULATED SUMMARY & CHRONOLOGICAL PHASES FROM EXCEL ==="]
            per_param_series = ["=== SAMPLED TIME-SERIES PER PARAMETER (NON-EMPTY READINGS) ==="]

            for c_idx, (short_name, col_header) in relevant_cols.items():
                pts = []
                for r in data_rows:
                    if c_idx < len(r):
                        v = _to_float(r[c_idx])
                        if v is not None:
                            ts = r[0] if len(r) > 0 else ""
                            pts.append((ts, v))
                if pts:
                    start_ts, start_v = pts[0]
                    end_ts, end_v = pts[-1]
                    min_idx = min(range(len(pts)), key=lambda i: pts[i][1])
                    max_idx = max(range(len(pts)), key=lambda i: pts[i][1])
                    min_ts, min_v = pts[min_idx]
                    max_ts, max_v = pts[max_idx]
                    all_zero = all(abs(x[1]) < 1e-6 for x in pts)

                    # Order the key turning points chronologically (Start -> Extremes -> End)
                    key_indices = sorted({0, min_idx, max_idx, len(pts) - 1})
                    turning_str = " -> ".join(f"{pts[i][1]} (at {pts[i][0]})" for i in key_indices)

                    stats_lines.append(
                        f"- {short_name} (Excel column '{col_header}'):\n"
                        f"  • First={start_v} (at {start_ts}) | Last={end_v} (at {end_ts}) | "
                        f"Min={min_v} (at {min_ts}) | Max={max_v} (at {max_ts}) | AllZero={all_zero}\n"
                        f"  • Chronological Turning Points: {turning_str}"
                    )

                    sample_n = 50
                    if len(pts) > sample_n:
                        step = (len(pts) - 1) / float(sample_n - 1)
                        idxs = {round(i * step) for i in range(sample_n)}
                        idxs.update({0, len(pts) - 1, min_idx, max_idx})
                        sampled = [pts[i] for i in sorted(idxs)]
                    else:
                        sampled = pts
                    series_str = ", ".join(f"[{ts}: {v}]" for ts, v in sampled)
                    per_param_series.append(
                        f"\n• {short_name} ({col_header}) progression ({len(sampled)}/{len(pts)} pts):\n  {series_str}"
                    )
                else:
                    stats_lines.append(f"- {short_name} (Excel column '{col_header}'): No numeric data rows found")

            chunks.append(
                f"=== File: {fname} (Total rows in sheet: {len(data_rows)}) ===\n"
                + "\n".join(stats_lines)
                + "\n\n"
                + "\n".join(per_param_series)
            )
        except Exception as e:
            chunks.append(f"=== File: {fname} (could not parse: {e}) ===")

    return "\n\n".join(chunks)[:max_chars]


async def export_and_download_chart_excel(page, notify, extract_dir: str) -> list:
    """Follows the exact Export Chart -> Export Data -> (optional OK dialog) -> 50s wait ->
    Export Status -> first row download workflow. Unzips the .zip and returns the list of Excel file paths."""
    os.makedirs(extract_dir, exist_ok=True)
    downloaded_zip_path = None

    await notify("📥 Starting chart data export...")

    immediate_dl_fut = asyncio.get_running_loop().create_future()

    def _on_dl(dl):
        if not immediate_dl_fut.done():
            immediate_dl_fut.set_result(dl)

    page.on("download", _on_dl)
    try:
        await _open_export_menu_and_click(page, EXPORT_DATA_LI_SEL, "Export Data", notify)

        ok_btn = None
        for _ in range(12):
            if immediate_dl_fut.done():
                break
            _, btn = await find_in_frames(page, EXPORT_OK_BTN_SEL, timeout=1)
            if btn and await btn.is_visible():
                ok_btn = btn
                break
            await asyncio.sleep(0.5)

        if immediate_dl_fut.done():
            dl = await immediate_dl_fut
            fname = dl.suggested_filename or "chart_export.zip"
            downloaded_zip_path = os.path.join(extract_dir, fname)
            await dl.save_as(downloaded_zip_path)
            await notify(f"✅ Export downloaded directly: {fname}")
        else:
            if ok_btn:
                await notify("🆗 'Export Notification' popup appeared; clicking OK...")
                await click(ok_btn)
                await asyncio.sleep(1.0)
            else:
                await notify("ℹ️ No 'Export Notification' popup appeared; proceeding to wait for background export...")

            await notify(f"⏳ Waiting {EXPORT_BG_WAIT_SEC}s for the export file to be created...")
            await asyncio.sleep(EXPORT_BG_WAIT_SEC)

            await _open_export_menu_and_click(page, EXPORT_STATUS_LI_SEL, "Export Status", notify)
            await asyncio.sleep(3.0)

            status_fr, dl_el = await find_in_frames(page, EXPORT_FIRST_ROW_DL_SEL, timeout=25, need_size=True)
            if not dl_el:
                raise Exception("Export Status table or first row download icon (#downloladStatusTd0) was not found.")

            img_el = await status_fr.query_selector(
                'td#downloladStatusTd0 img[onclick*="downloadExportedFile"]'
            ) or dl_el

            await notify("📥 Clicking download on the first row of Export Status...")
            async with page.expect_download(timeout=60000) as dl_info:
                await click(img_el)
            dl = await dl_info.value
            fname = dl.suggested_filename or "chart_export.zip"
            downloaded_zip_path = os.path.join(extract_dir, fname)
            await dl.save_as(downloaded_zip_path)
            await notify(f"✅ Downloaded export archive: {fname}")

            try:
                close_dlg_btn = await status_fr.query_selector(
                    'div[aria-describedby$="exportDownlaodStatusDiv"] button.ui-dialog-titlebar-close'
                )
                if close_dlg_btn and await close_dlg_btn.is_visible():
                    await click(close_dlg_btn)
            except Exception:
                pass
    finally:
        try:
            page.remove_listener("download", _on_dl)
        except Exception:
            pass

    if not downloaded_zip_path or not os.path.exists(downloaded_zip_path):
        raise Exception("Export file download did not produce a saved file.")

    excel_files = _unzip_and_collect_excels(downloaded_zip_path, extract_dir)
    await notify(f"📂 Unzipped {len(excel_files)} Excel/data file(s) from export.")
    return excel_files


# =====================================================================================
# Trends: points, crop, capture
# =====================================================================================
async def place_points(page, chart_area, notify):
    """Ensure 2 freeze points are placed at the true start (+10px) and true right end of _chartArea."""

    chart_frame, plot_el = await find_in_frames(
        page, 'div[id^="Gauge_"][id$="_chartArea"]', timeout=15, need_size=True
    )
    if not plot_el:
        chart_frame, plot_el = await find_in_frames(
            page, 'div.highcharts-container', timeout=10, need_size=True
        )
    if not plot_el:
        raise Exception("Could not find Highcharts _chartArea in any frame.")

    await plot_el.scroll_into_view_if_needed()
    await asyncio.sleep(0.5)

    box = await plot_el.bounding_box()
    if not box:
        raise Exception("Could not read _chartArea bounding box.")

    curve_targets = await plot_el.evaluate("""(el, {leftMargin, rightMargin}) => {
        const w = el.clientWidth || el.getBoundingClientRect().width;
        const h = el.clientHeight || el.getBoundingClientRect().height;
        const plotOffsetLeft = parseFloat(el.style.left) || getComputedStyle(el).left || 311;
        const parsedLeft = parseFloat(plotOffsetLeft) || 0;

        const paths = [...el.querySelectorAll('path.highcharts-tracker')];
        const leftCandidates = [];
        const rightCandidates = [];

        const wantLeftX = leftMargin;
        const wantRightX = w - rightMargin;

        for (const p of paths) {
            const d = p.getAttribute('d') || '';
            const pts = [...d.matchAll(/[ML]\\s*(-?[\\d.]+)\\s+([\\d.]+)/g)].map(m => ({
                x: parseFloat(m[1]),
                y: parseFloat(m[2])
            })).filter(pt => pt.x >= 0 && pt.x <= w && pt.y >= 0 && pt.y <= h);

            if (pts.length > 2) {
                const leftPt = pts.reduce((a, b) => Math.abs(b.x - wantLeftX) < Math.abs(a.x - wantLeftX) ? b : a);
                const realPts = pts.filter(pt => pt.x <= w - 2);
                const pool = realPts.length ? realPts : pts;
                const rightPt = pool.reduce((a, b) => Math.abs(b.x - wantRightX) < Math.abs(a.x - wantRightX) ? b : a);

                leftCandidates.push(leftPt);
                rightCandidates.push(rightPt);
            }
        }

        const sortByActive = (a, b) => (a.y < h - 4 ? -1 : 1) - (b.y < h - 4 ? -1 : 1);
        leftCandidates.sort(sortByActive);
        rightCandidates.sort(sortByActive);

        return {
            w: w,
            h: h,
            plotOffsetLeft: parsedLeft,
            left: leftCandidates,
            right: rightCandidates
        };
    }""", {"leftMargin": START_CLICK_FROM_LEFT_PX, "rightMargin": END_CLICK_FROM_RIGHT_PX})

    plot_w = curve_targets.get("w") or box["width"]
    plot_h = curve_targets.get("h") or box["height"]
    plot_left_css = curve_targets.get("plotOffsetLeft") or 0.0

    left_max_css = plot_left_css + (plot_w * 0.25)
    right_min_css = plot_left_css + (plot_w * 0.75)

    async def get_freeze_boxes():
        return await chart_frame.evaluate("""() => {
            const els = [...document.querySelectorAll('#freezeDataContainer > div[id$="_freezeContainer"].draggable')];
            return els.map(e => ({
                id: e.id,
                left: parseFloat(e.style.left) || 0,
                time: (e.innerText || '').trim().split('\\n')[0] || ''
            }));
        }""")

    async def remove_misplaced_boxes():
        await chart_frame.evaluate("""({leftMax, rightMin}) => {
            const els = [...document.querySelectorAll('#freezeDataContainer > div[id$="_freezeContainer"].draggable')];
            for (const e of els) {
                const l = parseFloat(e.style.left) || 0;
                if (l > leftMax && l < rightMin) {
                    const closeBtn = e.querySelector('img[id$="_close"]');
                    if (closeBtn) closeBtn.click();
                }
            }
        }""", {"leftMax": left_max_css, "rightMin": right_min_css})

    await chart_frame.evaluate("""() => {
        document.querySelectorAll('#freezeDataContainer img[id$="_close"]').forEach(b => b.click());
        const fc = document.getElementById('freezeDataContainer');
        if (fc) fc.style.pointerEvents = 'none';
    }""")
    await asyncio.sleep(0.4)

    async def hover_and_click(x_rel, y_rel, from_right=False):
        abs_x = box["x"] + x_rel
        abs_y = box["y"] + y_rel

        approach_x = abs_x - 25 if from_right else abs_x + 25
        await page.mouse.move(approach_x, abs_y)
        await asyncio.sleep(0.15)
        await page.mouse.move(abs_x, abs_y, steps=6)
        await asyncio.sleep(0.35)
        await page.mouse.down()
        await asyncio.sleep(0.1)
        await page.mouse.up()
        await asyncio.sleep(POINT_WAIT_SEC)

    await notify(
        f"📍 Placing 2 points inside _chartArea (width {plot_w:.0f}x{plot_h:.0f}px, offsetLeft={plot_left_css:.0f}px)..."
    )

    left_pts = curve_targets.get("left") or [{"x": float(START_CLICK_FROM_LEFT_PX), "y": plot_h * POINT_Y_FRAC}]
    right_pts = curve_targets.get("right") or [{"x": plot_w - float(END_CLICK_FROM_RIGHT_PX), "y": plot_h * POINT_Y_FRAC}]

    for attempt in range(4):
        await remove_misplaced_boxes()
        boxes = await get_freeze_boxes()
        has_left = any(b["left"] <= left_max_css for b in boxes)
        has_right = any(b["left"] >= right_min_css for b in boxes)

        if has_left and has_right:
            break

        if not has_left:
            pt = left_pts[attempt % len(left_pts)]
            target_x = max(float(START_CLICK_FROM_LEFT_PX), pt["x"]) + (attempt * 2.0)
            await hover_and_click(target_x, pt["y"], from_right=False)

        await remove_misplaced_boxes()
        boxes = await get_freeze_boxes()
        has_right = any(b["left"] >= right_min_css for b in boxes)

        if not has_right:
            pt = right_pts[attempt % len(right_pts)]
            target_x = min(plot_w - float(END_CLICK_FROM_RIGHT_PX), pt["x"]) - (attempt * 2.0)
            await hover_and_click(target_x, pt["y"], from_right=True)

        await remove_misplaced_boxes()
        boxes = await get_freeze_boxes()
        if any(b["left"] <= left_max_css for b in boxes) and any(b["left"] >= right_min_css for b in boxes):
            break

        await notify(
            f"⚠️ Point check (attempt {attempt + 1}/4): {len(boxes)} valid point(s). Adjusting by 2px and retrying..."
        )

    await chart_frame.evaluate("""() => {
        const fc = document.getElementById('freezeDataContainer');
        if (fc) fc.style.pointerEvents = 'auto';
    }""")

    final_boxes = await get_freeze_boxes()
    if len(final_boxes) >= 2:
        info = ", ".join(f"{b['time']} (left={b['left']:.1f}px)" for b in final_boxes)
        await notify(f"✅ 2 freeze points verified: {info}")
    else:
        await notify(f"⚠️ Only {len(final_boxes)}/2 freeze points could be placed.")


def crop_right(path, px):
    """Remove `px` pixels from the right side of the image."""
    if px <= 0:
        return
    img = Image.open(path)
    w, h = img.size
    if w > px + 10:
        img.crop((0, 0, w - px, h)).save(path)


def get_clean_chart_path(out_path: str) -> str:
    """Return the file path for the clean screenshot (without pinpoints)."""
    base, ext = os.path.splitext(out_path)
    return f"{base}_clean{ext or '.png'}"


async def render_and_screenshot_chart(
    page,
    notify,
    out_path,
    period,
    search_term="",
    extra_wait=0,
    reload_tab=False,
    remove_pip=False,
    remove_pd=False,
    apply_dates=True,
    export_dir=None,
):
    """Apply `period`, toggle PIP/PD, capture a clean screenshot (no points), place 2 freeze points,
    capture the pinpointed screenshot, and optionally export/unzip the Excel data sheet."""
    if reload_tab:
        await notify(f"🔃 Reloading Trends tab (with +{extra_wait}s extra wait)...")
        _, tab = await find_in_frames(page, TRENDS_TAB, timeout=15)
        if tab:
            await click(tab)
            await asyncio.sleep(10 + extra_wait)
        apply_dates = True

    _, chart_area = await find_in_frames(page, CHART_SEL, timeout=75, need_size=True)
    if not chart_area:
        raise Exception(f"Chart not found ({search_term}).\n" + frames_report(page))

    if apply_dates:
        rng_text = await apply_period(page, period, notify)
        if period["type"] != "default":
            if extra_wait > 0:
                await notify(f"⏳ Waiting an extra {extra_wait}s for custom/preset range...")
                await asyncio.sleep(extra_wait)
            _, new_area = await find_in_frames(page, CHART_SEL, timeout=30, need_size=True)
            chart_area = new_area or chart_area

        curve_wait = 6 + extra_wait
        await notify(f"📈 Waiting {curve_wait}s for the curves to finish drawing...")
        await asyncio.sleep(curve_wait)
    else:
        rng_text = await get_range_text(page)

    chart_well_name = await get_chart_well_name(page, fallback=search_term)
    period_label = compute_period_label(period, rng_text)
    await notify(f"🏷 Chart header well: {chart_well_name} | Period: {period_label}")

    # Toggle PIP and PD visibility (also closes any existing freeze points)
    await set_tag_visibility_on_chart(page, PIP_TAG_SEL, "PIP (Press-Pump Intake / Suction)", remove_pip, notify)
    await set_tag_visibility_on_chart(page, PD_TAG_SEL, "PD (Press-Pump Discharge)", remove_pd, notify)

    if remove_pip or remove_pd:
        await notify("⏳ Waiting 4s for chart layout and axes to settle after curve removal...")
        await asyncio.sleep(4.0)

    # Re-fetch chart_area after stabilization
    _, fresh_chart_area = await find_in_frames(page, CHART_SEL, timeout=20, need_size=True)
    chart_area = fresh_chart_area or chart_area

    # Make sure no leftover points or hover tooltips are visible, then capture the CLEAN screenshot
    for fr in page.frames:
        try:
            await fr.evaluate("""() => {
                document.querySelectorAll('#freezeDataContainer img[id$="_close"]').forEach(b => b.click());
            }""")
        except Exception:
            pass
    await page.mouse.move(5, 5)
    await asyncio.sleep(0.4)

    clean_path = get_clean_chart_path(out_path)
    await chart_area.screenshot(path=clean_path)
    crop_right(clean_path, CROP_RIGHT_PX)
    await notify("📸 Clean chart screenshot (without pinpoints) captured")

    # Now place the 2 freeze points and capture the PINPOINTED screenshot
    if PLACE_POINTS:
        try:
            await place_points(page, chart_area, notify)
        except Exception as e:
            await notify(f"⚠️ Could not place the points: {str(e)[:200]} (continuing without them)")

    await chart_area.screenshot(path=out_path)
    crop_right(out_path, CROP_RIGHT_PX)
    await notify("📸 Pinpointed chart screenshot captured")

    # Export and download the Excel data sheet for the current view (if export_dir is given)
    excel_files = []
    if export_dir:
        try:
            shutil.rmtree(export_dir, ignore_errors=True)
            excel_files = await export_and_download_chart_excel(page, notify, export_dir)
        except Exception as e:
            await notify(f"⚠️ Could not export Excel sheet: {str(e)[:200]} (continuing with screenshot)")

    return chart_well_name, period_label, excel_files


async def capture_chart_advanced(
    well_name,
    page,
    notify,
    out_path,
    login_ui,
    period,
    remove_pip=False,
    remove_pd=False,
    extra_wait=0,
    export_dir=None,
):
    """Run the full Trends chart capture process from the start (confirm well via breadcrumb,
    ensure Trends tab is open, wait for chart load, apply period, remove PIP/PD, place 2 points, and export Excel)."""
    search_term, upper_name, clicked = await open_well(well_name, page, notify, login_ui)

    _, tab = await find_in_frames(page, TRENDS_TAB, timeout=20)
    if tab:
        await notify("📑 Opening / refreshing Trends tab...")
        await click(tab)
        await asyncio.sleep(4)

    opened = None
    for _ in range(2):
        opened, _ = await find_in_frames(page, "iframe[id='measurementtblFrame']", timeout=25)
        if opened:
            break
        await notify("🔁 Chart frame not ready, clicking the Trends tab again...")
        _, tab = await find_in_frames(page, TRENDS_TAB, timeout=5)
        if tab:
            await click(tab)
            await asyncio.sleep(3)
    if not opened:
        raise Exception(
            f"Well '{search_term}' was typed but never opened (clicked result: {clicked}).\n"
            f"Elements containing '{upper_name}':\n{await dump_candidates(page, upper_name)}\n\n{frames_report(page)}"
        )

    wait_load = 14 + extra_wait
    await notify(f"⏳ Loading well data and chart ({wait_load}s)...")
    await asyncio.sleep(wait_load)
    return await render_and_screenshot_chart(
        page,
        notify,
        out_path,
        period,
        search_term=upper_name,
        extra_wait=extra_wait,
        reload_tab=False,
        remove_pip=remove_pip,
        remove_pd=remove_pd,
        apply_dates=True,
        export_dir=export_dir,
    )


# =====================================================================================
# Grid View > Facility Parameters (Fast jqxGrid Scanner + Alarm Class Detection)
# =====================================================================================
GRID_ROW_SEL = 'div[role="row"][id^="row"][id$="facilitytblcontainer"]'
GRID_JS = """() => {
  const out = [];
  const alarmRe = /^(high-high|low-low|high|low|hh|ll|hi|lo|alarm|critical|warning)$/i;
  document.querySelectorAll('div[role="row"][id^="row"][id$="facilitytblcontainer"]').forEach(row => {
    const cell3 = row.querySelector('div[columnindex="3"]');
    if (!cell3) return;
    const lab = cell3.querySelector('label');
    if (!lab) return;

    // Detect alarm span class inside columnindex="3" (e.g. <span class="LOW-LOW"></span>)
    let alarm = '';
    cell3.querySelectorAll('span[class]').forEach(sp => {
      const cls = (sp.className || '').trim();
      if (!cls) return;
      for (const token of cls.split(/\\s+/)) {
        if (alarmRe.test(token) || /high|low/i.test(token)) {
          alarm = token;
          break;
        }
      }
    });

    const cell = i => {
      const c = row.querySelector('div[columnindex="' + i + '"]');
      return c ? (c.innerText || '').replace(/\\s+/g, ' ').trim() : '';
    };

    const rowIdxAttr = lab.getAttribute('rowindex');
    out.push({
      name: (lab.getAttribute('actualtagname') || lab.innerText || '').trim(),
      value: cell(4),
      unit: cell(5),
      time: cell(6),
      alarm: alarm,
      rowindex: rowIdxAttr !== null ? parseInt(rowIdxAttr, 10) : null,
    });
  });
  return out;
}"""

# Remembers {normalized_param_name: rowindex} from the latest scan
LAST_GRID_ROW_INDEX = {}
_LAST_SCROLL_Y = 0


def norm_name(s):
    return re.sub(r"\s+", " ", s or "").strip().casefold()


async def grid_frame(page):
    """The frame that currently holds the grid rows."""
    for fr in page.frames:
        try:
            if await fr.query_selector(GRID_ROW_SEL):
                return fr
        except Exception:
            pass
    return None


async def _scroll_grid_to(page, fr, box, y_px: int):
    """Scroll the jqxGrid to vertical offset `y_px` using its native JS API or proportional mouse wheel."""
    global _LAST_SCROLL_Y
    used_js = await fr.evaluate(
        """(y) => {
            try {
                const jq = window.$ || window.jQuery;
                if (jq && jq('#facilitytblcontainer').length) {
                    jq('#facilitytblcontainer').jqxGrid('scrolloffset', y, 0);
                    return true;
                }
            } catch (e) {}
            return false;
        }""",
        y_px,
    )
    if not used_js and box:
        await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        if y_px <= 0:
            for _ in range(5):
                await page.mouse.wheel(0, -3000)
                await asyncio.sleep(0.05)
        else:
            delta = y_px - _LAST_SCROLL_Y
            if delta != 0:
                await page.mouse.wheel(0, delta)
    _LAST_SCROLL_Y = max(0, y_px)


async def scan_grid(page, visit, max_steps=35):
    """Fast virtual-grid scanner: uses jqxGrid scrolloffset (or wheel delta) with 0.22s pauses."""
    fr = None
    for _ in range(80):  # poll every 0.4s (up to 32s)
        try:
            fr = await grid_frame(page)
            if fr and await fr.evaluate(GRID_JS):
                break
        except Exception:
            pass
        await asyncio.sleep(0.4)
    else:
        raise Exception("The Facility Parameters grid did not load.\n" + frames_report(page))

    content = await fr.query_selector("#contentfacilitytblcontainer")
    box = await content.bounding_box() if content else None

    # Jump straight to top (y = 0)
    await _scroll_grid_to(page, fr, box, 0)
    if box:
        await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        for _ in range(3):
            await page.mouse.wheel(0, -4000)
            await asyncio.sleep(0.05)
    await asyncio.sleep(0.25)

    seen, stale = set(), 0
    for step in range(max_steps):
        rows_data = await fr.evaluate(GRID_JS)
        for r in rows_data:
            if r.get("rowindex") is not None:
                LAST_GRID_ROW_INDEX[norm_name(r["name"])] = r["rowindex"]

        result = await visit(fr, rows_data)
        if result:
            return result

        names = {norm_name(r["name"]) for r in rows_data}
        stale = stale + 1 if names <= seen else 0
        seen |= names
        if stale >= 2:
            break

        # Advance ~500px per step
        await _scroll_grid_to(page, fr, box, (step + 1) * 500)
        await asyncio.sleep(0.22)
    return None


async def collect_grid_params(page, notify, well_name=""):
    """Read Measurement / Value / Unit / Date Time / Alarm Class of the target rows
    (uses HPUMP_GRID_PARAMS for HPUMP wells and ESP_GRID_PARAMS for ESP wells)."""
    bc = (await get_current_well_name(page)) or ""
    is_hpump = (
        "HPUMP" in bc.upper()
        or get_well_prefix(clean_well_name(well_name or bc)) == "HPUMP_"
    )
    target_params = HPUMP_GRID_PARAMS if is_hpump else ESP_GRID_PARAMS

    wanted = {norm_name(n): n for n in target_params}
    found = {}

    async def visit(fr, rows_data):
        for r in rows_data:
            key = norm_name(r["name"])
            if key in wanted and key not in found:
                found[key] = r
        return len(found) == len(wanted)

    await notify(
        f"🧾 Reading the Facility Parameters grid ({'HPUMP' if is_hpump else 'ESP'} parameters)..."
    )
    await scan_grid(page, visit)

    results = []
    for name in target_params:
        r = found.get(norm_name(name)) or {}
        results.append(
            {
                "param": name,
                "found": bool(r),
                "value": r.get("value", ""),
                "unit": r.get("unit", ""),
                "time": r.get("time", ""),
                "alarm": r.get("alarm", ""),
                "rowindex": r.get("rowindex"),
            }
        )
    await notify(f"🧾 Found {len(found)}/{len(results)} parameters")
    return results


async def _cb_checked(cb):
    try:
        return await cb.evaluate(
            "e => /checkbox-check-checked/i.test(e.innerHTML) || e.getAttribute('aria-checked') === 'true'"
        )
    except Exception:
        return False


async def capture_grid_view(well_name, page, notify, login_ui):
    """Open the well, go to Grid View > Facility Parameters and read the wanted rows."""
    await open_well(well_name, page, notify, login_ui)
    await ensure_tab_open(page, GRID_TAB, "Grid View", notify)
    await ensure_tab_open(page, FACILITY_TAB, "Facility Parameters", notify)
    await asyncio.sleep(0.8)
    return await collect_grid_params(page, notify, well_name=well_name)


def format_grid_message(well, results):
    lines = [f"<b>🧾 Facility Parameters — {html_lib.escape(well)}</b>", "Measurement → Value (Unit) | Date Time", ""]
    for i, r in enumerate(results, 1):
        name = html_lib.escape(r["param"])
        badge = html_lib.escape(format_alarm_badge(r.get("alarm", "")))
        if r["found"]:
            val = f"{r['value']} {r['unit'] if r['unit'] not in ('', '-') else ''}".strip()
            lines.append(f"{i}. <b>{name}{badge}</b>\n    {html_lib.escape(val)}  |  {html_lib.escape(r['time'])}")
        else:
            lines.append(f"{i}. <b>{name}</b>\n    ⚠️ not found in the grid")
    return "\n".join(lines)


# =====================================================================================
# Gemini analysis and report (with Excel data + multi-round model retry)
# =====================================================================================
EXCLUDED_EXTRAS_RE = re.compile(
    r"vib.*y|vy\b|y\s*axis|temp.*intake|intake.*temp|ti\b",
    re.I,
)


def _fast_gen_config(model_name: str, json_mode: bool = False):
    """Build a fast GenerateContentConfig with low/zero thinking overhead."""
    kwargs = {"temperature": 0.1}
    if json_mode:
        kwargs["response_mime_type"] = "application/json"

    try:
        if "pro" in model_name.lower() or "argon" in model_name.lower():
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=128)
        else:
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
    except Exception:
        pass
    return types.GenerateContentConfig(**kwargs)


def format_report_numbers(param_key: str, text: str) -> str:
    """Enforce strict decimal rounding rules on any numbers inside a report line."""
    if not text:
        return text

    text = re.sub(
        r"\b(\d+(?:,\d{3})*(?:\.\d+)?)(\s*Hz\b)",
        lambda m: f"{round(float(m.group(1).replace(',', ''))):.0f}{m.group(2)}",
        text,
        flags=re.I,
    )

    key_upper = (param_key or "").upper()
    is_whole_only = key_upper in ("PIP", "PD")

    def _replace_num(m):
        full = m.group(0)
        after = text[m.end() : m.end() + 5]
        if re.match(r"^\s*Hz\b", after, re.I):
            return full

        val = float(full.replace(",", ""))
        if is_whole_only:
            return f"{round(val):.0f}"
        else:
            rounded = round(val, 1)
            return f"{rounded:.0f}" if rounded.is_integer() else f"{rounded:.1f}"

    return re.sub(r"\b\d+(?:,\d{3})*\.\d+\b", _replace_num, text)


def build_prompt(
    well: str,
    period_label: str = "Last Day",
    remove_pip: bool = False,
    remove_pd: bool = False,
    excel_text: str = "",
) -> str:
    pip_instruction = (
        '- "PIP": Intentionally hidden/removed by the user; set "PIP" status to "not_visible" with empty text.'
        if remove_pip
        else '- "PIP"            = Excel column "Press-Pump Intake (Pi)[psi]" (or "Press-Suction[psi]" on HPUMP)'
    )
    pd_instruction = (
        '- "PD": Intentionally hidden/removed by the user; set "PD" status to "not_visible" with empty text.'
        if remove_pd
        else '- "PD"             = Excel column "Press-Pump Discharge[psi]"'
    )
    source_rule = (
        "CRITICAL INSTRUCTION: Base your entire observation, numbers, start/end values, ranges, spikes, and shutdowns "
        "STRICTLY on the provided EXCEL FILE DATA below (do NOT guess numbers from the chart image when Excel data is present). "
        "Use the chart image only to confirm which curves are visually displayed."
        if excel_text
        else "Analyze the attached ProductionLink chart image and describe what happened during the period shown."
    )
    excel_section = (
        f"\n\nEXPORTED EXCEL DATA FOR THIS VIEW (PRIMARY SOURCE OF TRUTH):\n{excel_text}\n"
        if excel_text
        else ""
    )
    return f"""You are an ESP (Electric Submersible Pump) surveillance engineer.
{source_rule}
Well: {well} | Period: {period_label}.

Return ONLY one JSON object (no markdown, no code fence) with exactly this structure:

{{
  "parameters": {{
    "PIP":       {{"status": "ok", "text": "Started at 423 Psi, spiked up to 583 Psi, then decreased to 399 Psi", "note": ""}},
    "PD":        {{"status": "ok", "text": "...", "note": ""}},
    "Motor Amp": {{"status": "ok", "text": "...", "note": ""}},
    "Tm":        {{"status": "ok", "text": "Started at 272.5 F, dropped to 265.6 F, peaked at 277.9 F, then settled at 271.6 F", "note": ""}}
  }},
  "extras": [
    {{"name": "Vibration (Vx)", "text": "Varied between 0.2 & 0.5 G"}}
  ]
}}

EXACT EXCEL COLUMN MAPPING (MANDATORY):
{pip_instruction}
{pd_instruction}
- "Motor Amp"      = Excel column "Pwr-Motor Amps Ph B[A]" (or "Pwr-Output Amps Ph B[A]")
- "Frequency (Hz)" = Excel column "Status-Hz[Hz]" (describe this inside the "Motor Amp" text!)
- "Tm"             = Excel column "Temp-Motor[degF]" (or HPUMP Motor Temp column)
- "Vibration (Vx)" = Excel column "Vib-Pump X axis[G]" (or "Vib-HPump[G]"; put this inside "extras" if present and non-empty)

STRICT EXCLUSIONS (DO NOT analyze or include these under any circumstances):
- NEVER include "Vibration (Vy)" or "Vib-Pump Y axis[G]".
- NEVER include "Temp-Pump Intake" or "Temp-Pump Intake[degF]".

NUMBER ROUNDING & PRECISION RULES (MANDATORY):
- "PIP" and "PD": NO fractions/decimals at all (round to whole integers, e.g. 423 Psi, 583 Psi, 399 Psi).
- "Frequency (Hz)": NO fractions/decimals at all (round to whole integers, e.g. 55 Hz — never 55.01 Hz).
- "Motor Amp", "Tm", and "Vibration (Vx)": AT MOST ONE decimal place (1 fraction digit, e.g. 26.7 A, 272.5 F, 0.3 G — round 0.265 G to 0.3 G).

STATUS RULES:
- "ok": the parameter has valid readings in the Excel data (and is not hidden). Fill "text" using the exact Excel values.
- "not_visible": the parameter was removed/hidden or has no data column. Leave "text" empty and explain in "note".
- "unreadable": values cannot be read reliably. Leave "text" empty and explain in "note".
- "zero": all values for this parameter in the Excel column are 0 for the WHOLE period (AllZero=True).
  Put a short description in "text", for example "Constant at 0 Psi".
- Never guess or invent numbers. Always use the First, Last, Min, Max, and time-series progression from the Excel file.

HOW TO WRITE "text" — COMPLETE YET BRIEF CHRONOLOGICAL PROGRESSION (MANDATORY):
- Mention ALL notable changes in chronological order (Start -> intermediate spikes/drops/fluctuations -> End) in one concise sentence without timestamps.
- Do NOT just write "Decreased from Start to End" if the parameter spiked, dropped, or fluctuated in between!
- Examples of good, complete yet brief descriptions:
  • If it spiked then decreased: "Started at 423 Psi, increased up to 583 Psi, then decreased to 399 Psi"
  • If it fluctuated and had a brief drop/spike: "Started at 26.7 A, dropped to 20.5 A & spiked to 34.2 A, then stabilized around 26.6 A while Frequency was constant at 55 Hz"
  • If it stayed within a narrow range with a brief peak: "Started at 272.5 F, varied between 265.6 & 277.9 F, and ended at 271.6 F"
  • If it only varied within a range: "Varied between 0.2 & 0.5 G (started at 0.3 G & ended at 0.3 G)"
- No parameter name at the start, no asterisks, no trailing period, units always included (Psi, A, F, G, Hz).
- Motor Amp must ALWAYS include Frequency from "Status-Hz[Hz]" (including any Hz changes, or "... while Frequency was constant at X Hz").
- If the Excel data shows the well shut down (Amps and Hz dropping to 0) or restarted during the period, mention it briefly inside the relevant texts.

"extras": include "Vibration (Vx)" (from "Vib-Pump X axis[G]" or "Vib-HPump[G]") here using the same style. Do not put the four main parameters or excluded parameters here.

Write in English.{excel_section}"""


def parse_json_loose(text: str) -> dict:
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (text or "").strip()).strip()
    try:
        return json.loads(text)
    except Exception:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


def clean_text(s) -> str:
    return str(s or "").replace("*", "").strip().rstrip(".").strip()


async def _call_gemini_fast(model: str, contents: list, json_mode: bool = False, timeout: float = GEMINI_MODEL_TIMEOUT_SEC):
    """Call a Gemini model with a strict timeout so it never hangs."""
    cfg = _fast_gen_config(model, json_mode=json_mode)
    try:
        return await asyncio.wait_for(
            ai_client.aio.models.generate_content(model=model, contents=contents, config=cfg),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        raise Exception(f"timed out after {timeout:.0f}s")
    except Exception as e:
        if "thinking" in str(e).lower() or "invalid" in str(e).lower():
            fallback_cfg = types.GenerateContentConfig(
                temperature=0.1,
                **({"response_mime_type": "application/json"} if json_mode else {}),
            )
            return await asyncio.wait_for(
                ai_client.aio.models.generate_content(model=model, contents=contents, config=fallback_cfg),
                timeout=timeout,
            )
        raise


def _ordered_models() -> list:
    """Return deduplicated list of primary + fallback Gemini models."""
    seen = set()
    models = []
    for m in [GEMINI_MODEL] + GEMINI_FALLBACKS:
        if m and m not in seen:
            seen.add(m)
            models.append(m)
    return models


async def analyze_with_ai(
    image_path,
    well,
    period_label="Last Day",
    remove_pip=False,
    remove_pd=False,
    excel_files=None,
    notify=None,
):
    """Ask the models in order; if ALL models fail, retry the full list again."""
    excel_text = extract_excel_text_for_ai(excel_files or [])
    with open(image_path, "rb") as f:
        img_bytes = f.read()

    contents = [
        types.Part.from_bytes(data=img_bytes, mime_type="image/png"),
        build_prompt(
            well,
            period_label=period_label,
            remove_pip=remove_pip,
            remove_pd=remove_pd,
            excel_text=excel_text,
        ),
    ]

    models = _ordered_models()
    errors = []

    for round_num in range(1, GEMINI_FULL_RETRY_ROUNDS + 1):
        if round_num > 1 and notify:
            await notify(f"🔁 All models failed on pass {round_num - 1}; retrying all models again (pass {round_num}/{GEMINI_FULL_RETRY_ROUNDS})...")
            await asyncio.sleep(3)

        for i, model in enumerate(models):
            try:
                if notify:
                    extra_tag = " + Excel sheet" if excel_text else ""
                    await notify(f"⚡ Analyzing chart{extra_tag} with {model} (pass {round_num}/{GEMINI_FULL_RETRY_ROUNDS})...")
                resp = await _call_gemini_fast(model, contents, json_mode=True, timeout=GEMINI_MODEL_TIMEOUT_SEC)
                if not resp.text:
                    raise Exception("empty response")
                data = parse_json_loose(resp.text)
                if not isinstance(data, dict) or "parameters" not in data:
                    raise Exception("unexpected JSON structure")
                return data
            except Exception as e:
                short = re.sub(r"\s+", " ", str(e))[:160]
                errors.append(f"[Pass {round_num}] {model}: {short}")
                if notify:
                    nxt = f" Trying {models[i + 1]}..." if i + 1 < len(models) else ""
                    await notify(f"⚠️ {model} failed ({short}).{nxt}")

    raise Exception("All Gemini models failed after retrying:\n" + "\n".join(errors))


async def refine_report_with_ai(
    image_path, well, period_label, current_report, user_instruction, excel_files=None, notify=None
):
    """Refine the existing WhatsApp report using the Excel data, chart image, and user's follow-up prompt."""
    excel_text = extract_excel_text_for_ai(excel_files or [])
    excel_section = (
        f"\n\nEXPORTED EXCEL DATA FOR THIS VIEW (PRIMARY SOURCE OF TRUTH):\n{excel_text}\n"
        if excel_text
        else ""
    )
    prompt = f"""You are an ESP (Electric Submersible Pump) surveillance engineer.
Here is the current well performance report for well {well}:

{current_report}

The user wants to edit/update this observation with the following instruction:
"{user_instruction}"

EXACT EXCEL COLUMN MAPPING:
- Pwr-Motor Amps Ph B[A] (or Pwr-Output Amps Ph B[A]) is for Motor Amp
- Status-Hz[Hz] is for Frequency (Hz)
- Press-Pump Intake (Pi)[psi] (or Press-Suction[psi]) is for PIP
- Press-Pump Discharge[psi] is for PD
- Temp-Motor[degF] is for Tm
- Vib-Pump X axis[G] (or Vib-HPump[G]) is for Vibration (Vx)

STRICT RULES:
1. Base all numerical readings strictly on the exported Excel data below (not visual guessing from the screenshot).
2. Never include "Vibration (Vy)" / "Vib-Pump Y axis" or "Temp-Pump Intake" unless explicitly requested.
3. Rounding rules:
   - PIP, PD, and Frequency (Hz): whole numbers only (NO decimals, e.g. 2864 Psi, 45 Hz).
   - Motor Amp, Tm, and Vibration (Vx): maximum 1 decimal place (e.g. 40.2 A, 324.5 F, 0.1 G).

Return ONLY the updated report in the exact same WhatsApp format (starting with *{well} | Well Performance Update ({period_label})* and using bullet points `- *Parameter*: ...`). Do not wrap it in markdown code fences or add extra commentary.{excel_section}"""

    with open(image_path, "rb") as f:
        contents = [types.Part.from_bytes(data=f.read(), mime_type="image/png"), prompt]

    models = _ordered_models()
    errors = []

    for round_num in range(1, GEMINI_FULL_RETRY_ROUNDS + 1):
        if round_num > 1 and notify:
            await notify(f"🔁 Retrying all Gemini models (pass {round_num}/{GEMINI_FULL_RETRY_ROUNDS})...")
            await asyncio.sleep(3)

        for i, model in enumerate(models):
            try:
                if notify:
                    await notify(f"⚡ Updating observation with {model} (pass {round_num}/{GEMINI_FULL_RETRY_ROUNDS})...")
                resp = await _call_gemini_fast(model, contents, json_mode=False, timeout=GEMINI_MODEL_TIMEOUT_SEC)
                if not resp.text:
                    raise Exception("empty response")
                out_lines = []
                for line in resp.text.strip().splitlines():
                    m = re.match(r"^(-\s*\*([^*]+)\*:\s*)(.+)$", line)
                    if m:
                        out_lines.append(f"{m.group(1)}{format_report_numbers(m.group(2), m.group(3))}")
                    else:
                        out_lines.append(line)
                return "\n".join(out_lines)
            except Exception as e:
                short = re.sub(r"\s+", " ", str(e))[:160]
                errors.append(f"[Pass {round_num}] {model}: {short}")
                if notify:
                    nxt = f" Trying {models[i + 1]}..." if i + 1 < len(models) else ""
                    await notify(f"⚠️ {model} failed ({short}).{nxt}")

    raise Exception("All Gemini models failed after retrying:\n" + "\n".join(errors))


def param_info(data, key):
    p = (data.get("parameters") or {}).get(key) or {}
    return str(p.get("status", "")).lower(), clean_text(p.get("text")), clean_text(p.get("note"))


ZERO_TEXT_RE = re.compile(
    r"\b(?:at|of|was|is|remained|stayed)\s+0(?:\.0+)?\s*(?:psi|a|f|hz|g)\b"
    r"|\bfrom\s+0(?:\.0+)?\s*\w*\s+to\s+0(?:\.0+)?\b",
    re.I,
)


def param_state(data, key):
    """'ok', 'zero' (flat at 0 for the whole period) or 'missing' (not visible / unreadable)."""
    status, text, _ = param_info(data, key)
    if status == "zero":
        return "zero"
    if status == "ok" and text:
        return "zero" if len(text) < 40 and ZERO_TEXT_RE.search(text) else "ok"
    return "missing"


def build_report(well, period_label, data, decisions):
    lines = [f"*{well} | Well Performance Update ({period_label})*", ""]
    for key in PARAM_ORDER:
        if decisions.get(key, (None, None))[0] == "remove":
            continue
        _, text, _ = param_info(data, key)
        text = format_report_numbers(key, text)
        state = param_state(data, key)
        if state == "ok":
            lines.append(f"- *{key}*: {text}")
            continue
        action, value = decisions.get(key, ("keep" if state == "zero" else "na", None))
        if action == "remove":
            continue
        if action == "manual" and value:
            lines.append(f"- *{key}*: {format_report_numbers(key, value)}")
        elif state == "zero":
            lines.append(f"- *{key}*: {text or 'Constant at 0'}")
        else:
            lines.append(f"- *{key}*: Not available")
    for extra in data.get("extras") or []:
        name, text = clean_text(extra.get("name")), clean_text(extra.get("text"))
        if name and text and not EXCLUDED_EXTRAS_RE.search(name):
            lines.append(f"- *{name}*: {format_report_numbers(name, text)}")
    return "\n".join(lines)


async def send_chart_and_excels(bot, chat_id, update_msg, image_path, excel_files, caption):
    """Send the clean chart screenshot (no pinpoints), the pinpointed chart screenshot,
    and any exported Excel files to the Telegram chat."""
    clean_path = get_clean_chart_path(image_path)
    if os.path.exists(clean_path):
        with open(clean_path, "rb") as clean_photo:
            if update_msg:
                await update_msg.reply_photo(
                    photo=clean_photo, caption=f"{caption} — Clean (No Pinpoints)"
                )
            else:
                await bot.send_photo(
                    chat_id, photo=clean_photo, caption=f"{caption} — Clean (No Pinpoints)"
                )

    if os.path.exists(image_path):
        with open(image_path, "rb") as photo:
            if update_msg:
                await update_msg.reply_photo(photo=photo, caption=f"{caption} — With Pinpoints")
            else:
                await bot.send_photo(chat_id, photo=photo, caption=f"{caption} — With Pinpoints")

    for xl_path in excel_files or []:
        if os.path.exists(xl_path):
            try:
                with open(xl_path, "rb") as doc:
                    await bot.send_document(
                        chat_id,
                        document=doc,
                        filename=os.path.basename(xl_path),
                        caption=f"📄 Exported data sheet: {os.path.basename(xl_path)}",
                    )
            except Exception:
                pass


async def resolve_decisions(
    bot,
    chat_id,
    well,
    period_label,
    data,
    image_path,
    excel_files=None,
    export_dir=None,
    page=None,
    period=None,
    remove_pip=False,
    remove_pd=False,
    update_msg=None,
    notify=None,
    login_ui=None,
):
    """Ask what to do with each parameter that is missing or 0 all along.
    Automatically excludes PIP and/or PD if the user chose to remove them."""
    def _init_decisions():
        d = {}
        if remove_pip:
            d["PIP"] = ("remove", None)
        if remove_pd:
            d["PD"] = ("remove", None)
        return d

    decisions = _init_decisions()
    extra_wait = 0
    excel_files = excel_files or []

    while True:
        pending = [k for k in PARAM_ORDER if param_state(data, k) != "ok" and k not in decisions]
        if not pending:
            return data, decisions, well, period_label, excel_files

        key = pending[0]
        status, ptext, note = param_info(data, key)
        details = f"\nDetails: {note}" if note else ""
        if param_state(data, key) == "zero":
            text = (
                f"⚠️ {key} ({PARAM_FULL[key]}) is 0 along the whole period.\n"
                f"It would appear in the report as:\n- *{key}*: {ptext or 'Constant at 0'}{details}\n\nShould I keep it?"
            )
            first = [("✅ Keep it in the report", "keep"), ("🚫 Remove it from the report", "rm")]
        else:
            reason = "is not on the chart" if status == "not_visible" else "could not be read reliably"
            text = f"⚠️ {key} ({PARAM_FULL[key]}) {reason}.{details}\n\nWhat should I do?"
            first = [("🚫 Remove it from the report", "rm"), ("📝 Show it as 'Not available'", "na")]

        extra_options = [
            ("✍️ I will type it myself", "man"),
            ("🔄 Re-analyze the chart", "re"),
        ]
        if page is not None and period is not None:
            extra_options.append(("🔃 Reload chart & resend screenshot (+5s wait)", "reload"))

        action = await ask_choice(bot, chat_id, text, first + extra_options)

        if action == "keep":
            decisions[key] = ("keep", None)
        elif action == "rm":
            decisions[key] = ("remove", None)
        elif action == "na":
            decisions[key] = ("na", None)
        elif action == "man":
            typed = clean_text(
                await ask_text(
                    bot,
                    chat_id,
                    f"✍️ Send the text for {key}, for example:\nDecreased from 2164 Psi to 1105 Psi\n\n(or send 'skip' to remove it)",
                    r"(?s)^.+$",
                )
            )
            decisions[key] = ("remove", None) if typed.lower() in ("", "skip", "remove") else ("manual", typed)
        elif action == "reload":
            extra_wait += 5
            try:
                well, period_label, excel_files = await capture_chart_advanced(
                    well,
                    page,
                    notify,
                    image_path,
                    login_ui or LoginUI(bot, chat_id),
                    period,
                    remove_pip=remove_pip,
                    remove_pd=remove_pd,
                    extra_wait=extra_wait,
                    export_dir=export_dir,
                )
                await send_chart_and_excels(
                    bot,
                    chat_id,
                    update_msg,
                    image_path,
                    excel_files,
                    caption=f"📊 Reloaded chart (+{extra_wait}s wait) for well: {well} ({period_label})",
                )
                data = await analyze_with_ai(
                    image_path,
                    well,
                    period_label=period_label,
                    remove_pip=remove_pip,
                    remove_pd=remove_pd,
                    excel_files=excel_files,
                    notify=notify,
                )
                decisions = _init_decisions()
            except SessionEndedException:
                raise
            except Exception as e:
                await bot.send_message(chat_id, f"❌ Reload & re-analysis failed:\n{str(e)[:1500]}")
        else:  # re-analyze
            try:
                data = await analyze_with_ai(
                    image_path,
                    well,
                    period_label=period_label,
                    remove_pip=remove_pip,
                    remove_pd=remove_pd,
                    excel_files=excel_files,
                    notify=notify,
                )
                decisions = _init_decisions()
            except SessionEndedException:
                raise
            except Exception as e:
                await bot.send_message(chat_id, f"❌ Re-analysis failed:\n{str(e)[:1500]}")
                decisions[key] = ("remove", None) if param_state(data, key) == "zero" else ("na", None)


# =====================================================================================
# Grid View actions: single-select mark, Demand Scan, Edit Alarm Settings
# =====================================================================================
LOADING_DIALOG_SEL = (
    'div[aria-describedby="prodml_loading_dialog"], '
    '#prodml_loading_dialog, '
    '#appplication_wait_dialog_notification'
)


async def is_loading_dialog_visible(page):
    """Return True if the 'Fetching data. Please wait...' loading dialog is currently visible in any frame."""
    for fr in page.frames:
        try:
            for el in await fr.query_selector_all(LOADING_DIALOG_SEL):
                if await el.is_visible():
                    return True
        except Exception:
            pass
    return False


async def wait_loading_dialog_gone(page, notify, appear_timeout=6, disappear_timeout=120):
    """Wait for #prodml_loading_dialog ('Fetching data. Please wait...') to appear and then disappear."""
    appeared = False
    for _ in range(int(appear_timeout * 2)):
        if await is_loading_dialog_visible(page):
            appeared = True
            await notify("⏳ Loading dialog appeared ('Fetching data. Please wait...'), waiting for it to finish...")
            break
        await asyncio.sleep(0.5)

    for _ in range(int(disappear_timeout)):
        if not await is_loading_dialog_visible(page):
            if appeared:
                await notify("✅ Loading dialog finished.")
            return
        await asyncio.sleep(1)

    await notify("⚠️ Loading dialog wait timed out; continuing...")


async def reset_and_mark_single_param(page, target_name, notify, well_name="", login_ui=None):
    """Bulletproof single-parameter selector for virtualized jqxGrid (handles duplicate alarm rows & duplicate row IDs):
    1. Confirms via breadcrumb that we are still on `well_name` (re-opens well if needed).
    2. Tags each rendered row with a unique `data-bot-uid` (since jqxGrid can duplicate row.id).
    3. Scrolls in controlled steps using jqxGrid scrolloffset.
    4. Ticks ONLY the first visible instance of `target_name` and unchecks any duplicate row or other parameter.
    5. Confirms `target_name` is checked and no other parameter is checked."""
    want_key = norm_name(target_name)

    INSPECT_VIEW_JS = """(wantKey) => {
        const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
        const container = document.querySelector('#contentfacilitytblcontainer') || document.body;
        const cRect = container.getBoundingClientRect();

        const rows = [...document.querySelectorAll('div[role="row"][id^="row"][id$="facilitytblcontainer"]')];
        const checkedNames = [];
        let targetInfo = null;

        rows.forEach((row, idx) => {
            const uid = String(idx);
            row.setAttribute('data-bot-uid', uid);

            const lab = row.querySelector('div[columnindex="3"] label');
            if (!lab) return;
            const rawName = (lab.getAttribute('actualtagname') || lab.innerText || '').trim();
            const key = norm(rawName);
            const cb = row.querySelector('div[columnindex="1"] .jqx-checkbox');
            if (!cb) return;

            const isChecked = /checkbox-check-checked/i.test(cb.innerHTML) || cb.getAttribute('aria-checked') === 'true';
            if (isChecked) {
                checkedNames.push({ name: rawName, key: key, uid: uid, rowId: row.id });
            }

            if (key === wantKey) {
                const rRect = row.getBoundingClientRect();
                const relTop = rRect.top - cRect.top;
                const relBottom = rRect.bottom - cRect.top;
                const inSafeView = (
                    rRect.height > 0 &&
                    relTop >= 25 &&
                    relBottom <= (cRect.height - 15)
                );
                // Prefer the instance that is already inside the safe view (or the first one found)
                if (!targetInfo || (!targetInfo.inSafeView && inSafeView)) {
                    targetInfo = {
                        uid: uid,
                        rowId: row.id,
                        name: rawName,
                        key: key,
                        checked: isChecked,
                        relTop: relTop,
                        containerHeight: cRect.height,
                        inSafeView: inSafeView,
                    };
                }
            }
        });
        return { checkedNames, targetInfo };
    }"""

    async def _ensure_correct_well():
        """Verify the breadcrumb still matches `well_name`; if not, re-open the well and Grid View."""
        if not well_name:
            return
        cleaned = clean_well_name(well_name)
        expected = f"{get_well_prefix(cleaned)}{cleaned}"
        current = await get_current_well_name(page)
        if not current or current.strip().upper() != expected.strip().upper():
            await notify(f"⚠️ Breadcrumb showed '{current}' instead of '{expected}'. Re-selecting well...")
            await open_well(well_name, page, notify, login_ui)
            await ensure_tab_open(page, GRID_TAB, "Grid View", notify)
            await asyncio.sleep(2.0)

    async def _toggle_row_checkbox_by_uid(fr, uid: str, want_key_check: str, desired_checked: bool):
        """Click a checkbox inside iframe `fr` using its unique `data-bot-uid` attribute."""
        row_el = await fr.query_selector(f'div[role="row"][data-bot-uid="{uid}"]')
        if not row_el:
            return False

        lab = await row_el.query_selector('div[columnindex="3"] label')
        if not lab:
            return False
        actual_key = norm_name((await lab.get_attribute("actualtagname")) or (await lab.inner_text()))
        if want_key_check and actual_key != want_key_check:
            return False

        cb = await row_el.query_selector('div[columnindex="1"] .jqx-checkbox')
        if not cb:
            return False

        currently_checked = await _cb_checked(cb)
        if currently_checked == desired_checked:
            return True

        # 1. Primary: Playwright native ElementHandle.click()
        try:
            await cb.click(timeout=3000, force=True)
            await asyncio.sleep(0.45)
        except Exception:
            pass

        if (await _cb_checked(cb)) == desired_checked:
            return True

        # 2. Secondary: jqxCheckbox API + mouse event dispatch
        await cb.evaluate(
            """(el, want) => {
                try {
                    const jq = window.$ || window.jQuery;
                    if (jq) {
                        jq(el).jqxCheckbox(want ? 'check' : 'uncheck');
                    }
                } catch (e) {}
                const target = el.querySelector('.jqx-checkbox-default') || el;
                for (const evType of ['pointerdown', 'mousedown', 'mouseup', 'click']) {
                    target.dispatchEvent(new MouseEvent(evType, { bubbles: true, cancelable: true, view: window }));
                }
            }""",
            desired_checked,
        )
        await asyncio.sleep(0.45)
        return (await _cb_checked(cb)) == desired_checked

    async def _uncheck_wrong_visible_rows(fr, keep_uid=None):
        """Uncheck any visible row whose key != want_key, OR duplicate rows of want_key if keep_uid is specified."""
        view = await fr.evaluate(INSPECT_VIEW_JS, want_key)
        for item in view.get("checkedNames") or []:
            if item["key"] != want_key:
                await _toggle_row_checkbox_by_uid(fr, item["uid"], item["key"], desired_checked=False)
                await notify(f"🧹 Unchecked other parameter: {item['name']}")
                await asyncio.sleep(0.25)
            elif keep_uid is not None and item["uid"] != keep_uid:
                # If a duplicate row of the SAME parameter is also checked, try unchecking the duplicate
                await _toggle_row_checkbox_by_uid(fr, item["uid"], item["key"], desired_checked=False)
                await asyncio.sleep(0.25)

    async def _attempt_select(sweep_uncheck_all=False):
        await _ensure_correct_well()

        await notify(f"⏳ Waiting 3s before selecting '{target_name}'...")
        await asyncio.sleep(3.0)

        fr = await grid_frame(page)
        if not fr:
            for _ in range(20):
                fr = await grid_frame(page)
                if fr:
                    break
                await asyncio.sleep(0.5)
        if not fr:
            raise Exception("Facility Parameters grid frame not found.")

        content = await fr.query_selector("#contentfacilitytblcontainer")
        box = await content.bounding_box() if content else None

        if sweep_uncheck_all:
            await _scroll_grid_to(page, fr, box, 0)
            await asyncio.sleep(0.35)
            for s in range(25):
                view_s = await fr.evaluate(INSPECT_VIEW_JS, want_key)
                for item in view_s.get("checkedNames") or []:
                    await _toggle_row_checkbox_by_uid(fr, item["uid"], item["key"], desired_checked=False)
                await _scroll_grid_to(page, fr, box, (s + 1) * 450)
                await asyncio.sleep(0.2)
                after_s = await fr.evaluate(INSPECT_VIEW_JS, want_key)
                if s > 3 and after_s == view_s:
                    break

        await _scroll_grid_to(page, fr, box, 0)
        await asyncio.sleep(0.4)

        current_scroll_y = 0
        for step in range(45):
            await _uncheck_wrong_visible_rows(fr)

            view = await fr.evaluate(INSPECT_VIEW_JS, want_key)
            t_info = view.get("targetInfo")

            if t_info:
                if not t_info["inSafeView"]:
                    desired_rel_top = 110
                    delta = t_info["relTop"] - desired_rel_top
                    current_scroll_y = max(0, int(current_scroll_y + delta))
                    await _scroll_grid_to(page, fr, box, current_scroll_y)
                    await asyncio.sleep(0.5)
                    view = await fr.evaluate(INSPECT_VIEW_JS, want_key)
                    t_info = view.get("targetInfo")

                if t_info:
                    await _toggle_row_checkbox_by_uid(fr, t_info["uid"], want_key, desired_checked=True)
                    await asyncio.sleep(0.4)

                    # Uncheck any other parameter (and any duplicate row if they aren't linked)
                    await _uncheck_wrong_visible_rows(fr, keep_uid=t_info["uid"])

                    final_view = await fr.evaluate(INSPECT_VIEW_JS, want_key)
                    final_target = final_view.get("targetInfo")
                    checked_list = final_view.get("checkedNames") or []

                    # Succeed as long as target_name is checked and EVERY checked row is target_name!
                    only_target_checked = (
                        final_target is not None
                        and final_target["checked"]
                        and len(checked_list) >= 1
                        and all(c["key"] == want_key for c in checked_list)
                    )
                    if only_target_checked:
                        await notify(
                            f"✅ Double-checked: '{final_target['name']}' is confirmed marked (and centered on screen)."
                        )
                        return "marked"
                    else:
                        checked_str = ", ".join(c["name"] for c in checked_list) or "none"
                        await notify(
                            f"⚠️ Double-check mismatch: expected '{target_name}', but checked=[{checked_str}]. Retrying..."
                        )
                        return "mismatch"

            current_scroll_y += 220
            await _scroll_grid_to(page, fr, box, current_scroll_y)
            await asyncio.sleep(0.28)

        return "not found"

    for attempt in range(1, 3):
        try:
            status = await _attempt_select(sweep_uncheck_all=(attempt > 1))
            if status == "marked":
                return status
            await notify(f"⚠️ Selection attempt {attempt}/2 returned '{status}'. Retrying...")
        except Exception as e:
            await notify(f"⚠️ Error on selection attempt {attempt}/2 ({str(e)[:120]}). Retrying...")

    raise Exception(f"Could not verify that '{target_name}' was accurately marked after 2 full attempts.")

async def run_demand_scan(bot, chat_id, well, page, notify, debug_path):
    """Click Demand Scan -> click Ok if confirmation appears, or skip if loading bar appears directly ->
    wait for loading bar to disappear -> send screenshot."""
    await notify("📡 Clicking Demand Scan...")
    _, btn = await find_in_frames(page, 'a[title="Demand Scan"], a[onclick*="demandScan"]', timeout=15)
    if not btn:
        raise Exception("Demand Scan button (onclick='demandScan()') was not found.")
    await click(btn)
    await asyncio.sleep(1.5)

    await notify("🆗 Checking for Demand Scan Confirmation or Loading bar...")
    ok_clicked = False
    loading_seen = False

    for _ in range(24):
        if await is_loading_dialog_visible(page):
            loading_seen = True
            await notify("⏳ Loading bar detected directly (confirmation dialog skipped).")
            break

        for fr in page.frames:
            try:
                dlg = await fr.query_selector("#demandScanConfirmationDlg")
                if dlg and await dlg.is_visible():
                    ok_btn = await fr.query_selector(
                        'div[aria-describedby="demandScanConfirmationDlg"] .ui-dialog-buttonset button:has-text("Ok")'
                    )
                    if not ok_btn:
                        for b in await fr.query_selector_all(".ui-dialog-buttonset button"):
                            if (await b.inner_text()).strip().lower() == "ok":
                                ok_btn = b
                                break
                    if ok_btn:
                        await click(ok_btn)
                        ok_clicked = True
                        break
            except Exception:
                pass
        if ok_clicked:
            await notify("✅ Confirmed 'Ok'. Waiting for data scan to complete...")
            break
        await asyncio.sleep(0.5)

    if not ok_clicked and not loading_seen:
        await notify("ℹ️ No 'Ok' dialog appeared; waiting to ensure any scan loading finishes...")

    await wait_loading_dialog_gone(page, notify, appear_timeout=8, disappear_timeout=180)
    await asyncio.sleep(3)

    shot = debug_path.replace("debug_error", "demand_scan")
    try:
        fr = await grid_frame(page)
        content = await fr.query_selector("#contentfacilitytblcontainer") if fr else None
        if content:
            await content.screenshot(path=shot)
        else:
            await page.screenshot(path=shot)
        with open(shot, "rb") as ph:
            await bot.send_photo(chat_id, ph, caption=f"📡 Demand Scan completed — {well}")
    finally:
        if os.path.exists(shot):
            os.remove(shot)


async def run_edit_alarm_settings(bot, chat_id, well, param_name, page, notify, debug_path):
    """Click Edit Alarm Settings -> screenshot popup -> ask which Threshold Settings to update ->
    type new values -> send preview screenshot for approval -> Save or Close (Optimized for speed)."""
    await notify(f"🚨 Opening Edit Alarm Settings for {param_name}...")
    _, edit_btn = await find_in_frames(
        page, '#exceptionSettingAnchor, a[title="Edit Alarm Settings"], a[onclick*="setExceptionSettingsParameters"]', timeout=15
    )
    if not edit_btn:
        raise Exception("Edit Alarm Settings button (#exceptionSettingAnchor) was not found.")
    await click(edit_btn)
    await asyncio.sleep(1.0)

    _, dlg_el = await find_in_frames(
        page, 'div[aria-describedby="prodExceptionSettingsDiv"], #prodExceptionSettingsDiv', timeout=20, need_size=True
    )
    if not dlg_el:
        raise Exception("Alarm Settings popup (#prodExceptionSettingsDiv) did not appear.")

    alarm_frame = None
    for _ in range(40):
        for fr in page.frames:
            if "alarmSettings.do" in (fr.url or "") or fr.name == "prodExceptionSettingsFrame":
                try:
                    if await fr.query_selector("#setAlarmSettingsButton, #closeAlarmSettingsButton"):
                        alarm_frame = fr
                        break
                except Exception:
                    pass
            try:
                if await fr.query_selector("#setAlarmSettingsButton, #closeAlarmSettingsButton"):
                    alarm_frame = fr
                    break
            except Exception:
                pass
        if alarm_frame:
            break
        await asyncio.sleep(0.3)

    if not alarm_frame:
        raise Exception("Could not locate the inner Alarm Settings iframe (#prodExceptionSettingsFrame).")

    await asyncio.sleep(0.5)

    async def send_popup_screenshot(caption):
        shot = debug_path.replace("debug_error", "alarm_settings")
        try:
            await dlg_el.screenshot(path=shot)
            with open(shot, "rb") as ph:
                await bot.send_photo(chat_id, ph, caption=caption)
        finally:
            if os.path.exists(shot):
                os.remove(shot)

    await send_popup_screenshot(f"🚨 Alarm Settings — {param_name} ({well})")

    fields = await alarm_frame.evaluate("""() => {
        const inputs = [...document.querySelectorAll('input[type="text"], input[type="number"], input:not([type])')];
        const out = [];
        inputs.forEach((inp, idx) => {
            const r = inp.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0 || inp.disabled || inp.readOnly) return;
            inp.setAttribute('data-bot-input-idx', String(idx));

            let label = '';
            const tr = inp.closest('tr');
            if (tr) {
                const cells = [...tr.querySelectorAll('td, th')];
                const myCell = inp.closest('td, th');
                const myIdx = cells.indexOf(myCell);
                if (myIdx > 0) {
                    label = (cells[myIdx - 1].innerText || '').replace(/\\s+/g, ' ').trim();
                }
                if (!label) {
                    label = cells.map(c => (c.innerText || '').replace(/\\s+/g, ' ').trim()).filter(Boolean)[0] || '';
                }
            }
            if (!label) {
                label = inp.name || inp.id || inp.title || `Threshold #${out.length + 1}`;
            }
            out.push({
                idx: idx,
                label: label.replace(/:$/, '').trim(),
                id: inp.id || inp.name || '',
                value: inp.value || ''
            });
        });
        return out;
    }""")

    if not fields:
        await bot.send_message(chat_id, "⚠️ No editable threshold inputs were found inside Alarm Settings.")
        return

    while True:
        rows = [
            [(f"✏️ {f['label']} (current: {f['value'] or 'empty'})", ("edit", i))]
            for i, f in enumerate(fields)
        ]
        rows.append([("✅ Done editing — Preview & Save", ("done", None)), ("❌ Cancel & Close", ("cancel", None))])

        (action, idx), msg = await ask_grid(
            bot,
            chat_id,
            f"🚨 Which Threshold Setting do you want to update for {param_name}?\n"
            "Tap a threshold to enter its new value, then press 'Done editing':",
            rows,
        )

        if action == "cancel":
            await msg.edit_text("❌ Closing Alarm Settings without saving...")
            close_btn = await alarm_frame.query_selector(
                'input#closeAlarmSettingsButton, input[onclick*="closeExceptionSettingsDiv"]'
            )
            if close_btn:
                await click(close_btn)
            return

        if action == "done":
            await msg.edit_text("📸 Capturing updated Alarm Settings for your approval...")
            break

        f = fields[idx]
        await msg.edit_text(f"✏️ Updating: {f['label']} (current: {f['value'] or 'empty'})")
        new_val = (
            await ask_text(
                bot,
                chat_id,
                f"✍️ Send the new value for '{f['label']}' (or send 'clear' to leave it empty, or 'cancel'):",
                r"^.*$",
            )
        ).strip()

        if new_val.lower() == "clear":
            new_val = ""

        inp_el = await alarm_frame.query_selector(f'input[data-bot-input-idx="{f["idx"]}"]')
        if not inp_el:
            raise Exception(f"Input for '{f['label']}' was lost.")

        await inp_el.evaluate("e => { e.click(); e.focus(); e.value = ''; }")
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await asyncio.sleep(0.1)
        if new_val:
            await page.keyboard.type(new_val, delay=15)
        await inp_el.evaluate(
            "e => { e.dispatchEvent(new Event('input', {bubbles:true})); e.dispatchEvent(new Event('change', {bubbles:true})); }"
        )
        await asyncio.sleep(0.15)

        f["value"] = await inp_el.input_value()
        await notify(f"✏️ Set '{f['label']}' → '{f['value']}'")

    await send_popup_screenshot(f"🔍 Preview of updated Alarm Settings — {param_name}\nPlease approve to Save:")

    approve = await ask_choice(
        bot,
        chat_id,
        "Do you approve saving these Alarm Settings?",
        [
            ("💾 Yes, Save changes", True),
            ("❌ No, Close without saving", False),
        ],
    )

    if approve:
        await notify("💾 Clicking Save (#setAlarmSettingsButton)...")
        save_btn = await alarm_frame.query_selector(
            'input#setAlarmSettingsButton, input[onclick*="saveOrUpdateAlarmSettings"]'
        )
        if not save_btn:
            raise Exception("Save button (#setAlarmSettingsButton) was not found.")
        await click(save_btn)
        await asyncio.sleep(1.0)
        await wait_loading_dialog_gone(page, notify, appear_timeout=1.5, disappear_timeout=60)
        await bot.send_message(chat_id, f"✅ Alarm Settings saved for {param_name}.")
    else:
        await notify("❎ Clicking Close (#closeAlarmSettingsButton)...")
        close_btn = await alarm_frame.query_selector(
            'input#closeAlarmSettingsButton, input[onclick*="closeExceptionSettingsDiv"]'
        )
        if not close_btn:
            raise Exception("Close button (#closeAlarmSettingsButton) was not found.")
        await click(close_btn)
        await asyncio.sleep(0.5)
        await bot.send_message(chat_id, f"❎ Alarm Settings closed without saving for {param_name}.")


# =====================================================================================
# Telegram: browser session and request handling
# =====================================================================================
@asynccontextmanager
async def browser_page(debug_path):
    """A Chromium page (re-using the saved session, with downloads enabled). Saves the session on success
    and an error screenshot on failure. Only one browser runs at a time (BROWSER_LOCK)."""
    async with BROWSER_LOCK, async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                f"--window-size={VIEWPORT_W},{VIEWPORT_H}",
            ],
        )
        ctx_kwargs = dict(
            viewport={"width": VIEWPORT_W, "height": VIEWPORT_H},
            device_scale_factor=2,
            user_agent=USER_AGENT,
            accept_downloads=True,
            timezone_id=CHART_TZ,
        )
        if os.path.exists(STATE_FILE):
            ctx_kwargs["storage_state"] = STATE_FILE
        ctx = await browser.new_context(**ctx_kwargs)
        page = await ctx.new_page()
        try:
            yield page
            try:
                await ctx.storage_state(path=STATE_FILE)
            except Exception:
                pass
        except SessionEndedException:
            try:
                await ctx.storage_state(path=STATE_FILE)
            except Exception:
                pass
            raise
        except Exception:
            try:
                await page.screenshot(path=debug_path)
            except Exception:
                pass
            try:   # keep the login even when a later step failed, so a retry does not log in again
                if await logged_in(page):
                    await ctx.storage_state(path=STATE_FILE)
            except Exception:
                pass
            raise
        finally:
            await browser.close()


async def run_grid_flow(bot, chat_id, well, notify, debug_path):
    """Open Facility Parameters, send values, and loop allowing the user to select a parameter,
    perform Demand Scan or Edit Alarm Settings, view updated values, and repeat until End Session."""
    login_ui = LoginUI(bot, chat_id)
    async with browser_page(debug_path) as page:
        results = await capture_grid_view(well, page, notify, login_ui)
        await bot.send_message(chat_id, format_grid_message(well, results), parse_mode="HTML")

        while True:
            available_items = [r for r in results if r["found"]]
            if not available_items:
                await notify("✅ Done")
                return

            chosen_param = await pick_single_param_to_mark(bot, chat_id, available_items)
            if not chosen_param:
                await notify("✅ Done")
                return

            status = await reset_and_mark_single_param(
                page, chosen_param, notify, well_name=well, login_ui=login_ui
            )
            await bot.send_message(chat_id, f"☑️ Parameter marked: {chosen_param} ({status})")

            try:
                shot = debug_path.replace("debug_error", "grid")
                content = await (await grid_frame(page)).query_selector("#contentfacilitytblcontainer")
                await content.screenshot(path=shot)
                with open(shot, "rb") as ph:
                    await bot.send_photo(chat_id, ph, caption=f"🧾 Grid with '{chosen_param}' marked")
                os.remove(shot)
            except Exception:
                pass

            action = await ask_choice(
                bot,
                chat_id,
                f"What would you like to do with '{chosen_param}'?",
                [
                    ("📡 Demand Scan", "demand_scan"),
                    ("🚨 Edit Alarm Settings", "alarm_settings"),
                    ("🔁 Pick another parameter", "another"),
                ],
            )

            if action == "another":
                continue
            elif action == "demand_scan":
                await run_demand_scan(bot, chat_id, well, page, notify, debug_path)
            elif action == "alarm_settings":
                await run_edit_alarm_settings(bot, chat_id, well, chosen_param, page, notify, debug_path)
                await asyncio.sleep(1.0)
                await wait_loading_dialog_gone(page, notify, appear_timeout=1.5, disappear_timeout=45)

            results = await collect_grid_params(page, notify, well_name=well)
            await bot.send_message(chat_id, format_grid_message(well, results), parse_mode="HTML")


async def run_trends_flow(
    bot, chat_id, well, update_msg, notify, path, debug_path, export_dir, include_observation=True
):
    """Open Trends chart, verify well via breadcrumb, read the true well name from the chart header,
    optionally remove PIP/PD, and either send Screenshot Only or Screenshot + Excel + Gemini Observation."""
    period = await pick_period(bot, chat_id, well)
    remove_pip, remove_pd = await ask_curves_to_remove(bot, chat_id, well)
    extra_wait = 0
    login_ui = LoginUI(bot, chat_id)

    async with browser_page(debug_path) as page:
        chart_well, period_label, excel_files = await capture_chart_advanced(
            well,
            page,
            notify,
            path,
            login_ui,
            period,
            remove_pip=remove_pip,
            remove_pd=remove_pd,
            extra_wait=extra_wait,
            export_dir=export_dir if include_observation else None,
        )

        while True:
            await send_chart_and_excels(
                bot,
                chat_id,
                update_msg,
                path,
                excel_files if include_observation else [],
                caption=f"📊 Chart for well: {chart_well} ({period_label})",
            )

            report_text = None
            if include_observation:
                data = await analyze_with_ai(
                    path,
                    chart_well,
                    period_label=period_label,
                    remove_pip=remove_pip,
                    remove_pd=remove_pd,
                    excel_files=excel_files,
                    notify=notify,
                )
                data, decisions, chart_well, period_label, excel_files = await resolve_decisions(
                    bot,
                    chat_id,
                    chart_well,
                    period_label,
                    data,
                    path,
                    excel_files=excel_files,
                    export_dir=export_dir,
                    page=page,
                    period=period,
                    remove_pip=remove_pip,
                    remove_pd=remove_pd,
                    update_msg=update_msg,
                    notify=notify,
                    login_ui=login_ui,
                )
                report_text = build_report(chart_well, period_label, data, decisions)
                await bot.send_message(chat_id, report_text)
                await notify("✅ Analysis ready")
            else:
                await notify("✅ Chart screenshot sent (screenshot-only mode)")

            # Post-chart / post-report options loop
            while True:
                pip_toggle_label = (
                    "📈 Restore PIP on chart" if remove_pip else "🚫 Remove PIP from chart"
                )
                pd_toggle_label = (
                    "📈 Restore PD on chart" if remove_pd else "🚫 Remove PD from chart"
                )
                menu_options = [
                    ("🔃 Reload chart & resend screenshot (+5s wait)", "reload_chart"),
                    ("🗓 Edit chart period", "edit_period"),
                    (pip_toggle_label, "toggle_pip"),
                    (pd_toggle_label, "toggle_pd"),
                ]
                if include_observation:
                    menu_options.append(("💬 Edit observation with Gemini", "edit_gemini"))
                else:
                    menu_options.append(("📝 Generate observation for this chart (Excel + AI)", "gen_obs"))

                next_action = await ask_choice(
                    bot,
                    chat_id,
                    f"What would you like to do next for {chart_well}?",
                    menu_options,
                )

                if next_action == "gen_obs":
                    include_observation = True
                    try:
                        shutil.rmtree(export_dir, ignore_errors=True)
                        excel_files = await export_and_download_chart_excel(page, notify, export_dir)
                        for xl_path in excel_files or []:
                            if os.path.exists(xl_path):
                                with open(xl_path, "rb") as doc:
                                    await bot.send_document(
                                        chat_id,
                                        document=doc,
                                        filename=os.path.basename(xl_path),
                                        caption=f"📄 Exported data sheet: {os.path.basename(xl_path)}",
                                    )
                    except Exception as e:
                        await notify(f"⚠️ Could not export Excel sheet: {str(e)[:200]} (analyzing screenshot)")
                        excel_files = []

                    data = await analyze_with_ai(
                        path,
                        chart_well,
                        period_label=period_label,
                        remove_pip=remove_pip,
                        remove_pd=remove_pd,
                        excel_files=excel_files,
                        notify=notify,
                    )
                    data, decisions, chart_well, period_label, excel_files = await resolve_decisions(
                        bot,
                        chat_id,
                        chart_well,
                        period_label,
                        data,
                        path,
                        excel_files=excel_files,
                        export_dir=export_dir,
                        page=page,
                        period=period,
                        remove_pip=remove_pip,
                        remove_pd=remove_pd,
                        update_msg=update_msg,
                        notify=notify,
                        login_ui=login_ui,
                    )
                    report_text = build_report(chart_well, period_label, data, decisions)
                    await bot.send_message(chat_id, report_text)
                    await notify("✅ Analysis ready")
                    continue

                if next_action == "edit_gemini":
                    followup = await ask_text(
                        bot,
                        chat_id,
                        "✍️ Send your follow-up instructions for Gemini to update the observation\n"
                        "(e.g. 'Mention that the well shut down at 14:00' or 'Update PIP to 1500 Psi'):",
                        r"(?s)^.+$",
                    )
                    report_text = await refine_report_with_ai(
                        path,
                        chart_well,
                        period_label,
                        report_text,
                        followup,
                        excel_files=excel_files,
                        notify=notify,
                    )
                    await bot.send_message(chat_id, report_text)
                    await notify("✅ Observation updated")
                    continue

                if next_action == "toggle_pip":
                    remove_pip = not remove_pip
                    chart_well, period_label, excel_files = await capture_chart_advanced(
                        well,
                        page,
                        notify,
                        path,
                        login_ui,
                        period,
                        remove_pip=remove_pip,
                        remove_pd=remove_pd,
                        extra_wait=extra_wait,
                        export_dir=export_dir if include_observation else None,
                    )
                    break

                if next_action == "toggle_pd":
                    remove_pd = not remove_pd
                    chart_well, period_label, excel_files = await capture_chart_advanced(
                        well,
                        page,
                        notify,
                        path,
                        login_ui,
                        period,
                        remove_pip=remove_pip,
                        remove_pd=remove_pd,
                        extra_wait=extra_wait,
                        export_dir=export_dir if include_observation else None,
                    )
                    break

                if next_action == "reload_chart":
                    extra_wait += 5
                    chart_well, period_label, excel_files = await capture_chart_advanced(
                        well,
                        page,
                        notify,
                        path,
                        login_ui,
                        period,
                        remove_pip=remove_pip,
                        remove_pd=remove_pd,
                        extra_wait=extra_wait,
                        export_dir=export_dir if include_observation else None,
                    )
                    break

                if next_action == "edit_period":
                    extra_wait = 0
                    period = await pick_period(bot, chat_id, chart_well)
                    remove_pip, remove_pd = await ask_curves_to_remove(bot, chat_id, chart_well)
                    chart_well, period_label, excel_files = await capture_chart_advanced(
                        well,
                        page,
                        notify,
                        path,
                        login_ui,
                        period,
                        remove_pip=remove_pip,
                        remove_pd=remove_pd,
                        extra_wait=0,
                        export_dir=export_dir if include_observation else None,
                    )
                    break


async def handle_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    bot = context.bot

    waiter = TEXT_WAITERS.get(chat_id)
    if waiter:
        fut, rx, delete = waiter
        txt = (update.message.text or "").strip()
        if txt.lower() in ("stop", "end", "end session"):
            if not fut.done():
                fut.set_exception(SessionEndedException("Session ended by user."))
        elif txt.lower() == "cancel":
            if not fut.done():
                fut.set_exception(Exception("Cancelled by you."))
        elif rx.match(txt):
            if not fut.done():
                fut.set_result(txt)
            if delete:
                try:
                    await update.message.delete()
                except Exception:
                    pass
        else:
            await update.message.reply_text("That is not the format I am waiting for (or send 'cancel' / 'stop').")
        return

    well = update.message.text.strip()
    steps = [f"⏳ Processing well: {well}"]
    status = await update.message.reply_text("\n".join(steps))
    if BROWSER_LOCK.locked():
        steps.append("⏳ Another job (e.g. the Khalda export) is using the browser; yours starts when it finishes.")
        try:
            await status.edit_text("\n".join(steps))
        except Exception:
            pass

    async def notify(text):
        steps.append(text)
        try:
            await status.edit_text("\n".join(steps)[-3500:])
        except Exception:
            pass

    token = str(next(_req_counter))
    path = f"{re.sub(r'[^A-Za-z0-9_-]', '_', well)}_{token}.png"
    debug_path = f"debug_error_{token}.png"
    export_dir = f"export_{token}"

    try:
        view_choice = await pick_view(bot, chat_id, well)
        if view_choice == "grid":
            await run_grid_flow(bot, chat_id, well, notify, debug_path)
        else:
            include_obs = (view_choice == "trends_obs")
            await run_trends_flow(
                bot,
                chat_id,
                well,
                update.message,
                notify,
                path,
                debug_path,
                export_dir,
                include_observation=include_obs,
            )

        await notify("✅ Done")

    except SessionEndedException:
        await notify("🛑 Session stopped by user.")

    except Exception as e:
        await notify(f"❌ Error:\n{str(e)[:2500]}")
        if os.path.exists(debug_path):
            with open(debug_path, "rb") as debug_img:
                await update.message.reply_photo(photo=debug_img, caption="📸 Screenshot at the moment of the error")

    finally:
        for f in (path, get_clean_chart_path(path), debug_path):
            if os.path.exists(f):
                os.remove(f)
        if os.path.exists(export_dir):
            shutil.rmtree(export_dir, ignore_errors=True)
        try:
            await bot.send_message(chat_id, f"🛑 Session ended for well: {well}.")
        except Exception:
            pass


# =====================================================================================
# Lightweight Health-Check Server for Render (keeps the Free Web Service alive)
# =====================================================================================
class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"ESP Well Monitor Bot is alive and running!")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        pass  # silence HTTP ping logs


def start_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    print(f"🌐 Health-check server listening on port {port}")
    server.serve_forever()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()

    import sys
    from monitor import scheduler as khalda_monitor
    khalda_monitor.setup(sys.modules[__name__])

    async def _post_init(application):
        application.create_task(khalda_monitor.loop(application))

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).concurrent_updates(True).post_init(_post_init).build()
    for _h in khalda_monitor.monitor_handlers():
        app.add_handler(_h)

    async def _on_error(update, context):
        from telegram.error import NetworkError, TimedOut
        if isinstance(context.error, (NetworkError, TimedOut)):
            print(f"⚠️ Telegram network hiccup (will retry on the next message): {context.error}")
        else:
            import traceback as _tb
            print("".join(_tb.format_exception(context.error)))
    app.add_error_handler(_on_error)
    app.add_handler(CallbackQueryHandler(on_choice, pattern=r"^c\|"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_request))
    print("✅ Bot is online and running...")
    app.run_polling(drop_pending_updates=False)
