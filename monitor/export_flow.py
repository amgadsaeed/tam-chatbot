"""ProductionLink: export Facility Parameters for a whole company (Khalda unless told otherwise) and download the zip.

`B` is the running bot module (bot.py). Its helpers are reused: find_in_frames, click, logged_in,
ensure_logged_in, open_search_box, close_search_box, click_well_result, get_current_well_name, SITE_URL.
"""
import asyncio
import os
import re
from datetime import datetime, timedelta

COMPANY_NAME = "KHALDA PETROLEUM COMPANY"
COMPANY_PFMID = "4d74dd13-dfb2-40ea-82bb-0fe18b930942"
FILE_PREFIX = "KHALDA_PETROLEUM_COMPANY_"

KHALDA = {"name": COMPANY_NAME, "pfmid": COMPANY_PFMID}
ANY_COMPANY = 'a[pfmkind="company"][pfmid]'          # every company in ProductionLink's list is a link like this
GRID_VIEW = 'a[href="#measurementtblFrame"], a[onclick*="showTabularView"]'
FACILITY = "a[onclick*=\"getTableForPropType('1','1'\"], a[onclick*=\"getTableForPropType\"][onclick*=\"Facility Parameter\"]"
EXPORT_ICON = "#espDataExport"
STATUS_BTN = "#exportStatusButtonId"

STEP_WAIT = 4            # seconds after each navigation click (as requested)
FIRST_STATUS_WAIT = 60   # first look at Export Status after this many seconds
STATUS_POLL = 15
STATUS_MAX_WAIT = int(os.environ.get("MONITOR_EXPORT_WAIT_MIN", "30")) * 60   # a busy server queues exports
EXPECTED_TAGS = int(os.environ.get("MONITOR_EXPECTED_TAGS", "19"))


class ExportError(Exception):
    pass


async def click_export_ok(page, tries=8):
    """Close ProductionLink's 'Export Notification' popup ("...we are creating the file in the background") with OK."""
    script = """() => { const b = document.getElementById('exportButtonOk');
        if (b && b.offsetParent !== null) { b.click(); return true; } return false; }"""
    for _ in range(tries):
        for fr in page.frames:
            try:
                if await fr.evaluate(script):
                    return True
            except Exception:
                pass
        await asyncio.sleep(1)
    return False


def norm(text):
    """'Gemsa Petroleum Co.' -> 'GEMSA_PETROLEUM_CO': the way ProductionLink writes a company in a file name."""
    return re.sub(r"[^A-Z0-9]+", "_", str(text or "").upper()).strip("_")


def file_prefix(company):
    return FILE_PREFIX if company["pfmid"] == COMPANY_PFMID else norm(company["name"]) + "_"


def is_ours(name, prefix):
    """The export file of this company: its name, then the date. 'GPC_' must not match 'GPC_NORTH_12_18_2026...'."""
    return re.match(re.escape(norm(prefix)) + r"_\d", norm(name)) is not None


def shows_company(shown, company):
    """Does the page's title name this company? ProductionLink may add '(12 wells)' or cut a long name with '...'."""
    text = re.sub(r"\(\s*\d+\s*wells?\s*\)", "", str(shown or ""), flags=re.I).strip()
    cut = re.search(r"(\.{2,}|…)$", text)
    a, b = norm(text), norm(company["name"])
    return bool(a) and (a == b or bool(cut and len(a) >= 5 and b.startswith(a)))


def parse_count(text):
    m = re.search(r"(\d+)\s*/\s*(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def pick_status_row(rows, prefix, not_before, known_names=None):
    """Index of the newest finished export of ours, None if still running, 'failed' if ours failed.

    With `known_names` (the rows listed before we clicked Export) the new row is found by name, which does
    not depend on clocks; otherwise its time must be at/after `not_before` (5 min allowance)."""
    if known_names is not None:
        for i, r in enumerate(rows):
            if not is_ours(r.get("name", ""), prefix) or r["name"] in known_names:
                continue
            st = r.get("status", "").strip().lower()
            if st == "success":
                return i
            if st in ("failed", "failure", "error"):
                return "failed"
            return None
        return None
    floor = not_before - timedelta(minutes=5)          # small clock difference allowance
    for i, r in enumerate(rows):
        if not is_ours(r.get("name", ""), prefix):
            continue
        try:
            t = datetime.strptime(r.get("time", "").strip(), "%m/%d/%Y %H:%M:%S")
        except ValueError:
            continue
        if t < floor:
            return None                                 # rows are newest first: ours is not listed yet
        st = r.get("status", "").strip().lower()
        if st == "success":
            return i
        if st in ("failed", "failure", "error"):
            return "failed"
        return None                                     # in progress / queued
    return None


# ----------------------------------------------------------------------------------- browser steps
async def _js(fr, script, arg=None):
    return await fr.evaluate(script, arg)


async def _open_site(B, page, notify, login_ui):
    if not await B.logged_in(page):
        await notify("🌐 Opening ProductionLink...")
        await page.goto(B.SITE_URL, wait_until="domcontentloaded")
        await B.ensure_logged_in(page, login_ui, notify)
        await asyncio.sleep(STEP_WAIT)


async def list_companies(B, page, notify, login_ui):
    """The companies this login can see, without Khalda: [{"name", "pfmid", "wells"}]. "wells" is None if not shown."""
    await _open_site(B, page, notify, login_ui)
    await B.find_in_frames(page, ANY_COMPANY, timeout=40)
    found, before = {}, -1
    for _ in range(6):                                # the list fills in bit by bit: stop when it no longer grows
        for fr in page.frames:
            try:
                rows = await _js(fr, """(sel) => [...document.querySelectorAll(sel)].map(a => ({
                    name: a.getAttribute('displayname') || a.textContent || '', pfmid: a.getAttribute('pfmid') || '',
                    count: (a.querySelector('.wellCountSpan') || {}).textContent || ''}))""", ANY_COMPANY)
            except Exception:
                continue
            for r in rows:
                name = re.sub(r"\(\s*\d+\s*wells?\s*\)", "", r["name"], flags=re.I).strip()
                n = re.search(r"\d+", r["count"])
                if name and re.fullmatch(r"[\w-]+", r["pfmid"]):
                    found[r["pfmid"]] = {"name": " ".join(name.split()), "pfmid": r["pfmid"],
                                         "wells": int(n.group()) if n else None}
        if found and len(found) == before:
            break
        before = len(found)
        await asyncio.sleep(3)
    return [c for c in found.values() if c["pfmid"] != COMPANY_PFMID and norm(c["name"]) != norm(COMPANY_NAME)]


async def _open_company(B, page, notify, company=KHALDA):
    title, khalda = company["name"], company["pfmid"] == COMPANY_PFMID
    fr, link = await B.find_in_frames(page, f'a[pfmid="{company["pfmid"]}"]', timeout=20)
    if link:
        await notify(f"🏢 Opening {title}...")
        await B.click(link)
    else:
        await notify("🔍 Company link not visible; searching for it...")
        frame, _ = await B.find_in_frames(page, "#assetSearch", timeout=60)
        if not frame:
            raise ExportError("Search icon (#assetSearch) not found.")
        box = await B.open_search_box(page, frame)
        await B.click(box)
        await box.evaluate("el => { el.value = ''; el.focus(); }")
        await page.keyboard.type(title, delay=60)
        await asyncio.sleep(2.5)
        if not await B.click_well_result(page, title):
            await page.keyboard.press("Enter")
        await B.close_search_box(page, frame)
    await asyncio.sleep(STEP_WAIT)
    name = (await B.get_current_well_name(page)) or ""
    if khalda:
        if name and "KHALDA" not in name.upper():
            raise ExportError(f"Expected {title} to be open, but the page shows '{name}'.")
        return
    for _ in range(10):                               # stricter: one company's wells must never go under another's name
        if shows_company(name, company):
            return
        await asyncio.sleep(2)
        name = (await B.get_current_well_name(page)) or ""
    raise ExportError(f"Expected {title} to be open, but the page shows '{name or 'no name'}'.")


async def _click_step(B, page, sel, label, notify, timeout=40):
    fr, el = await B.find_in_frames(page, sel, timeout=timeout, need_size=True)
    if not el:
        raise ExportError(f"'{label}' was not found on the page.")
    await notify(f"👉 {label}")
    await B.click(el)
    await asyncio.sleep(STEP_WAIT)
    return fr


async def _set_dates(page, fr, start, end):
    """Set the jqx Start/End Time pickers (wall-clock Cairo time). Returns what the two boxes show.

    1st choice: the jqx widget's own setDate. If that is not available or does not stick, type the value
    into the box like a person would (click, select all, type MM/DD/YYYY HH:MM:SS, Tab)."""
    vals = {"startTimePicker": start, "endTimePicker": end}
    res = await _js(fr, """(vals) => {
        const out = {};
        for (const [id, v] of Object.entries(vals)) {
            out[id] = {jqx: false, has: !!document.getElementById('input' + id)};
            try {
                if (window.jQuery && jQuery('#' + id).length && jQuery.fn.jqxDateTimeInput) {
                    jQuery('#' + id).jqxDateTimeInput('setDate', new Date(v[0], v[1] - 1, v[2], v[3], v[4], 0));
                    out[id].jqx = true;
                }
            } catch (x) { out[id].err = String(x); }
        }
        return out;
    }""", {k: [v.year, v.month, v.day, v.hour, v.minute] for k, v in vals.items()})
    await asyncio.sleep(0.5)
    shown = {}
    for pid, v in vals.items():
        want = v.strftime("%m/%d/%Y %H:%M")
        box = await fr.query_selector(f"#input{pid}")
        if not box:
            raise ExportError(f"The {pid.replace('TimePicker', '')} time box was not found in the export window.")
        cur = (await box.input_value()).strip()
        if not cur.startswith(want):
            await box.click()
            await page.keyboard.press("Control+A")
            await page.keyboard.type(v.strftime("%m/%d/%Y %H:%M:00"), delay=60)
            await page.keyboard.press("Tab")
            await asyncio.sleep(0.8)
            cur = (await box.input_value()).strip()
        if not cur.startswith(want):
            raise ExportError(f"Could not set the {pid.replace('TimePicker', '')} time "
                              f"(wanted {want}, box shows '{cur}'; widget: {res.get(pid)}).")
        shown[pid] = cur
    return shown


async def _read_status_rows(fr):
    return await _js(fr, """() => [...document.querySelectorAll('#exportDownlaodStatusTbody tr')]
        .filter(tr => tr.querySelectorAll('td').length >= 4)
        .map(tr => { const td = tr.querySelectorAll('td');
            return {name: td[0].innerText.trim(), time: td[1].innerText.trim(),
                    type: td[2].innerText.trim(), status: td[3].innerText.trim(),
                    dl: (tr.querySelector('td[id^="downloladStatusTd"]') || {}).id || ''}; })""")


async def _close_status_dialog(fr):
    try:
        await _js(fr, """() => { const d = document.getElementById('exportDownlaodStatusDiv');
            const dlg = d && d.closest('.ui-dialog'); if (!dlg) return;
            const b = dlg.querySelector('#exportButtonOk') || dlg.querySelector('.ui-dialog-titlebar-close');
            if (b) b.click(); }""")
    except Exception:
        pass


async def _open_status(B, page, notify):
    fr, btn = await B.find_in_frames(page, STATUS_BTN, timeout=5, need_size=True)
    if not btn:   # the button lives in the export dialog: re-open it
        await _click_step(B, page, EXPORT_ICON, "Export", notify)
        fr, btn = await B.find_in_frames(page, STATUS_BTN, timeout=20, need_size=True)
    if not btn:
        raise ExportError("'Export Status_History' button was not found.")
    await B.click(btn)
    await asyncio.sleep(3)
    sfr, _ = await B.find_in_frames(page, "#exportDownlaodStatusTbody tr", timeout=30)
    return sfr or fr


async def export_company_zip(B, page, notify, login_ui, window_h, out_dir, now_fn, company=KHALDA, max_wait=None,
                             first_look=FIRST_STATUS_WAIT):
    """Run the whole export. Returns (zip_path, expected_well_names, tag_count_text, warnings).
    max_wait: seconds to wait for ProductionLink to build the file; first_look: seconds before the first look at its list."""
    khalda = company["pfmid"] == COMPANY_PFMID
    max_wait = max_wait or STATUS_MAX_WAIT
    os.makedirs(out_dir, exist_ok=True)
    warnings = []
    await _open_site(B, page, notify, login_ui)
    await _open_company(B, page, notify, company)
    await _click_step(B, page, GRID_VIEW, "Grid View", notify)
    await _click_step(B, page, FACILITY, "Facility Parameters", notify)
    fr = await _click_step(B, page, EXPORT_ICON, "Export", notify)

    # remember which exports are already listed, so the new one can be recognised by name
    known_names = None
    try:
        _, sbtn = await B.find_in_frames(page, STATUS_BTN, timeout=3, need_size=True)
        if sbtn:
            await B.click(sbtn)
            await asyncio.sleep(3)
            sfr, _ = await B.find_in_frames(page, "#exportDownlaodStatusTbody tr", timeout=15)
            if sfr:
                known_names = {r["name"] for r in await _read_status_rows(sfr)}
                await _close_status_dialog(sfr)
                await asyncio.sleep(1.5)
    except Exception:
        known_names = None
    _, dlg = await B.find_in_frames(page, "#exportSelectionDialog", timeout=3, need_size=True)
    if not dlg:                                   # closing the status list closed the export window too
        fr = await _click_step(B, page, EXPORT_ICON, "Export (again)", notify)
    if known_names is None:
        await notify("ℹ️ Could not read the export list beforehand; matching the new file by time instead.")


    # use the copy of the export window that is actually on screen (pages can hold hidden copies)
    dfr, radio = await B.find_in_frames(page, "#historyDataRadio", timeout=30, need_size=True)
    if not radio:
        dfr, radio = await B.find_in_frames(page, "#historyDataRadio", timeout=5)
    if not radio:
        raise ExportError("The export window did not open (History Data option not found).")
    fr = dfr
    await notify("👉 History Data")
    await radio.evaluate("e => { e.checked = true; e.click(); }")
    await asyncio.sleep(STEP_WAIT)
    pfr, _ = await B.find_in_frames(page, "#inputstartTimePicker", timeout=20, need_size=True)
    if not pfr:   # the date row did not appear: call the page's own function, then look again
        await _js(fr, "() => { if (typeof showDateTimePicker === 'function') showDateTimePicker(); }")
        await asyncio.sleep(2)
        pfr, _ = await B.find_in_frames(page, "#inputstartTimePicker", timeout=10, need_size=True)
    if not pfr:
        raise ExportError("The Start/End Time boxes did not appear after choosing History Data.")
    fr = pfr

    end = now_fn().replace(second=0, microsecond=0)
    start = end - timedelta(hours=window_h)
    shown = await _set_dates(page, fr, start, end)
    await notify(f"🗓 Period: {shown.get('startTimePicker')} → {shown.get('endTimePicker')}")
    await _js(fr, "() => { const s = document.getElementById('dataTypeSelect'); if (s) { s.value = '0'; "
                  "s.dispatchEvent(new Event('change', {bubbles: true})); } }")

    # wells: the "Check/Uncheck All" box toggles, so click until the count reads N/N
    wells = []
    for _ in range(4):
        txt = await _js(fr, "() => (document.getElementById('selectedExportWellListCountSpan') || {}).innerText || ''")
        sel, total = parse_count(txt)
        if total and sel == total:
            break
        await _js(fr, "() => document.getElementById('checkAllExportWellListCheckbox').click()")
        await asyncio.sleep(1.5)
    txt = await _js(fr, "() => (document.getElementById('selectedExportWellListCountSpan') || {}).innerText || ''")
    sel, total = parse_count(txt)
    if not total or sel != total:
        raise ExportError(f"Could not tick all wells (count shows '{txt}').")
    wells = await _js(fr, "() => [...document.querySelectorAll('#exportWellListTableBody input[name=wellList]')]"
                          ".map(i => i.getAttribute('wellname') || i.value)")
    await notify(f"✅ Wells ticked: {sel}/{total}")

    tag_txt = await _js(fr, "() => (document.getElementById('selectedExportTagAliasCountSpan') || {}).innerText || ''")
    n_tags, _ = parse_count(tag_txt)
    if not khalda and n_tags == 0:
        raise ExportError("No parameters are ticked in the export window.")
    if khalda and n_tags != EXPECTED_TAGS:
        warnings.append(f"Selected parameters count is {tag_txt.strip()} (expected {EXPECTED_TAGS}); "
                        f"someone may have changed the export selection.")
        await notify("⚠️ " + warnings[-1])

    await _js(fr, "() => { const r = document.getElementById('excelExportRadioButton'); r.checked = true; r.click(); }")
    await asyncio.sleep(1)

    direct = asyncio.get_running_loop().create_future()

    def _on_dl(dl):
        if not direct.done():
            direct.set_result(dl)

    page.on("download", _on_dl)
    try:
        clicked_at = now_fn()
        ok = await _js(fr, """() => { const dlg = document.getElementById('exportSelectionDialog').closest('.ui-dialog');
            const b = [...dlg.querySelectorAll('.ui-dialog-buttonpane button')]
                .find(x => x.innerText.trim().toLowerCase() === 'export');
            if (!b) return false; b.click(); return true; }""")
        if not ok:
            raise ExportError("The 'Export' button in the export window was not found.")
        await notify("📤 Export requested; waiting for ProductionLink to build the file...")
        await asyncio.sleep(3)
        # "Export Notification" popup for big exports: press OK
        if await click_export_ok(page):
            await notify("👌 Export Notification closed (file is built in the background)")

        zip_path = None
        waited = 3
        while not direct.done() and waited < first_look:
            await asyncio.sleep(5)
            waited += 5
        while zip_path is None:
            if direct.done():                         # the file came by itself, early or late
                dl = await direct
                zip_path = os.path.join(out_dir, dl.suggested_filename or "export.zip")
                await dl.save_as(zip_path)
                break
            sfr = await _open_status(B, page, notify)
            rows = await _read_status_rows(sfr)
            idx = pick_status_row(rows, file_prefix(company), clicked_at, known_names)
            if idx == "failed":
                raise ExportError("ProductionLink reports the export as failed.")
            if idx is not None:
                await notify(f"📥 Export ready ({rows[idx]['name']}); downloading...")
                _, img = await B.find_in_frames(page, f'td#{rows[idx].get("dl") or f"downloladStatusTd{idx}"} img', timeout=10)
                if not img:
                    raise ExportError("Download icon in Export Status was not found.")
                async with page.expect_download(timeout=120000) as info:
                    await B.click(img)
                dl = await info.value
                zip_path = os.path.join(out_dir, dl.suggested_filename or rows[idx]["name"] + ".zip")
                await dl.save_as(zip_path)
                await _close_status_dialog(sfr)
                break
            await _close_status_dialog(sfr)
            if direct.done():
                continue
            if waited >= max_wait:
                other = [r["name"] for r in rows if r["name"] not in (known_names or ()) and
                         not is_ours(r["name"], file_prefix(company))] if known_names is not None else []
                raise ExportError(f"The export was not ready after {max_wait // 60} minutes."
                                  + (f" New files with another name: {', '.join(other[:3])}" if other else ""))
            await notify(f"⏳ Not ready yet ({rows[0]['status'] if rows else 'no rows'}) — {waited // 60} min so far, "
                         f"waiting up to {max_wait // 60} min")
            await asyncio.wait({direct}, timeout=STATUS_POLL)
            waited += STATUS_POLL + 5
    finally:
        try:
            page.remove_listener("download", _on_dl)
        except Exception:
            pass

    await asyncio.sleep(2)
    await notify(f"✅ Downloaded {os.path.basename(zip_path)}")
    return zip_path, wells, tag_txt, warnings
