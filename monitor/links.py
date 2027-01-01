"""Telegram commands for the default user (/account), the mailbox link (/email) and the SCADA sheet (/sheet), and the
sheet check that runs with every report.

/account works in every chat. /email and /sheet only answer in the monitor's own chat (MONITOR_CHAT_ID).
"""
import asyncio
import html
import os
import tempfile

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler, CommandHandler

from . import beacon, gmailbox, inbox, mailbox, scada, sheetcheck, sheetpic, state

SHOWN, ROOM = 12, 3400    # recommendations, and characters, in one Telegram message (Telegram allows 4096)
ASKED = 4                 # questions sent by themselves after one report; the others wait for the next one, or /sheet
_linking = False
_writing = asyncio.Lock()


def _mine(update):
    from . import scheduler
    return scheduler._allowed(update)


def auto_code_for(chat_id, email):
    """True when the login code may be taken from the mailbox: switched on, the owner's chat, the owner's account."""
    from . import scheduler
    user = mailbox.linked()
    return bool(user and state.load()["auto_code"] and scheduler.CHAT_ID is not None and chat_id == scheduler.CHAT_ID
                and email.strip().lower() == user.lower())


def owner_account(chat_id, emails):
    """The owner's own user, for the first login in the monitor's chat: the linked mailbox, else who gets the reports."""
    from . import mailer, scheduler
    if scheduler.CHAT_ID is None or chat_id != scheduler.CHAT_ID:
        return ""
    known = [mailbox.linked().lower()] + [x.lower() for x in mailer.recipients()]
    return next((e.lower() for k in known if k for e in emails if e.lower() == k), "")


async def _edit(q, text, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:                    # the text did not change, or the message is too old
        pass


# ----------------------------------------------------------------------------------- /account
def _account_view(chat_id):
    from . import scheduler
    accounts = scheduler.B.load_accounts()
    saved = state.load()["accounts"].get(str(chat_id), "").lower()
    kb = [[InlineKeyboardButton(("✅ " if a["email"].lower() == saved else "") + (a.get("name") or a["email"]), callback_data=f"a|{i}")]
          for i, a in enumerate(accounts)]
    if saved != "ask":
        kb.append([InlineKeyboardButton("❓ Ask me at every login", callback_data="a|ask")])
    return ("<b>👤 Default ProductionLink user for this chat</b>\nUsed without asking at the next login. "
            "The user you choose at a login is kept automatically."), InlineKeyboardMarkup(kb)


async def cmd_account(update, context):
    text, kb = _account_view(update.effective_chat.id)
    await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


async def on_account(update, context):
    from . import scheduler
    q, chat = update.callback_query, str(update.effective_chat.id)
    pick, st = q.data.split("|")[1], state.load()
    if pick == "ask":
        st["accounts"][chat] = "ask"
    else:
        accounts = scheduler.B.load_accounts()
        if int(pick) >= len(accounts):
            await q.answer("The list of users changed, send /account again")
            return
        st["accounts"][chat] = accounts[int(pick)]["email"]
    state.save(st)
    await q.answer("Saved")
    await _edit(q, *_account_view(chat))


# ----------------------------------------------------------------------------------- /email
def _beacon_src():
    """The BEACON-email source in use: the bot's Gmail, else the Power Automate sheet, else (None, '')."""
    if gmailbox.configured():
        return gmailbox, "Gmail"
    if inbox.configured():
        return inbox, "Power Automate sheet"
    return None, ""


def _inbox_view():
    """BEACON emails copied to the bot's Gmail or the Power Automate sheet. Reads them, so it runs in a thread."""
    src, kind = _beacon_src()
    try:
        mails, bad = src.beacon_mails()
        last = f"The newest is from {mails[-1]['time'][:16].replace('T', ' ')} UTC: {html.escape(mails[-1]['subject'][:100])}" if mails else \
            "None yet: they come in when the flow has copied the first email."
        text = f"✅ Connected. Emails of the last 30 days: {len(mails)}. {last}" + (f"\n⚠️ {bad} without a readable time." if bad else "")
    except Exception as e:
        text = f"❌ {html.escape(str(e)[:300])}"
    return (f"<b>📧 BEACON emails ({kind})</b>\n" + text + "\n\nLogin codes do not come this way: "
            "I ask for them here."), None


def _email_view():
    if _beacon_src()[0] and not mailbox.configured():
        return _inbox_view()
    if not mailbox.configured():
        return ("<b>📧 Mailbox link</b>\nNot set up yet. For the BEACON emails the secret BEACON_GMAIL (Gmail route) or "
                "BEACON_SHEET_ID (Power Automate sheet) is missing; for a direct mailbox link MS_CLIENT_ID and MS_TENANT_ID. "
                "The steps are in docs/MONITOR_SETUP.md."), None
    user, st = mailbox.linked(), state.load()
    if not user:
        return ("<b>📧 Mailbox link</b>\nNot linked. You sign in on Microsoft's own page; I never see your password. "
                "The link lets me <b>read</b> the mailbox. I use it only for the ProductionLink login code and the "
                "emails with BEACON. I cannot send or delete anything."), InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🔗 Link my mailbox", callback_data="l|link")]])
    on = st["auto_code"]
    return (f"<b>📧 Mailbox link</b>\nLinked: {html.escape(user)}\nAutomatic login code: <b>{'on' if on else 'off'}</b>\n\n"
            "When it is on, I read the ProductionLink code from this mailbox by myself. This works only in this chat and "
            "only for this user. I tell you each time."), InlineKeyboardMarkup([
                [InlineKeyboardButton("🔑 Turn automatic code " + ("off" if on else "on"), callback_data="l|auto")],
                [InlineKeyboardButton("✂️ Remove the link", callback_data="l|unlink")]])


async def cmd_email(update, context):
    if _mine(update):
        text, kb = await asyncio.to_thread(_email_view)
        await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


async def _link(bot, chat_id):
    global _linking
    if _linking:
        await bot.send_message(chat_id, "A sign-in is already waiting for you above.")
        return
    _linking = True
    try:
        d = await asyncio.to_thread(mailbox.start_link)
        await bot.send_message(chat_id, f"1. Open {html.escape(d['verification_uri'])}\n2. Type this code: <code>{html.escape(d['user_code'])}</code>\n"
                               "3. Sign in with your work email and accept.\n\nI am waiting (about 15 minutes).", parse_mode="HTML")
        await asyncio.to_thread(mailbox.finish_link, d)
        text, kb = _email_view()
        await bot.send_message(chat_id, "✅ Done.\n\n" + text, reply_markup=kb, parse_mode="HTML")
    except Exception as e:
        await bot.send_message(chat_id, f"❌ The mailbox was not linked: {str(e)[:400]}")
    finally:
        _linking = False


# ----------------------------------------------------------------------------------- the check itself
def _checklist(rows, pl_wells, mail_count, facts, points=None):
    """What this check really looked at (shown ticked in the email); a comparison that did not happen is left out.
    mail_count: number of BEACON emails read, or None if they were not checked this run."""
    home = scada._tab_for("KHALDA PETROLEUM COMPANY", rows)
    out = [f"Loaded the SCADA sheet — {len(rows)} module rows"
           + (f" — {sum(r['tab'] == home for r in rows)} of them in the {home} tab" if home else "")]
    if pl_wells and home:
        out.append(f"Compared well names and Online/Inactive status with ProductionLink — {len(pl_wells)} wells")
    if mail_count is not None:
        out.append("Read the BEACON emails of the last 30 days — " + (f"{mail_count} found" if mail_count else "none found"))
    asked = len({scada.well_key(f["well"]) for f in facts})
    if asked:
        out.append(f"Compared the sheet with what those emails ask for — {asked} wells — "
                   "Status, Modem SN, SIM, sensor, drive, RTU, IP (where given)")
    if points is not None:
        out.append("Looked at every column of every tab — " + ", ".join(sheetcheck.columns(rows)) + f" — {points} point(s) to look at")
    return out


def _check(pl_wells, pl_before):
    """(recommendations, notes, checks, points of the all-column check). Runs in a thread; only reads."""
    tabs = scada.load_tabs()
    rows, notes, facts, unclear = scada.read_tabs(tabs), [], [], []
    if not rows:
        raise scada.SheetError("no tab with the columns Well and Modem SN was found")
    user = mailbox.linked()
    src, _kind = _beacon_src()
    mail_count = None                             # None = the BEACON emails were not checked this run
    if src:                                       # BEACON emails copied by Power Automate (to the bot's Gmail or a sheet)
        from . import mailer
        try:
            mails, bad = src.beacon_mails()
            own = {a.split("@")[-1].lower() for a in mailer.recipients()} - {"gmail.com"}
            facts, unclear = beacon.read_mails(mails, *own)
            mail_count = len(mails)
            if mails and not any(m["sender"].lower().split("@")[-1] in own for m in mails):
                notes.append("No request from your team is among the BEACON emails yet, only other emails.")
            if bad:
                notes.append(f"{bad} BEACON email(s) had no readable time and were left out.")
        except Exception as e:
            notes.append(f"The BEACON emails were not checked: {str(e)[:200]}")
    elif user:
        try:
            mails = mailbox.beacon_mails()
            facts, unclear = beacon.read_mails(mails, user.split("@")[-1])
            mail_count = len(mails)
        except Exception as e:
            notes.append(f"The BEACON emails were not checked: {str(e)[:200]}")
    else:
        notes.append("The BEACON emails were not checked: the mailbox is not linked and there is no Beacon inbox sheet (send /email to the bot).")
    recs = scada.recommend(rows, pl_wells, facts, unclear, pl_before, ignored=_decided())
    try:
        points = sheetcheck.inspect(rows, tabs)
    except Exception as e:                            # an extra: the comparison above must still arrive
        points = None
        notes.append(f"The columns were not checked: {str(e)[:150]}")
    return recs, notes, _checklist(rows, pl_wells, mail_count, facts, None if points is None else len(points)), points or []


async def refresh(pl_wells=None):
    """Compare again and remember the result. Returns (recommendations without the ignored ones, notes, checks)."""
    st = state.load()
    wells = st["pl_wells"] if pl_wells is None else list(pl_wells)
    before = st["pl_prev"] if pl_wells is None else st["pl_wells"] or None
    recs, notes, checks, points = await asyncio.to_thread(_check, wells, before)
    st = state.load()
    hidden = sum(x["id"] in st["sheet_ignored"] for x in recs)
    if hidden:
        notes = notes + [f"{hidden} change(s) you chose to ignore are not shown."]
    recs = [{**x, "new": x["id"] not in st["sheet_seen"]} for x in recs if x["id"] not in _decided()]
    st["sheet_recs"], st["sheet_points"] = recs, points
    if pl_wells is not None:
        st["pl_prev"], st["pl_wells"] = before, wells
    state.save(st)
    return recs, notes, checks


async def check_for_report(r, wells, notify):
    """Fills r["sheet"] and r["sheet_notes"]; returns the recommendations that were never announced."""
    if not scada.configured():
        return []
    await notify("📋 Checking the SCADA sheet...")
    r["sheet"], r["sheet_notes"], r["sheet_checks"] = await refresh(wells)
    st = state.load()
    r["sheet_points"] = [{**x, "new": x["id"] not in st["sheet_points_seen"]} for x in st["sheet_points"]]
    return [x for x in r["sheet"] if x["new"]]


async def announce(bot, chat_id, fresh):
    """After a report: one Telegram message with the new changes, and one for each new question. Never breaks a run."""
    st = state.load()                                 # the report with these points is out
    st["sheet_points_seen"] = [x["id"] for x in st["sheet_points"]]
    state.save(st)
    plain, asks = [x for x in fresh if not x.get("choices")], [x for x in fresh if x.get("choices")]

    def told(recs):
        st = state.load()
        st["sheet_seen"] = list(dict.fromkeys(st["sheet_seen"] + [x["id"] for x in recs]))[-500:]
        state.save(st)
    try:
        if plain:
            await _picture(bot, chat_id, plain)
            text, kb = _sheet_view(plain, "new")
            await bot.send_message(chat_id, text, reply_markup=kb, parse_mode="HTML")
            told(plain)
        for x in asks[:ASKED]:
            await _ask(bot, chat_id, x)
            told([x])
        if len(asks) > ASKED:
            await bot.send_message(chat_id, f"❓ {len(asks) - ASKED} more question(s) about the sheet: send /sheet to see them.")
    except Exception as e:
        print(f"⚠️ SCADA sheet message failed: {e}")


# ----------------------------------------------------------------------------------- /sheet
def _change_lines(x):
    """'Status: Inactive → Online', one line per cell, grouped by row when several rows change."""
    all_, out, where = scada.changes(x), [], None
    many = len({c["where"] for c in all_}) > 1
    for c in all_:
        if many and c["where"] != where:
            where = c["where"]
            out.append(f"   <i>{html.escape(where)}</i>")
        old = "" if c["old"] == "new row" else html.escape(c["old"][:120]) + " → "
        out.append(f"   • {html.escape(c['col'])}: {old}<b>{html.escape(c['new'][:200])}</b>")
    return out


def _proof(x):
    """Why, what the email said, what BEACON added and the comment in the sheet: one line each."""
    out = [f"<i>Why: {html.escape(x['why'][:160])}</i>"]
    if x.get("quote"):
        out.append(f"<i>The email says: “{html.escape(x['quote'])}”</i>")
    if x["state"]:
        out.append(f"<i>{html.escape(x['state'][:1].upper() + x['state'][1:])}</i>")
    if x.get("remark"):
        out.append(f"⚠️ <i>BEACON wrote: “{html.escape(x['remark'])}”</i>")
    return out + [f"💬 <i>Comment in the sheet, {html.escape(c)}</i>" for c in x.get("comments") or []]


def _sheet_view(recs, word="", note=""):
    """Changes with an Apply button. Questions are only counted here: each one opens as its own message."""
    plain, asks = [x for x in recs if not x.get("choices")], [x for x in recs if x.get("choices")]
    kb, parts = [], []
    if not recs:
        parts.append("<b>📋 SCADA sheet</b>\n✅ No changes to recommend.")
    if plain:
        lines = []
        for i, x in enumerate(plain[:SHOWN], 1):          # the whole text: nobody should approve what they cannot see
            head, todo = scada.told(x)
            line = "\n".join([f"<b>{i}. {html.escape(head)}</b>"] + [f"   • {html.escape(t)}" for t in todo] + _change_lines(x) + [""] + _proof(x))
            if lines and sum(map(len, lines)) + len(line) > ROOM:
                break
            lines.append(line)
            row = [InlineKeyboardButton(f"✅ Apply {i}", callback_data=f"l|do|{x['id']}")] if x["sets"] or x["append"] else []
            kb.append(row + [InlineKeyboardButton(f"🚫 Ignore {i}", callback_data=f"l|no|{x['id']}")])
        more = f"\n\n…and {len(plain) - len(lines)} more: decide these first, then send /sheet." if len(plain) > len(lines) else ""
        parts.append(f"<b>📋 SCADA sheet: {len(plain)} {word + ' ' if word else ''}recommended change(s)</b>\n\n" + "\n\n➖➖➖➖➖\n\n".join(lines) + more)
    if asks:
        parts.append(f"<b>❓ {len(asks)} question(s) need your choice</b>")
        for x in asks[:SHOWN]:
            kb.append([InlineKeyboardButton("❓ " + scada.told(x)[0][:55], callback_data=f"l|ask|{x['id']}")])
    points = len(state.load()["sheet_points"])
    kb.append([InlineKeyboardButton("🔄 Compare again", callback_data="l|again")]
              + ([InlineKeyboardButton(f"🔎 Points to look at ({points})", callback_data="l|points")] if points else []))
    return "\n\n".join(parts) + (f"\n\n{html.escape(note)}" if note else ""), InlineKeyboardMarkup(kb)


def _question_view(x):
    """One question: what is going on, then each answer with exactly what it writes."""
    head, more = scada.told(x)
    lines = ["<b>❓ SCADA sheet: please choose</b>", "", f"<b>{html.escape(head)}</b>"] + [f"   • {html.escape(t)}" for t in more] + [""] + _proof(x) + [""]
    kb = []
    for letter, c in zip("ABCDEFGH", x["choices"]):
        lines += [f"<b>{letter}.</b> {html.escape(c['label'])}"] + _change_lines(c) + [""]
        kb.append([InlineKeyboardButton(f"{letter}. {c['label']}"[:60], callback_data=f"l|q|{x['id']}|{c['id']}")])
    if sum(map(len, lines)) > ROOM:                    # very long: the answers must be complete, the proof may be short
        lines = [y for y in lines if not y.startswith(("<i>The email says", "💬"))]
    letter = "ABCDEFGH"[len(x["choices"])]
    lines.append(f"<b>{letter}.</b> None of these: leave the sheet as it is, and do not ask again")
    kb.append([InlineKeyboardButton(f"{letter}. Leave the sheet as it is", callback_data=f"l|q|{x['id']}|{scada.LEAVE}")])
    return "\n".join(lines), InlineKeyboardMarkup(kb)


async def _picture(bot, chat_id, recs):
    """The sheet rows these are about, as a picture. Only an extra: a problem here stops nothing."""
    fd, path = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    try:
        if await asyncio.to_thread(sheetpic.try_draw, recs, path):
            with open(path, "rb") as f:
                await bot.send_photo(chat_id, f, caption="📋 The rows in the sheet now")
    except Exception as e:
        print(f"⚠️ sheet picture not sent: {e}")
    finally:
        os.remove(path)


async def _ask(bot, chat_id, x):
    await _picture(bot, chat_id, [x])
    text, kb = _question_view(x)
    await bot.send_message(chat_id, text, reply_markup=kb, parse_mode="HTML")


def _points_text(points):
    """The result of the all-column check, cut into messages."""
    out, text, tab = [], "<b>🔎 Points to look at in the sheet</b>", None
    for p in points:
        here, _, row = p["where"].rpartition(" row ")
        line = ("\n\n<b>" + html.escape(here) + "</b>" if here != tab else "") + \
            f"\n• Row {row}, {html.escape(p['well'] or 'no well')} — {html.escape(p['col'])}: {html.escape(p['now'] or 'empty')}\n   {html.escape(p['problem'])}"
        if len(text) + len(line) > ROOM:
            out.append(text)
            text = ""
        text, tab = (text + line).lstrip("\n"), here
    return out + [text]


async def cmd_sheet(update, context):
    if not _mine(update):
        return
    if not scada.configured():
        await update.message.reply_text("The SCADA sheet is not set up yet: the secrets GOOGLE_SA_JSON and SCADA_SHEET_ID "
                                        "are missing. The steps are in docs/MONITOR_SETUP.md.")
        return
    text, kb = _sheet_view(state.load()["sheet_recs"])
    await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


def _decided():
    """Ids not to show again: ignored ones, and questions about an email that were answered."""
    st = state.load()
    return st["sheet_ignored"] + st["sheet_answered"]


def _settle(rec, wrote=None, ignore=False):
    """Forget a decided recommendation. After a write, also every other one about the same rows: they were made for the old
    values. The next comparison brings back what is still needed."""
    rows = set() if ignore else {(w.get("tab"), w.get("row")) for w in (wrote or {}).get("writes") or [wrote or {}] if w.get("tab")}
    st = state.load()
    st["sheet_recs"] = [x for x in st["sheet_recs"] if x["id"] != rec["id"] and not (
        rows & {(r["tab"], r["row"]) for r in x.get("rows") or []})]
    if ignore:
        st["sheet_ignored"] = (st["sheet_ignored"] + [rec["id"]])[-500:]
    elif rec.get("once"):
        st["sheet_answered"] = (st["sheet_answered"] + [rec["id"]])[-500:]
    state.save(st)


async def on_link(update, context):
    q = update.callback_query
    if not _mine(update):
        await q.answer()
        return
    parts, chat = q.data.split("|"), update.effective_chat.id
    act = parts[1]
    if act == "link":
        await q.answer()
        await _link(context.bot, chat)
    elif act in ("auto", "unlink"):
        if act == "unlink":
            mailbox.unlink()
        elif mailbox.linked():
            st = state.load()
            st["auto_code"] = not st["auto_code"]
            state.save(st)
        await q.answer("Saved")
        await _edit(q, *_email_view())
    elif act == "again":
        await q.answer("Comparing, this takes a moment")
        try:
            recs, notes, _ = await refresh()
            await _edit(q, *_sheet_view(recs, note="\n\n".join(notes)))
        except Exception as e:
            await context.bot.send_message(chat, f"❌ The sheet could not be compared: {str(e)[:300]}")
    elif act == "points":
        await q.answer()
        for part in _points_text(state.load()["sheet_points"]):
            await context.bot.send_message(chat, part, parse_mode="HTML")
    elif act == "ask":
        rec = next((x for x in state.load()["sheet_recs"] if x["id"] == parts[2] and x.get("choices")), None)
        await q.answer("" if rec else "Already done, or no longer needed")
        if rec:
            await _ask(context.bot, chat, rec)
    elif act == "q":
        async with _writing:
            rec = next((x for x in state.load()["sheet_recs"] if x["id"] == parts[2]), None)
            pick = next((c for c in (rec or {}).get("choices") or [] if c["id"] == parts[3]), None)
            if rec is None or not pick and parts[3] != scada.LEAVE:
                await q.answer("The sheet or the answers changed since. Send /sheet to see it again", show_alert=True)
                return
            head = f"<b>❓ {html.escape(scada.told(rec)[0])}</b>\n\n"
            if not pick:
                await q.answer("Left as it is")
                _settle(rec, ignore=True)
                await _edit(q, head + "👌 You chose: leave the sheet as it is. Nothing was written, and I will not ask this again.")
                return
            await q.answer("Writing...")
            letter = "ABCDEFGH"[rec["choices"].index(pick)]
            try:
                await asyncio.to_thread(scada.apply, rec, None, pick)
            except Exception as e:
                await context.bot.send_message(chat, f"❌ Not written: {str(e)[:300]}")
                return
            _settle(rec, pick)
            await _edit(q, head + f"✅ You chose <b>{letter}</b>: {html.escape(pick['label'])}\n\nWritten to the sheet:\n" + "\n".join(_change_lines(pick)))
    elif act in ("do", "no"):
        async with _writing:                          # a double press must not write twice
            rec = next((x for x in state.load()["sheet_recs"] if x["id"] == parts[2]), None)
            if rec is None:
                await q.answer("Already done, or no longer needed")
                return
            await q.answer("Writing..." if act == "do" else "Ignored")
            if act == "do":
                try:
                    done = await asyncio.to_thread(scada.apply, rec)
                except Exception as e:
                    await context.bot.send_message(chat, f"❌ Not written: {str(e)[:300]}")
                    return
                await context.bot.send_message(chat, f"✅ Written to the sheet. {done}")
            _settle(rec, rec, ignore=act == "no")
            await _edit(q, *_sheet_view(state.load()["sheet_recs"]))


def handlers():
    return [CommandHandler("account", cmd_account), CommandHandler("email", cmd_email), CommandHandler("sheet", cmd_sheet),
            CallbackQueryHandler(on_account, pattern=r"^a\|"), CallbackQueryHandler(on_link, pattern=r"^l\|")]
