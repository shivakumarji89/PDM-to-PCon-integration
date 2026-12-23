"""Read-only: open Import > OBX dialog and dump its DOM / picker mechanism. Selects no file, imports nothing."""
import logging
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(ROOT / "automation.log", encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("pcon")

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        user_data_dir=str(ROOT / "chrome_profile"), headless=False, viewport={"width": 1440, "height": 900}
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        # log window-level pickers/file input clicks before app scripts run
        page.add_init_script(
            """
            window.__pickerCalls = [];
            for (const n of ['showOpenFilePicker','showSaveFilePicker','showDirectoryPicker'])
              if (window[n]) { const o = window[n].bind(window); window[n] = (...a) => { window.__pickerCalls.push(n); return o(...a); }; }
            const oc = HTMLInputElement.prototype.click;
            HTMLInputElement.prototype.click = function(){ window.__pickerCalls.push('input.click type='+this.type); return oc.apply(this, arguments); };
            """
        )
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        page.get_by_text("New Quote", exact=True).click()
        last, st = "", 0
        for _ in range(60):
            t = page.inner_text("body")
            st = st + 1 if t == last and len(t) > 60 else 0
            last = t
            if st >= 4:
                break
            page.wait_for_timeout(1000)
        page.get_by_role("button").filter(has_text="\U000f0156").click()
        page.wait_for_timeout(1500)
        page.locator('i[data-icon-name="mdi-menu"]').click()
        page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click()
        page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        dlg = page.locator(".ms-Dialog")
        dlg.wait_for(state="visible", timeout=15000)
        log.info("showOpenFilePicker available: %s", page.evaluate("typeof window.showOpenFilePicker"))
        log.info("input[type=file] in page: %d", page.locator("input[type=file]").count())
        log.info("dialog HTML: %s", dlg.first.evaluate("e => e.outerHTML")[:3500])
        # click the drop zone centre, but only observe (no chooser handler, then check what the app called)
        zone = page.get_by_text("Click to select a file or use drag and drop")
        box = zone.bounding_box()
        log.info("drop-zone text box: %s", box)
        zone.click()
        page.wait_for_timeout(3000)
        log.info("picker calls after click: %s", page.evaluate("window.__pickerCalls"))
        log.info("input[type=file] after click: %d", page.locator("input[type=file]").count())
    finally:
        ctx.close()
