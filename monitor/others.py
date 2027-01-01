"""The second email: the full report (as for Khalda) of every other company, one under the other.

Runs after the Khalda report has gone out. Several companies are exported at the same time, each in its own browser tab
(most of the time goes into waiting for ProductionLink to build the files). When a well request from Telegram waits for the
browser, no new company is started until it had its turn. What fails is tried once more alone, in a new browser; then it is
named in the email. Then the charts of all companies are taken together. Nothing here can delay or break the Khalda report.
"""
import asyncio
import html
import os
import shutil
import time
import zipfile
from itertools import chain, zip_longest

from . import analyze as A
from . import export_flow, mailer, report, screenshots, state

MAX_MINUTES = int(os.environ.get("MONITOR_OTHERS_MAX_MIN", "60"))     # for all companies together
TABS = max(1, int(os.environ.get("MONITOR_OTHERS_TABS") or 5))        # companies exported at the same time
COMPANY_MINUTES = 20                                                  # for one company
FILE_WAIT = 15 * 60                                                   # for ProductionLink to build one file (it may queue them)
FIRST_LOOK = 20                                                       # seconds before the first look whether the file is ready
MARGIN = 10                                                           # stay clear of the next Khalda run
BOT_LIFE = 325                                                        # GitHub stops the bot after this many minutes
BORN = time.monotonic()                                               # when this bot started
MIN_LEFT = 5                                                          # do not start a company with less time than this
CHART_MINUTES = 12                                                    # kept free for the charts after the exports
UNITS = {"PIP": "psi", "Pd": "psi", "Motor Temp": "f", "Intake Temp": "f"}      # what the limits are made for


# ----------------------------------------------------------------------------------- one company
def _unit(col):
    """ProductionLink writes °F as degF."""
    u = col.rsplit("[", 1)[1].rstrip("] ") if col and "[" in col else ""
    return u.lower().replace("deg", "").replace("°", "").strip()


def _as_zip(path):
    """A company with one well may come as a plain Excel file; the analysis wants a zip."""
    if not path.lower().endswith((".xlsx", ".xls", ".csv")):
        return path
    with zipfile.ZipFile(path + ".zip", "w") as z:
        z.write(path, os.path.basename(path))
    return path + ".zip"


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


def _other_units(path):
    """Readings that are not in the units the limits are made for, as a warning text."""
    odd = {}
    for f in A._files(path):
        try:
            df, _ = A.sds_common.read_table(f)
        except Exception:
            continue
        for tag, unit in UNITS.items() if df is not None else ():
            u = _unit(A._col(df, A.LIVE_TAGS[tag]))
            if u and u != unit:
                odd.setdefault(u, set()).add(tag)
    return [f"{', '.join(sorted(tags))} came in '{u}': the alarm limits do not fit these values" for u, tags in odd.items()]


def analyse(name, path, expected, keys, limits, now):
    """The same analysis as Khalda's, with the company's name in the title. `keys`: what its last report had."""
    path, broken = _as_zip(path), {}
    try:
        r = A.analyze(path, expected, {"keys": keys or []}, limits, now, broken)
        r["company"], r["warnings"] = name, _other_units(path)
    finally:
        _forget(path)
    if broken:
        r["warnings"].append("Could not be analysed: " + ", ".join(f"{w} ({why})" for w, why in broken.items()))
    return r


# ----------------------------------------------------------------------------------- the email
def _many(n, one, more):
    return f"{n} {one if n == 1 else more}"


def subject(done, failed, when):
    stopped, new = sum(len(r["stopped"]) for _, r in done), sum(report.new_count(r) for _, r in done)
    return (f"Other companies ESP monitor {when:%d %b %H:%M} — " + (f"{stopped} stopped, " if stopped else "")
            + (f"{new} with something new" if new else "nothing new")
            + (f", {_many(len(failed), 'company', 'companies')} missing" if failed else ""))


def to_html(done, failed, when):
    """done: [(company name, its report)]; failed: [(company name, why)]. First a list of the companies, then the whole
    report of each one, the same as Khalda's."""
    e, font = html.escape, report.FONT
    cell = font + "border:1px solid #d9dee3;padding:4px 8px;text-align:left;vertical-align:top;"
    row = lambda cells, tag="td", more="": "<tr>" + "".join(f"<{tag} style='{cell}{more}'>{c}</{tag}>" for c in cells) + "</tr>"  # noqa: E731
    n = sum(len(r["wells"]) for _, r in done)
    out = [f"<h1 style='{font}font-size:22px'>🏢 Other companies ESP monitor — {when:%d %b %H:%M}</h1>",
           f"<p style='{font}'>{_many(n, 'well', 'wells')} in {_many(len(done), 'company', 'companies')}. Khalda is in its own email.</p>"]
    if failed:
        out.append(f"<p style='{font}'><b>⚠️ Not in this email:</b><br>"
                   + "<br>".join(f"<b>{e(c)}</b>: {e(why)}" for c, why in failed) + "</p>")
    if done:
        out.append("<table cellspacing='0' cellpadding='0' style='border-collapse:collapse'>"
                   + row(("Company", "Wells", "At a glance", "New"), "th", "background:#f3f5f7;")
                   + "".join(row((f"<b>{e(name)}</b>", len(r["wells"]), e(report.glance(r)) or "✅ No issues found",
                                  report.new_count(r) or "")) for name, r in done) + "</table>")
    for _, r in done:
        out.append("<hr style='margin:34px 0 18px;border:0;border-top:3px solid #1f2933'>")
        out += report.body(r)
    return report.page(out)


async def _charts(B, notify, done, work, left):
    """Take the charts of all companies together and share them out to their reports. ({id: picture}, error picture)"""
    wells = [report.chart_wells(r) for _, r in done]                # one of each company in turn: a limit hits all alike
    want = list(dict.fromkeys(w for w in chain.from_iterable(zip_longest(*wells)) if w))
    if not want:
        return {}, None
    silent = {x["well"] for _, r in done for x in r["comms_lost"] if not x["last_seen"]} | {w for _, r in done for w in r["missing_wells"]}
    want.sort(key=lambda w: w in silent)                             # an empty chart must not take the place of a useful one
    out, charts = os.path.join(work, "other_charts"), {}
    os.makedirs(out, exist_ok=True)
    while B.BROWSER_LOCK.locked() and left() > 2:                    # a well request goes first, but it costs chart time
        await asyncio.sleep(1)
    minutes = left() - 1
    if minutes < 1:
        bad = {w: "no time left in this run" for w in want}
    else:
        await notify(f"📷 Taking 1-day charts of {len(want)} well(s) of the other companies...")
        try:
            values = {w["well"]: w.get("values", "") for _, r in done for w in r["wells"]}
            charts, bad = await screenshots.capture_charts(B, want, out, notify, max_minutes=min(screenshots.MAX_MINUTES, minutes), values=values)
        except Exception as e:                                       # the report matters more than its pictures
            bad = {w: str(e)[:120] or e.__class__.__name__ for w in want}
        await notify(f"📷 {len(charts)} of {len(want)} charts ready")
    px = screenshots.sizes(charts)
    for (_, r), mine in zip(done, wells):
        r["charts"] = {w: os.path.basename(charts[w]) for w in mine if w in charts}
        r["chart_px"] = {w: px[w] for w in mine if w in px}
        r["charts_failed"] = {w: bad[w] for w in mine if w in bad}
    pic = os.path.join(out, "charts_error.png")
    gone = {w for _, r in done for w in r["missing_wells"]}          # a missing well may simply have no chart
    shot = pic if minutes >= 1 and sum(w not in charts and w not in gone for w in want) >= 3 and os.path.exists(pic) else None
    return {report.chart_id(w): p for w, p in charts.items()}, shot


def _excel_files(done, work, when):
    """One Excel file per company, the same as Khalda's."""
    out = []
    for name, r in done:
        path = os.path.join(work, f"{export_flow.norm(name)[:60]}_ESP_report_{when:%Y%m%d_%H%M}.xlsx")
        try:
            out.append(report.to_xlsx(r, path))
        except Exception as e:                                       # the email is worth more than one attachment
            r["warnings"].append(f"The Excel file could not be made: {str(e)[:120] or e.__class__.__name__}")
    return out


# ----------------------------------------------------------------------------------- the run
class LoginProblem(Exception):
    """ProductionLink wants a login that did not work: trying again per company could lock the account."""


async def _quiet(text):
    """The steps of five companies mixed together say nothing: only the result of each one is told."""


def _someone_waits(lock):
    """Is a well request from Telegram waiting for the browser?"""
    return any(not w.done() for w in getattr(lock, "_waiters", None) or ())


def _check_file(rows, wells):
    """The file must hold the wells that were ticked, so that one company's wells never go under another's name."""
    there = sum(r["now"].get("code") != "missing" for r in rows)
    ticked = len(set(map(A._norm, wells))) - (len(rows) - there)
    if there and wells and ticked * 2 < there:
        raise export_flow.ExportError("the file holds the wells of another company")


async def _collect(B, notify, login_ui, kind, st, work, now_fn, khalda_wells, left):
    """(done, {company: why it failed}, error pictures, login problem). `left()` = minutes that may still be used."""
    pics, done, failed, login, again, suspects = [], {}, {}, [], [], set()
    lists = {frozenset(map(A._norm, khalda_wells)): "Khalda"}
    door, reading = asyncio.Lock(), asyncio.Lock()       # one login at a time, and one file read at a time
    companies = queue = None
    alone = False                                        # the second try: one tab only
    count = iter(range(10 ** 6))

    async def timed(job, minutes, signing_in=False):
        try:
            return await asyncio.wait_for(job, minutes * 60)
        except Exception as e:
            if kind(e) != "other":
                raise LoginProblem(kind(e), str(e)) from e
            if isinstance(e, asyncio.TimeoutError) and not str(e):
                if signing_in:                           # another company would only ask again
                    raise LoginProblem("waiting", "the ProductionLink login did not finish in time") from e
                raise export_flow.ExportError(f"it took longer than {minutes:.0f} minutes") from e
            raise

    async def open_site(page, say):
        async with door:
            if login:
                raise login[0]
            await timed(export_flow._open_site(B, page, say, login_ui), min(COMPANY_MINUTES, max(left(), 1)), True)

    async def take(c, first, page):
        """One company, on its own tab. Never raises: the result goes into `done` or `failed`."""
        name, n, t0 = c["name"], next(count), time.monotonic()
        out = os.path.join(work, f"other_{n}")
        try:
            with state.change() as s:
                s["others_done"] = {**(s.get("others_done") or {}), c["pfmid"]: now_fn().isoformat(timespec="seconds")}
            page = page or await first.context.new_page()
            await open_site(page, _quiet)
            path, wells, _, _ = await timed(export_flow.export_company_zip(
                B, page, _quiet, login_ui, st["window_h"], out, now_fn, company=c, max_wait=FILE_WAIT, first_look=FIRST_LOOK),
                min(COMPANY_MINUTES, max(left(), 1)))
            for w in wells:                              # the charts are searched by the exact name
                getattr(B, "remember_prefix", bool)(w)
            key = frozenset(map(A._norm, wells))
            other = lists.get(key, name) if key else name
            if other != name:
                if other != "Khalda" and not alone:      # which of the two tabs was wrong? Both are done again, alone
                    suspects.add(other)
                raise export_flow.ExportError(f"the page still showed the wells of {other}")
            lists[key] = name
            async with reading:
                r = await asyncio.to_thread(analyse, name, path, wells, (st.get("others_keys") or {}).get(c["pfmid"]),
                                            st["limits"], now_fn())
            _check_file(r["wells"], wells)
            done[name] = {**r, "pfmid": c["pfmid"]}
            failed.pop(name, None)
            await notify(f"✅ {name}: {len(r['wells'])} wells, {(time.monotonic() - t0) / 60:.1f} min")
        except Exception as e:
            if isinstance(e, LoginProblem):
                login.append(e)
                failed[name] = "ProductionLink asked for a login that did not go through"
            else:
                failed[name] = str(e)[:300] or e.__class__.__name__
                again.append(c)
                await notify(f"⚠️ {name}: {failed[name]}")
            try:
                pic = os.path.join(work, f"error_{n}.png")
                await page.screenshot(path=pic, timeout=10000)
                pics.append(pic)
            except Exception:
                pass
        finally:
            shutil.rmtree(out, ignore_errors=True)
            if page is not None and page is not first:
                try:
                    await page.close()
                except Exception:
                    pass

    async def session(pic):
        """One browser with its tabs, until the queue is empty or a well request needs the browser."""
        nonlocal companies, queue
        async with B.browser_page(pic) as first:
            await open_site(first, notify)
            if companies is None:
                found = await timed(export_flow.list_companies(B, first, notify, login_ui), min(COMPANY_MINUTES, max(left(), 1)))
                tried = st.get("others_done") or {}
                companies = sorted((c for c in found if c["wells"] != 0), key=lambda c: (tried.get(c["pfmid"], ""), c["name"]))
                queue = list(companies)
                if companies:
                    await notify(f"🏢 Other companies, up to {TABS} at the same time: " + ", ".join(c["name"] for c in companies))

            async def tab(page):
                while queue and not login and left() >= MIN_LEFT:
                    await take(queue.pop(0), first, page)
                    page = None                          # a new tab for each company: nothing is left over from the last one
                    if _someone_waits(B.BROWSER_LOCK):
                        return
            await asyncio.gather(*(tab(None if i else first) for i in range(1 if alone else min(TABS, len(queue)))))

    while companies is None or ((queue or again) and not login and left() >= MIN_LEFT):
        if companies is not None and not queue:
            if alone:
                break
            queue, again, alone = list(again), [], True
        pic = os.path.join(work, f"other_companies_{next(count)}.png")
        try:                                             # the limit also covers waiting for a well request to finish
            await asyncio.wait_for(session(pic), (max(left(), 1) + 1) * 60)
        except Exception as e:
            if os.path.exists(pic):
                pics.append(pic)
            if companies is None:
                if isinstance(e, asyncio.TimeoutError) and not str(e):
                    raise export_flow.ExportError("the browser was busy until the time was up") from e
                raise
            if isinstance(e, LoginProblem):
                login.append(e)
            elif not isinstance(e, asyncio.TimeoutError):        # the browser itself failed
                for c in queue:
                    failed[c["name"]] = str(e)[:300] or e.__class__.__name__
                again += queue
                queue = []
        for c in companies:
            if c["name"] in suspects and done.pop(c["name"], None) is not None:
                failed[c["name"]] = "two companies showed the same wells"
                again.append(c)
        for k in [k for k, name in lists.items() if name in suspects]:
            del lists[k]
        suspects.clear()
    for c in companies:
        if c["name"] not in done:
            failed.setdefault(c["name"], "ProductionLink asked for a login that did not go through" if login else
                              "no time left in this run; it goes first next time")
    return list(done.items()), failed, pics, login[0] if login else None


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
    left = lambda: room - (time.monotonic() - t0) / 60  # noqa: E731
    spare = min(CHART_MINUTES, room * 0.3) if st["charts_on"] else 0
    try:
        done, failed, pics, login = await _collect(B, notify, login_ui, kind, st, work, now_fn, khalda_wells, lambda: left() - spare)
    except LoginProblem as e:
        return f"Failed — {str(e.args[1])[:200]}", e
    if not done and not failed:
        return "Not sent — ProductionLink showed no other company", None
    when, failed = now_fn(), list(failed.items())
    done.sort(key=lambda x: x[0].upper())
    pictures, shot = {}, None
    if st["charts_on"] and not login:
        pictures, shot = await _charts(B, notify, done, work, left)
    files = await asyncio.to_thread(_excel_files, done, work, when)
    await asyncio.to_thread(mailer.send_email, subject(done, failed, when), to_html(done, failed, when),
                            files + (pics[:1] if failed else []) + ([shot] if shot else []), pictures)
    with state.change() as s:                            # only what went out counts as told
        s["others_keys"] = {**(s.get("others_keys") or {}), **{r["pfmid"]: r["keys"] for _, r in done}}
    await notify("📧 Other companies email sent")
    return (f"{'OK' if done else 'Failed'} — {sum(len(r['wells']) for _, r in done)} wells, {len(done)} of {len(done) + len(failed)} "
            f"companies, {len(pictures)} charts, {(time.monotonic() - t0) / 60:.0f} min"), login
