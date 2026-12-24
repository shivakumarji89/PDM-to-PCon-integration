"""Step 3: click New Quote and capture the empty quote workspace. Nothing else is clicked."""
import logging
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
PROFILE = ROOT / "chrome_profile"
SHOTS = ROOT / "screenshots"
SHOTS.mkdir(exist_ok=True)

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


with sync_playwright() as p:
    context = p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE),
        headless=False,
        viewport={"width": 1440, "height": 900},
    )
    page = context.pages[0] if context.pages else context.new_page()
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            log.error("Session not authenticated - stopping.")
            raise SystemExit(1)

        target = page.get_by_text("New Quote", exact=True)
        count = target.count()
        log.info("'New Quote' exact-text matches: %d", count)
        if count != 1:
            log.error("Locator not unique - stopping without clicking.")
            shot(page, "newquote_locator_ambiguous")
            raise SystemExit(1)

        t0 = time.time()
        log.info("Clicking New Quote")
        target.click()
        page.wait_for_load_state("networkidle", timeout=60000)
        # networkidle fires while the SPA still shows its spinner; wait for visible text beyond the header to stabilise
        last, stable = "", 0
        for _ in range(60):
            text = page.inner_text("body")
            stable = stable + 1 if text == last and len(text) > 60 else 0
            last = text
            if stable >= 4:
                break
            page.wait_for_timeout(1000)
        else:
            log.warning("Workspace text never stabilised; body text: %r", last[:300])
        log.info("Body text: %r", last[:500])
        log.info("Workspace loaded after %.1fs, URL: %s", time.time() - t0, page.url)
        shot(page, "new_quote_workspace")

        log.info("Page title: %s", page.title())
        for role in ("button", "link", "tab", "menuitem"):
            items = page.get_by_role(role).all()
            labels = []
            for el in items:
                if not el.is_visible():
                    continue
                label = (el.inner_text() or el.get_attribute("aria-label") or el.get_attribute("title") or "").strip().replace("\n", " ")
                labels.append(label[:50])
            log.info("visible %ss (%d): %s", role, len(labels), labels)
        for f in page.frames:
            if f != page.main_frame:
                log.info("iframe: %s", f.url)
    finally:
        context.close()
