"""Telegram commands for the default user (/account), the mailbox link (/email) and the SCADA sheet (/sheet), and the
sheet check that runs with every report.

/account works in every chat. /email and /sheet only answer in the monitor's own chat (MONITOR_CHAT_ID).
"""
import asyncio
import html

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler, CommandHandler

from . import beacon, gmailbox, inbox, mailbox, scada, state

SHOWN, ROOM = 12, 3400    # recommendations, and characters, in one Telegram message (Telegram allows 4096)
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
def _checklist(rows, pl_wells, mail_count, facts):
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
    return out


def _check(pl_wells, pl_before):
    """(recommendations, notes, checks). Runs in a thread; only reads."""
    rows, notes, facts, unclear = scada.read_tabs(scada.load_tabs()), [], [], []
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
    recs = scada.recommend(rows, pl_wells, facts, unclear, pl_before)
    return recs, notes, _checklist(rows, pl_wells, mail_count, facts)


async def refresh(pl_wells=None):
    """Compare again and remember the result. Returns (recommendations without the ignored ones, notes, checks)."""
    st = state.load()
    wells = st["pl_wells"] if pl_wells is None else list(pl_wells)
    before = st["pl_prev"] if pl_wells is None else st["pl_wells"] or None
    recs, notes, checks = await asyncio.to_thread(_check, wells, before)
    st = state.load()
    hidden = sum(x["id"] in st["sheet_ignored"] for x in recs)
    if hidden:
        notes = notes + [f"{hidden} change(s) you chose to ignore are not shown."]
    recs = [{**x, "new": x["id"] not in st["sheet_seen"]} for x in recs if x["id"] not in st["sheet_ignored"]]
    st["sheet_recs"] = recs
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
    return [x for x in r["sheet"] if x["new"]]


async def announce(bot, chat_id, fresh):
    """One Telegram message when there is something new to decide. Never breaks a run."""
    if not fresh:
        return
    try:
        text, kb = _sheet_view(fresh, "new")
        await bot.send_message(chat_id, text, reply_markup=kb, parse_mode="HTML")
        st = state.load()
        st["sheet_seen"] = list(dict.fromkeys(st["sheet_seen"] + [x["id"] for x in fresh]))[-500:]
        state.save(st)
    except Exception as e:
        print(f"⚠️ SCADA sheet message failed: {e}")


# ----------------------------------------------------------------------------------- /sheet
def _sheet_view(recs, word="", note=""):
    if not recs:
        text, kb = "<b>📋 SCADA sheet</b>\n✅ No changes to recommend.", []
    else:
        lines, kb = [], []
        for i, x in enumerate(recs[:SHOWN], 1):           # the whole text: nobody should approve what they cannot see
            head, *todo = [html.escape(t) for t in scada.steps(x["text"])]
            line = "\n".join([f"<b>{i}. {head}</b>"] + [f"   • {t}" for t in todo] + ["", f"<i>Why: {html.escape(x['why'][:120])}</i>"]
                             + ([f"<i>{html.escape(x['state'][:1].upper() + x['state'][1:])}</i>"] if x["state"] else []))
            if lines and sum(map(len, lines)) + len(line) > ROOM:
                break
            lines.append(line)
            row = [InlineKeyboardButton(f"✅ Apply {i}", callback_data=f"l|do|{x['id']}")] if x["sets"] or x["append"] else []
            kb.append(row + [InlineKeyboardButton(f"🚫 Ignore {i}", callback_data=f"l|no|{x['id']}")])
        more = f"\n\n…and {len(recs) - len(lines)} more: decide these first, then send /sheet." if len(recs) > len(lines) else ""
        text = f"<b>📋 SCADA sheet: {len(recs)} {word + ' ' if word else ''}recommended change(s)</b>\n\n" + "\n\n➖➖➖➖➖\n\n".join(lines) + more
    kb.append([InlineKeyboardButton("🔄 Compare again", callback_data="l|again")])
    return text + (f"\n\n{html.escape(note)}" if note else ""), InlineKeyboardMarkup(kb)


async def cmd_sheet(update, context):
    if not _mine(update):
        return
    if not scada.configured():
        await update.message.reply_text("The SCADA sheet is not set up yet: the secrets GOOGLE_SA_JSON and SCADA_SHEET_ID "
                                        "are missing. The steps are in docs/MONITOR_SETUP.md.")
        return
    text, kb = _sheet_view(state.load()["sheet_recs"])
    await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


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
            st = state.load()
            st["sheet_recs"] = [x for x in st["sheet_recs"] if x["id"] != rec["id"]]
            if act == "no":
                st["sheet_ignored"] = (st["sheet_ignored"] + [rec["id"]])[-500:]
            state.save(st)
            await _edit(q, *_sheet_view(st["sheet_recs"]))


def handlers():
    return [CommandHandler("account", cmd_account), CommandHandler("email", cmd_email), CommandHandler("sheet", cmd_sheet),
            CallbackQueryHandler(on_account, pattern=r"^a\|"), CallbackQueryHandler(on_link, pattern=r"^l\|")]
