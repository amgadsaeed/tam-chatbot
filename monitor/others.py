"""The second email: one table per company for the wells of every company except Khalda.

Runs after the Khalda report has gone out. Each company is exported from ProductionLink on a fresh page, so that a
well request from Telegram can use the browser in between. A company that fails is named in the email; nothing here
can delay or break the Khalda report.
"""
import asyncio
import html
import os
import shutil
import time
import zipfile

import pandas as pd

from . import analyze as A
from . import export_flow, mailer, report, state

MAX_MINUTES = int(os.environ.get("MONITOR_OTHERS_MAX_MIN", "60"))     # for all companies together
COMPANY_MINUTES = 15                                                  # for one company
FILE_WAIT = 8 * 60                                                    # for ProductionLink to build one file
MARGIN = 10                                                           # stay clear of the next Khalda run
BOT_LIFE = 325                                                        # GitHub stops the bot after this many minutes
BORN = time.monotonic()                                               # when this bot started
MIN_LEFT = 5                                                          # do not start a company with less time than this
STALE = pd.Timedelta(hours=2)
PART = pd.Timedelta(minutes=30)

# column title, unit, readings to take it from (first one that has values), decimals
COLUMNS = [("Hz", "Hz", ("Hz",), 1), ("Amps", "A", ("Motor Amps", "Output Amps"), 1), ("PIP", "psi", ("PIP",), 0),
           ("Pd", "psi", ("Pd",), 0), ("Motor temp", "°F", ("Motor Temp",), 0), ("Vibration", "G", ("Vib X", "Vib Y"), 2)]


# ----------------------------------------------------------------------------------- the numbers
def reading(s, now, window_h):
    """(latest value, change since the start of the period). None = not known.
    Start = the middle value of the first 30 minutes, so that one odd reading does not decide the change."""
    s = s[s.index <= now + pd.Timedelta(minutes=30)]
    if not len(s) or now - s.index[-1] > STALE:
        return None, None
    last = float(s.iloc[-1])
    s = s[s.index >= now - pd.Timedelta(hours=window_h) - PART]
    first = s.index[0]
    if first - (now - pd.Timedelta(hours=window_h)) > STALE or s.index[-1] - first < 2 * PART:
        return last, None                            # the readings do not cover the period
    return last, last - float(s[s.index <= first + PART].median())


def _unit(col):
    return col.rsplit("[", 1)[1].rstrip("] ").strip() if col and "[" in col else ""


def _plain(unit):
    """ProductionLink writes °F as degF."""
    return unit.lower().replace("deg", "").replace("°", "").strip()


def _files(path):
    """The well files of an export. A company with one well may come as a plain Excel file (which is a zip inside)."""
    if path.lower().endswith((".xlsx", ".xls", ".csv")):
        return [path]
    return A._files(path)


def _forget(path):
    """The shift-sds helpers keep every file they read; drop this company's, and its unpacked copy."""
    files = A.sds_common._FILES.pop(path, None) or [path]
    for f in files:
        A.sds_common._TABLES.pop(f, None)
        folder = f
        while folder != os.path.dirname(folder):
            if os.path.basename(folder).startswith("espzip_"):
                shutil.rmtree(folder, ignore_errors=True)
                break
            folder = os.path.dirname(folder)


def summarise(path, expected, limits, now, window_h):
    """[{"well", "now": status, "cells": [(value, change, note)]}], stopped wells first."""
    now, limits = pd.Timestamp(now), {**A.DEFAULT_LIMITS, **(limits or {})}
    rows, seen = [], set()
    try:
        for f in _files(path):
            well = A.sds_common.well_name(f)
            seen.add(A._norm(well))
            row = {"well": well, "now": {"code": "nodata"}, "cells": []}
            rows.append(row)
            try:
                df, ts = A.sds_common.read_table(f)
                if df is None or not len(df):
                    continue
                for _, unit, tags, _ in COLUMNS:
                    cell = (None, None, "")
                    for tag in tags:
                        col = A._col(df, A.LIVE_TAGS[tag])
                        s = A._series(df, ts, col)
                        if len(s):
                            u = _unit(col)
                            note = u if u and _plain(u) != _plain(unit) else ""
                            v = reading(s, now, window_h)
                            if cell[0] is None:
                                cell = (*v, " ".join(x for x in (note, "output" if tag == "Output Amps" else "") if x))
                    row["cells"].append(cell)
                row["now"] = A._analyze_well(well, df, ts, now, limits)["line"]["now"]
            except Exception as e:                   # one bad file must not cost the whole company
                row["now"], row["error"] = {"code": "unknown"}, str(e)[:120] or e.__class__.__name__
    finally:
        _forget(path)
    for w in dict.fromkeys(expected or []):
        if A._norm(w) not in seen:
            rows.append({"well": A.re.sub(r"^(ESP|HPUMP|HPS)_", "", w, flags=A.re.I), "now": {"code": "missing"}, "cells": []})
    return sorted(rows, key=lambda r: (report.CODE_ORDER.get(r["now"].get("code"), 9), r["well"].upper()))


# ----------------------------------------------------------------------------------- the email
def _count(rows):
    n = {}
    for r in rows:
        n[r["now"].get("code")] = n.get(r["now"].get("code"), 0) + 1
    names = (("running", "running"), ("stopped", "stopped"), ("restarting", "just restarted"), ("nodata", "no data"),
             ("missing", "not in the export"), ("unknown", "unknown"))
    return ", ".join(f"{n[c]} {t}" for c, t in names if n.get(c))


def _num(v, digits, sign=False):
    v = round(v, digits) + 0.0                       # + 0.0: no "-0"
    return f"{v:+,.{digits}f}" if sign and v else f"{v:,.{digits}f}"


def _many(n, one, more):
    return f"{n} {one if n == 1 else more}"


def subject(done, failed, when):
    wells = [w for _, rows in done for w in rows]
    stopped = sum(w["now"].get("code") == "stopped" for w in wells)
    return (f"Other companies ESP summary {when:%d %b %H:%M} — {_many(len(wells), 'well', 'wells')}"
            + (f", {stopped} stopped" if stopped else "")
            + (f", {_many(len(failed), 'company', 'companies')} missing" if failed else ""))


def to_html(done, failed, when, window_h):
    """done: [(company name, rows)]; failed: [(company name, why)]."""
    e = html.escape
    font = "font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#1f2933;"
    cell = font + "border:1px solid #d9dee3;padding:4px 8px;text-align:left;vertical-align:top;"
    num = cell.replace("text-align:left", "text-align:right") + "white-space:nowrap;"
    grey = "color:#6b7785"
    n = sum(len(rows) for _, rows in done)
    out = [f"<html><head><meta charset='utf-8'></head><body style='{font}'>",
           f"<h1 style='{font}font-size:20px'>Other companies — ESP summary {when:%d %b %Y %H:%M}</h1>",
           f"<p style='{font}'>{_many(n, 'well', 'wells')} in {_many(len(done), 'company', 'companies')}. "
           f"Khalda is in its own email.<br>In each box: the latest value, and under it how much it moved over the last "
           f"{window_h} hours. A dash (—) means there is no recent reading.</p>"]
    if failed:
        out.append(f"<p style='{font}'><b>⚠️ Not in this email:</b><br>"
                   + "<br>".join(f"<b>{e(c)}</b>: {e(why)}" for c, why in failed) + "</p>")
    for company, rows in done:
        out.append(f"<h2 style='{font}font-size:16px;margin:22px 0 2px'>{e(company)}</h2>"
                   f"<p style='{font}margin:0 0 6px'>{_many(len(rows), 'well', 'wells')}: {_count(rows)}</p>")
        head = ["Well", "Status"] + [t if t == u else f"{t} ({u})" for t, u, _, _ in COLUMNS]
        out.append("<table cellspacing='0' cellpadding='0' style='border-collapse:collapse'><tr>" + "".join(
            f"<th bgcolor='#f3f5f7' style='{cell}background:#f3f5f7'>{h}</th>" for h in head) + "</tr>")
        for r in rows:
            text = report._status_text(r["now"], lambda x: report._short(x, when), when)
            if r.get("error"):
                text = f"Could not be read fully ({r['error']})"
            ink = report.STATUS_INK.get(r["now"].get("code"), "6B4E00")
            tds = [f"<td style='{cell}white-space:nowrap;'><b>{e(r['well'])}</b></td>",
                   f"<td style='{cell}'><b style='color:#{ink}'>{e(text)}</b></td>"]
            cells = r["cells"] + [(None, None, "")] * (len(COLUMNS) - len(r["cells"]))
            for (v, d, note), (_, _, _, digits) in zip(cells, COLUMNS):
                if v is None:
                    tds.append(f"<td style='{num}{grey}'>—</td>")
                    continue
                move = "" if d is None else "no change" if round(d, digits) == 0 else _num(d, digits, True)
                tds.append(f"<td style='{num}'><b>{_num(v, digits)}</b>" + (f" {e(note)}" if note else "")
                           + (f"<br><span style='{grey}'>{move}</span>" if move else "") + "</td>")
            out.append("<tr>" + "".join(tds) + "</tr>")
        out.append("</table>")
    out.append(f"<p style='{font}{grey}'>Sent automatically by the ESP monitor bot. To stop this email: /monitor in "
               "Telegram, then Other companies.</p></body></html>")
    return "".join(out)


# ----------------------------------------------------------------------------------- the run
class LoginProblem(Exception):
    """ProductionLink wants a login that did not work: trying again per company could lock the account."""


async def _collect(B, notify, login_ui, kind, st, work, now_fn, khalda_wells, left):
    """(done, {company: why it failed}, error pictures, login problem). `left()` = minutes that may still be used."""
    pics = []

    async def on_page(name, job, minutes):
        """Run one job on a fresh browser page. Waiting for a well request counts as well."""
        pic = os.path.join(work, f"{name}.png")
        at = {"login": False}

        async def go():
            async with B.browser_page(pic) as page:
                at["login"] = True
                await export_flow._open_site(B, page, notify, login_ui)
                at["login"] = False
                return await job(page)
        try:
            return await asyncio.wait_for(go(), minutes * 60)
        except Exception as e:
            if os.path.exists(pic):
                pics.append(pic)
            if kind(e) != "other":
                raise LoginProblem(kind(e), str(e)) from e
            if isinstance(e, asyncio.TimeoutError) and not str(e):
                if at["login"]:                      # cut off during the login: another company would only ask again
                    raise LoginProblem("waiting", "the ProductionLink login did not finish in time") from e
                raise export_flow.ExportError(f"it took longer than {minutes:.0f} minutes") from e
            raise

    companies = await on_page("other_companies", lambda page: export_flow.list_companies(B, page, notify, login_ui),
                              min(COMPANY_MINUTES, max(left(), 1)))
    companies = [c for c in companies if c["wells"] != 0]
    tried = st.get("others_done") or {}
    companies.sort(key=lambda c: (tried.get(c["pfmid"], ""), c["name"]))
    if companies:
        await notify("🏢 Other companies: " + ", ".join(c["name"] for c in companies))
    done, failed, lists = [], {}, {frozenset(map(A._norm, khalda_wells)): "Khalda"}
    queue = [(c, 1) for c in companies]
    while queue:
        c, attempt = queue.pop(0)
        if left() < MIN_LEFT:
            failed.setdefault(c["name"], "no time left in this run; it goes first next time")
            continue
        out = os.path.join(work, f"other_{len(done)}_{len(queue)}_{attempt}")

        async def job(page):
            return await export_flow.export_company_zip(B, page, notify, login_ui, st["window_h"], out, now_fn,
                                                        company=c, max_wait=FILE_WAIT)
        try:
            with state.change() as s:
                s["others_done"] = {**(s.get("others_done") or {}), c["pfmid"]: now_fn().isoformat(timespec="seconds")}
            path, wells, _, _ = await on_page(f"error_{len(pics)}", job, min(COMPANY_MINUTES, left()))
            key = frozenset(map(A._norm, wells))
            if key and key in lists:
                raise export_flow.ExportError(f"the page still showed the wells of {lists[key]}")
            rows = await asyncio.to_thread(summarise, path, wells, st["limits"], now_fn(), st["window_h"])
            lists[key] = c["name"]
            done.append((c["name"], rows))
            failed.pop(c["name"], None)
        except LoginProblem as e:
            for x, _ in [(c, 1), *queue]:
                failed[x["name"]] = "ProductionLink asked for a login that did not go through"
            return done, failed, pics, e
        except Exception as e:
            failed[c["name"]] = str(e)[:300] or e.__class__.__name__
            await notify(f"⚠️ {c['name']}: {failed[c['name']]}")
            if attempt == 1:
                queue.append((c, 2))                 # once more, after the others
        finally:
            shutil.rmtree(out, ignore_errors=True)
    return done, failed, pics, None


def _bot_minutes_left():
    """Minutes until GitHub restarts the bot (a restart in the middle would lose the email), less 5 to send it."""
    return BOT_LIFE - (time.monotonic() - BORN) / 60 - 5 if os.environ.get("GITHUB_ACTIONS") else float("inf")


async def run(B, notify, login_ui, kind, work, now_fn, started, khalda_wells):
    """Export the other companies and send their email. Returns (short result, login problem or None)."""
    st = state.load()
    if not st["others_on"]:
        return "", None
    if not (st["email_on"] and mailer.configured()):
        return "Not sent — email reports are off or not set up", None
    t0 = time.monotonic()
    room = st["interval_min"] - (now_fn() - started).total_seconds() / 60 - MARGIN
    if room < MIN_LEFT:
        return "Not sent — no time left before the next Khalda run", None
    room = min(room, MAX_MINUTES, _bot_minutes_left())
    if room < MIN_LEFT:
        return "Not sent — the bot is about to do its planned restart; it comes with the next report", None
    try:
        done, failed, pics, login = await _collect(B, notify, login_ui, kind, st, work, now_fn, khalda_wells,
                                                   lambda: room - (time.monotonic() - t0) / 60)
    except LoginProblem as e:
        return f"Failed — {str(e.args[1])[:200]}", e
    if not done and not failed:
        return "Not sent — ProductionLink showed no other company", None
    when, failed = now_fn(), list(failed.items())
    done.sort(key=lambda x: x[0])
    await asyncio.to_thread(mailer.send_email, subject(done, failed, when), to_html(done, failed, when, st["window_h"]),
                            pics[:1] if failed else [])
    await notify("📧 Other companies email sent")
    return (f"{'OK' if done else 'Failed'} — {sum(len(r) for _, r in done)} wells, {len(done)} of {len(done) + len(failed)} "
            f"companies, {(time.monotonic() - t0) / 60:.0f} min"), login
