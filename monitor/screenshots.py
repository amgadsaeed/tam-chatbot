"""1-day ("1 D") ProductionLink trend chart of each well that needs a look, saved as small JPEG files.

A chart is only kept when the name in the chart's own header is the well we asked for and the period is about 1 day.
A chart is only finished when the curves of the readings the export has for this well are on the picture.
Anything that goes wrong is returned as a reason per well: the report is always sent, with or without charts.
"""
import asyncio
import io
import os
import re
import time

import numpy as np
from PIL import Image

from .analyze import _norm

PERIOD = "1 D"
TABS = max(1, int(os.environ.get("MONITOR_CHART_TABS", "6")))      # wells opened at the same time (11 charts took about 90 s with 3)
MAX_WELLS = int(os.environ.get("MONITOR_CHART_MAX_WELLS", "60"))
MAX_MINUTES = float(os.environ.get("MONITOR_CHART_MAX_MIN", "20"))
FEWER_TABS = 3             # second round, when some wells failed with all tabs
WELL_TIMEOUT = 240         # seconds for one try at one well
MAX_WIDTH = 1800
MAX_TOTAL_MB = 14          # all charts of one report; mail servers refuse about 20 to 25 MB, and email adds a third
LOCK_WAIT = 600            # seconds to wait for a well request that is using the browser
STOP_AFTER = 4             # wells failing in a row in the last, one-by-one round: ProductionLink has a problem


CURVE_WAIT = 60            # seconds to wait for the curves of one chart
STILL, STILL_UNSURE = 4, 14      # seconds without a change that mean "finished": all curves are there / some are not, or unknown
# the color of each curve in the chart. Vibration Y is left out: its grey is also the edge of every black line
INK = {"Hz": (0, 0, 0), "Amps": (0, 0, 255), "PIP": (255, 0, 255), "Pd": (255, 0, 0), "Motor Temp": (248, 144, 29)}


class ChartError(Exception):
    pass


class Incomplete(ChartError):
    """The picture is saved, but curves that should be there are not."""


class LoginNeeded(Exception):
    """ProductionLink wants a new login. Not worth a login code for the charts alone."""


class NoLogin:
    """Stands in for the Telegram login questions, so the chart step never types a password or asks for a code."""
    async def choose_account(self, force=False):
        raise LoginNeeded("ProductionLink asked for a new login")

    def remember(self, account):
        pass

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
    """ProductionLink's '1 D' runs from yesterday 00:00 to now, so it is 24 to 48 h long ('3 D' starts at 72 h)."""
    parts = [B._parse_any_dt(p) for p in re.split(r"\s+-\s+", re.sub(r"\(.*?\)", "", text or "").strip())]
    if len(parts) != 2 or not all(parts):
        raise ChartError("the chart's period could not be read")
    hours = (parts[1] - parts[0]).total_seconds() / 3600
    if not 20 <= hours <= 49:
        raise ChartError(f"not the 1-day view: {text.strip()[:60]}")


def expected(values):
    """The curves a well must have, from the report's own latest values ('51.0 Hz, 55.7 A, PIP 0.0 psi, ...').
    A reading of 0 is left out: its curve lies on the bottom line, under the others."""
    out = set()
    for name, rx in (("Hz", r"([\d.,]+) Hz"), ("Amps", r"([\d.,]+) A\b"), ("PIP", r"PIP ([\d.,]+)"), ("Pd", r"Pd ([\d.,]+)"),
                     ("Motor Temp", r"Motor ([\d.,]+)")):
        m = re.search(rx, values or "")
        if m and float(m[1].strip(".,").replace(",", "") or 0) > 0:
            out.add(name)
    return out


def drawn(png):
    """The curves that are on the picture, found by their color inside the chart's thin blue box. None: no box found, cannot tell."""
    with Image.open(io.BytesIO(png)) as im:
        im = im.convert("RGB")
        if im.width > MAX_WIDTH:
            im = im.resize((MAX_WIDTH, round(im.height * MAX_WIDTH / im.width)), Image.LANCZOS)
        px = np.asarray(im).astype(int)
    like = lambda area, c, far: np.abs(area - np.array(c)).sum(axis=2) < far  # noqa: E731
    r, g, b = px[..., 0], px[..., 1], px[..., 2]
    box = (r < 150) & (g > r) & (g <= b) & (b - r > 25) & (b - r < 130)      # steel blue, also when made smaller
    lines = np.flatnonzero(box.sum(axis=1) > px.shape[1] * 0.3)       # the first one is the top line of the box
    if not len(lines):
        return None
    top, cols = lines[0], np.flatnonzero(box[lines[0]])
    side = np.flatnonzero(box[top:, max(cols[0] - 2, 0):cols[0] + 4].any(axis=1))     # its left line: curves at 0 hide the bottom line
    area = px[top + 5:top + side[-1] - 8, cols[0] + 5:cols[-1] - 5]
    need = max(5, area.shape[1] // 100)                               # a well that came back an hour ago has a short curve
    if area.shape[0] < 50 or area.shape[1] < 50:
        return None
    return {n for n, c in INK.items() if like(area, c, 90).any(axis=0).sum() >= need}


async def _settle(chart, want=()):
    """Wait for the curves; returns those still missing. ProductionLink draws them one by one with pauses in between,
    so a picture that does not change for a moment is not finished yet when a curve is missing."""
    want, before, still, missing, sure = set(want), None, 0, set(want), False
    await asyncio.sleep(2)
    for _ in range(CURVE_WAIT // 2):
        now = await chart.screenshot(type="png")
        if now == before:
            still += 2
        else:
            before, still = now, 0
            have = await asyncio.to_thread(drawn, now) if want else None
            sure = have is not None      # else only the picture standing still can tell
            missing = want - have if sure else set()
        if not missing and still >= (STILL if sure else STILL_UNSURE):
            return set()
        await asyncio.sleep(2)
    # PIP and Pd can lie exactly on each other: one of the two is enough
    return missing - {"PIP", "Pd"} if len(missing & {"PIP", "Pd"}) == 1 and {"PIP", "Pd"} <= want else missing


async def _quiet(text):
    """The bot's step-by-step messages are not needed for every well."""


async def _one(B, page, well, path, want=()):
    await B.open_well(well, page, _quiet, NoLogin())
    _, tab = await B.find_in_frames(page, B.TRENDS_TAB, timeout=20)
    if not tab:
        raise ChartError("the Trends tab was not found")
    await B.click(tab)
    await asyncio.sleep(2)
    _, chart = await B.find_in_frames(page, B.CHART_SEL, timeout=45, need_size=True)
    if not chart:
        raise ChartError("the chart did not open")
    await _wait_for_title(page, well, 30)
    btn = await B.find_preset_button(page, PERIOD, timeout=15)
    if not btn:
        raise ChartError(f"the {PERIOD} button was not found")
    await B.wait_loading_dialog_gone(page, _quiet, appear_timeout=1, disappear_timeout=45)
    await B.click(btn)
    await B.wait_loading_dialog_gone(page, _quiet, appear_timeout=3, disappear_timeout=45)
    if await B.is_loading_dialog_visible(page):
        raise ChartError("the chart was still loading")
    for left in range(10, -1, -1):                # the period text changes a moment after the click
        try:
            _check_one_day(B, await B.get_range_text(page))
            break
        except ChartError:
            if not left:
                raise
            await asyncio.sleep(1)
    await page.mouse.move(5, 5)                   # no hover box on the picture
    _, chart = await B.find_in_frames(page, B.CHART_SEL, timeout=15, need_size=True)
    if not chart:
        raise ChartError("the chart closed before the screenshot")
    missing = await _settle(chart, want)
    await _wait_for_title(page, well, 3)
    png = path + ".png"
    await chart.screenshot(path=png)
    await _wait_for_title(page, well, 1)          # another tab must not have switched the well meanwhile
    B.crop_right(png, B.CROP_RIGHT_PX)
    with Image.open(png) as im:
        im = im.convert("RGB")
        if im.width > MAX_WIDTH:
            im = im.resize((MAX_WIDTH, round(im.height * MAX_WIDTH / im.width)), Image.LANCZOS)
        im.save(path, "JPEG", quality=82, optimize=True)
    os.remove(png)
    if missing:
        raise Incomplete("still without the trend of " + ", ".join(n for n in INK if n in missing))


class _Job:
    """One chart round. First all tabs side by side; what failed again with fewer tabs; the rest one well at a time."""

    def __init__(self, B, wells, out_dir, notify, end, values=None):
        self.B, self.wells, self.out_dir, self.notify, self.end = B, wells, out_dir, notify, end
        self.ok, self.bad, self.stop = {}, {}, ""
        self.want = {w: expected((values or {}).get(w)) for w in wells}
        self.part, self.last = {}, False          # pictures with a missing curve; True in the last round

    async def say(self):
        await self.notify(f"⏳ 📷 Charts: {len(self.ok)} of {len(self.wells)} ready")

    async def take(self, page, w):
        path = os.path.join(self.out_dir, file_name(w))
        left = self.end - time.monotonic()
        try:
            await asyncio.wait_for(_one(self.B, page, w, path, self.want[w]), min(WELL_TIMEOUT, left))
            self.ok[w] = path
            self.bad.pop(w, None)
            await self.say()
            return True
        except Incomplete as e:
            again = w in self.part or self.last   # the same after a second try: better this picture than none
            self.part[w], self.bad[w] = path, str(e)
            if again:
                self.ok[w] = path
                await self.say()
                return True
        except LoginNeeded:
            self.bad[w] = self.stop = "ProductionLink asked for a new login"
        except asyncio.TimeoutError:
            self.bad[w] = "took too long to open"
            if left < WELL_TIMEOUT:
                self.bad[w] = self.stop = "time limit reached"
        except Exception as e:
            self.bad[w] = str(e).split("\n")[0][:120] or e.__class__.__name__
        try:                                      # keep what the page looked like, then start clean for the next well
            await page.screenshot(path=os.path.join(self.out_dir, "charts_error.png"))
            await page.goto("about:blank")
        except Exception:
            pass
        return False

    async def round(self, pages, wells, stop_after):
        todo, row = list(wells), [0]

        async def tab(page):
            while todo and not self.stop and row[0] < stop_after:
                if time.monotonic() >= self.end:
                    self.stop = "time limit reached"
                    return
                row[0] = 0 if await self.take(page, todo.pop(0)) else row[0] + 1
        await asyncio.gather(*(tab(p) for p in pages))
        return todo


def sizes(charts):
    """{well: (width, height)} of the pictures."""
    out = {}
    for w, p in charts.items():
        try:
            with Image.open(p) as im:
                out[w] = im.size
        except Exception:
            pass
    return out


def _fit_email(paths):
    """Make the pictures smaller when all of them together are too big for one email."""
    for width, quality in ((1400, 70), (1100, 60), (900, 45)):
        if sum(os.path.getsize(p) for p in paths) <= MAX_TOTAL_MB * 1e6:
            return
        for p in paths:
            with Image.open(p) as im:
                im = im.convert("RGB")
                if im.width > width:
                    im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
            im.save(p, "JPEG", quality=quality, optimize=True)


async def capture_charts(B, wells, out_dir, notify, max_minutes=None, max_wells=None, tabs=None, values=None):
    """({well: jpeg path}, {well: why there is no chart, or what is missing on it}). Never raises for a chart problem.
    values: {well: latest values as in the report}, to know which curves a chart must have."""
    max_minutes = MAX_MINUTES if max_minutes is None else max_minutes
    max_wells = MAX_WELLS if max_wells is None else max_wells
    over = {w: f"over the limit of {max_wells} charts" for w in wells[max_wells:]}
    wells = wells[:max_wells]
    if not wells:
        return {}, over
    give_up = time.monotonic() + LOCK_WAIT
    while B.BROWSER_LOCK.locked():
        if time.monotonic() >= give_up:
            return {}, {**over, **{w: "the browser was busy with another request" for w in wells}}
        await asyncio.sleep(1)
    job = _Job(B, wells, out_dir, notify, 0, values)
    try:
        async with B.browser_page(os.path.join(out_dir, "charts_error.png")) as page:
            job.end = time.monotonic() + max_minutes * 60
            pages = [page]
            for _ in range(min(tabs or TABS, len(wells)) - 1):
                pages.append(await page.context.new_page())
            await job.round(pages, wells, 2 * len(pages))
            for n in (FEWER_TABS, 1):             # tabs can slow down or disturb each other
                again = [w for w in reversed(wells) if w not in job.ok]      # not the same bad wells first again
                if not again or job.stop:
                    break
                if n > 1 and (len(pages) <= n or len(again) <= n or not job.ok):
                    continue                      # few wells left, or nothing worked at all: straight to one by one
                for p in pages[n:]:
                    await p.close()
                pages, job.last = pages[:n], n == 1
                await job.round(pages, again, STOP_AFTER if n == 1 else 2 * n)
    except Exception as e:
        job.stop = job.stop or str(e).split("\n")[0][:120] or e.__class__.__name__
    have = {**job.part, **job.ok}                 # at the time limit an unfinished picture is still better than none
    ok = {w: have[w] for w in wells if w in have}
    try:
        await asyncio.to_thread(_fit_email, list(ok.values()))
    except Exception:
        pass                                  # better big pictures than none
    why = job.stop or f"stopped after {STOP_AFTER} wells in a row failed"
    bad = {w: job.bad.get(w) or why for w in wells if w not in ok}
    unfinished = {w: job.bad[w] for w in ok if w in job.part and w in job.bad}
    return ok, {**bad, **unfinished, **over}
