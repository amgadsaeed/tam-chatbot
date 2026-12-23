"""1-day ("1 D") ProductionLink trend chart of each well that needs a look, saved as small JPEG files.

A chart is only kept when the name in the chart's own header is the well we asked for and the period is about 1 day.
Anything that goes wrong is returned as a reason per well: the report is always sent, with or without charts.
"""
import asyncio
import os
import re
import time

from PIL import Image

from .analyze import _norm

PERIOD = "1 D"
MAX_WELLS = int(os.environ.get("MONITOR_CHART_MAX_WELLS", "30"))
MAX_MINUTES = float(os.environ.get("MONITOR_CHART_MAX_MIN", "25"))
WELL_TIMEOUT = 210         # seconds for one try at one well
MAX_WIDTH = 1800
LOCK_WAIT = 600            # seconds to wait for a well request that is using the browser
STOP_AFTER = 5             # wells failing in a row: ProductionLink itself has a problem


class ChartError(Exception):
    pass


class LoginNeeded(Exception):
    """ProductionLink wants a new login. Not worth a login code for the charts alone."""


class NoLogin:
    """Stands in for the Telegram login questions, so the chart step never types a password or asks for a code."""
    async def choose_account(self):
        raise LoginNeeded("ProductionLink asked for a new login")

    async def confirm_mfa_email(self, shown_text):
        raise LoginNeeded("ProductionLink asked for a new login")

    async def ask_code(self):
        raise LoginNeeded("ProductionLink asked for a new login")


def _same_well(a, b):
    clean = lambda x: _norm(x).rstrip(" .")  # noqa: E731
    return clean(a) == clean(b)


def file_name(well):
    return re.sub(r"[^A-Za-z0-9.-]+", "_", well).strip("_.") + "_1D.jpg"


async def _chart_title(page):
    """The well name in the chart's own header. (The page's breadcrumb changes before the chart does.)"""
    for fr in page.frames:
        try:
            el = await fr.query_selector('div.chart-header-title, div[id$="chartHeader_Title"]')
            if el:
                txt = re.sub(r"\s+", " ", (await el.inner_text()) or "").strip()
                if txt:
                    return txt
        except Exception:
            pass
    return ""


async def _wait_for_title(page, well, seconds):
    title = ""
    for _ in range(seconds):
        title = await _chart_title(page)
        if title and _same_well(title, well):
            return
        await asyncio.sleep(1)
    raise ChartError(f"the chart showed another well ({title})" if title else "the chart's well name could not be read")


def _check_one_day(B, text):
    parts = [B._parse_any_dt(p) for p in re.split(r"\s+-\s+", re.sub(r"\(.*?\)", "", text or "").strip())]
    if len(parts) != 2 or not all(parts):
        raise ChartError("the chart's period could not be read")
    hours = (parts[1] - parts[0]).total_seconds() / 3600
    if not 20 <= hours <= 28:
        raise ChartError(f"the chart did not switch to the 1-day period ({hours:.0f} h shown)")


async def _quiet(text):
    """The bot's step-by-step messages are not needed for every well."""


async def _one(B, page, well, path):
    await B.open_well(well, page, _quiet, NoLogin())
    _, tab = await B.find_in_frames(page, B.TRENDS_TAB, timeout=20)
    if not tab:
        raise ChartError("the Trends tab was not found")
    await B.click(tab)
    await asyncio.sleep(4)
    _, chart = await B.find_in_frames(page, B.CHART_SEL, timeout=45, need_size=True)
    if not chart:
        raise ChartError("the chart did not open")
    await _wait_for_title(page, well, 30)
    await asyncio.sleep(5)
    btn = await B.find_preset_button(page, PERIOD, timeout=15)
    if not btn:
        raise ChartError(f"the {PERIOD} button was not found")
    await B.click(btn)
    await B.wait_loading_dialog_gone(page, _quiet, appear_timeout=3, disappear_timeout=45)
    if await B.is_loading_dialog_visible(page):
        raise ChartError("the chart was still loading")
    await asyncio.sleep(9)                        # the curves finish drawing
    _check_one_day(B, await B.get_range_text(page))
    await page.mouse.move(5, 5)                   # no hover box on the picture
    await asyncio.sleep(0.5)
    _, chart = await B.find_in_frames(page, B.CHART_SEL, timeout=15, need_size=True)
    if not chart:
        raise ChartError("the chart closed before the screenshot")
    await _wait_for_title(page, well, 3)
    png = path + ".png"
    await chart.screenshot(path=png)
    B.crop_right(png, B.CROP_RIGHT_PX)
    with Image.open(png) as im:
        im = im.convert("RGB")
        if im.width > MAX_WIDTH:
            im = im.resize((MAX_WIDTH, round(im.height * MAX_WIDTH / im.width)), Image.LANCZOS)
        im.save(path, "JPEG", quality=82, optimize=True)
    os.remove(png)


async def capture_charts(B, wells, out_dir, notify, max_minutes=None, max_wells=None):
    """({well: jpeg path}, {well: why there is no chart}). Never raises for a chart problem."""
    max_minutes = MAX_MINUTES if max_minutes is None else max_minutes
    max_wells = MAX_WELLS if max_wells is None else max_wells
    ok, bad = {}, {w: f"over the limit of {max_wells} charts" for w in wells[max_wells:]}
    wells = wells[:max_wells]
    if not wells:
        return ok, bad
    stop, in_a_row = "", 0
    give_up = time.monotonic() + LOCK_WAIT
    while B.BROWSER_LOCK.locked():
        if time.monotonic() >= give_up:
            return ok, {**bad, **{w: "the browser was busy with another request" for w in wells}}
        await asyncio.sleep(1)
    try:
        async with B.browser_page(os.path.join(out_dir, "charts_error.png")) as page:
            end = time.monotonic() + max_minutes * 60
            for i, w in enumerate(wells, 1):
                if not stop and time.monotonic() >= end:
                    stop = "time limit reached"
                if stop:
                    bad[w] = stop
                    continue
                await notify(f"⏳ 📷 Chart {i} of {len(wells)}: {w}")
                path = os.path.join(out_dir, file_name(w))
                for attempt in (1, 2):
                    try:
                        await asyncio.wait_for(_one(B, page, w, path), WELL_TIMEOUT)
                        ok[w] = path
                        bad.pop(w, None)
                        break
                    except LoginNeeded:
                        bad[w] = stop = "ProductionLink asked for a new login"
                        break
                    except asyncio.TimeoutError:
                        bad[w] = "took too long to open"
                    except Exception as e:
                        bad[w] = str(e).split("\n")[0][:120] or e.__class__.__name__
                    if time.monotonic() >= end:
                        break
                in_a_row = 0 if w in ok else in_a_row + 1
                if in_a_row >= STOP_AFTER and not stop:
                    stop = f"stopped after {STOP_AFTER} wells in a row failed"
    except Exception as e:
        why = str(e).split("\n")[0][:120] or e.__class__.__name__
        for w in wells:
            if w not in ok:
                bad.setdefault(w, why)
    return ok, bad
