"""Step 5: import the single test OBX through Menu > Import > pCon Article list (OBX). One attempt, no retries.
Does not click Update articles, Save, Delete or Export."""
import logging
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
PROFILE = ROOT / "chrome_profile"
SHOTS = ROOT / "screenshots"
SHOTS.mkdir(exist_ok=True)
OBX = Path(r"C:\Users\siaoca\Desktop\1_Dalby_Circular_Table_Euro.obx")

MDI_CLOSE = "\U000f0156"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(ROOT / "automation.log", encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("pcon")


def shot(page, name):
    path = SHOTS / f"{datetime.now():%H%M%S}_{name}.png"
    page.screenshot(path=str(path))
    log.info("screenshot %s", path)


def wait_stable_text(page, minimum=60, rounds=4, tries=60):
    last, stable = "", 0
    for _ in range(tries):
        text = page.inner_text("body")
        stable = stable + 1 if text == last and len(text) > minimum else 0
        last = text
        if stable >= rounds:
            return last
        page.wait_for_timeout(1000)
    log.warning("text never stabilised")
    return last


def dialogs(page):
    out = []
    for sel in ("[role=dialog]", "[role=alertdialog]", ".ms-Dialog", ".ms-Modal", ".ms-MessageBar"):
        els = page.locator(sel)
        for i in range(els.count()):
            if els.nth(i).is_visible():
                out.append((sel, els.nth(i).inner_text()[:500]))
    return out


def stop(msg):
    log.error("STOP: %s", msg)
    raise SystemExit(1)


if not OBX.is_file():
    stop(f"OBX missing: {OBX}")
log.info("OBX file: %s (%d bytes, mtime %s) - will not be modified", OBX, OBX.stat().st_size, datetime.fromtimestamp(OBX.stat().st_mtime))

with sync_playwright() as p:
    context = p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900}
    )
    page = context.pages[0] if context.pages else context.new_page()
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            stop("not authenticated")

        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        if close.count() != 1:
            stop(f"close button count {close.count()}")
        close.click()
        page.wait_for_timeout(1500)
        if page.get_by_placeholder("Search").is_visible():
            stop("B2B popup still open")
        log.info("Workspace ready, popup closed. Body: %r", page.inner_text("body")[:200])

        page.locator('i[data-icon-name="mdi-menu"]').click()
        page.wait_for_timeout(1500)
        imp = page.get_by_text("Import", exact=True)
        if imp.count() != 1:
            stop(f"Import locator count {imp.count()}")
        imp.click()
        page.wait_for_timeout(1500)
        shot(page, "s5_import_submenu")
        log.info("Body after Import click: %r", page.inner_text("body")[-500:])

        obx_item = page.get_by_text("pCon Article list (OBX)", exact=True)
        log.info("'pCon Article list (OBX)' exact matches: %d", obx_item.count())
        if obx_item.count() != 1:
            stop("OBX submenu entry not uniquely identified; see s5_import_submenu screenshot")

        shot(page, "s5_before_import")
        t0 = time.time()
        obx_item.click()
        zone_text = page.get_by_text("Click to select a file or use drag and drop")
        zone_text.wait_for(state="visible", timeout=15000)
        if zone_text.count() != 1:
            stop(f"drop zone text count {zone_text.count()}")
        shot(page, "s5_import_dialog")
        log.info("Import dialog open: %s", dialogs(page))
        try:
            with page.expect_file_chooser(timeout=15000) as fc:
                zone_text.click()  # centre of the text inside the drop zone
        except PWTimeout:
            shot(page, "s5_no_file_chooser")
            log.info("Visible dialogs: %s", dialogs(page))
            stop("no file chooser appeared after clicking the drop zone")
        chooser = fc.value
        log.info("File chooser opened (multiple=%s)", chooser.is_multiple)
        if chooser.is_multiple:
            stop("unexpected multi-file chooser")
        if OBX.name != "1_Dalby_Circular_Table_Euro.obx" or not OBX.is_file():
            stop("selected filename mismatch")
        log.info("Selecting file: %s", OBX)
        chooser.set_files(str(OBX))
        log.info("File selected, waiting for import to finish")

        # content-based wait: article list leaves the empty state, no dialog/spinner pending, text stable
        deadline = time.time() + 180
        last, stable, seen_dialog = "", 0, False
        while time.time() < deadline:
            d = dialogs(page)
            if d and not seen_dialog:
                seen_dialog = True
                log.warning("Dialog/message visible: %s", d)
                shot(page, "s5_dialog")
            text = page.inner_text("body")
            empty = "No articles yet" in text
            stable = stable + 1 if (text == last and not empty) else 0
            last = text
            if stable >= 5:
                break
            page.wait_for_timeout(1000)
        elapsed = time.time() - t0
        shot(page, "s5_after_import")
        if seen_dialog or dialogs(page):
            log.warning("Final dialogs: %s", dialogs(page))
        if "No articles yet" in last:
            log.error("Article list still empty after %.1fs (import produced nothing or timed out)", elapsed)
        else:
            log.info("Import settled after %.1fs", elapsed)

        # record article list contents
        for role in ("row", "gridcell"):
            els = page.get_by_role(role)
            log.info("%s count: %d", role, els.count())
        rows = page.get_by_role("row")
        for i in range(min(rows.count(), 60)):
            r = rows.nth(i)
            if r.is_visible():
                log.info("row[%d]: %r", i, r.inner_text().replace("\n", " | ")[:400])
        log.info("Body text after import: %r", last[:2500])
    finally:
        context.close()
