"""Read-only probe: list titles/aria of the Article List bottom-left icon buttons in an empty new quote. No import, no clicks on them."""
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
    ctx = p.chromium.launch_persistent_context(user_data_dir=str(ROOT / "chrome_profile"), headless=False, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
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
        for sel in ("button", "[role=menuitem]", "[role=button]"):
            els = page.locator(sel)
            for i in range(els.count()):
                el = els.nth(i)
                if el.is_visible():
                    box = el.bounding_box()
                    if box and box["y"] > 800:
                        log.info("bottom-left %s[%d] box=%s title=%r aria=%r disabled=%s html=%s", sel, i, box, el.get_attribute("title"), el.get_attribute("aria-label"), el.get_attribute("aria-disabled"), el.evaluate("e => e.outerHTML")[:350])
        log.info("DONE probe")
    finally:
        ctx.close()
