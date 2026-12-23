"""Step 2: reuse the persistent profile and report whether the pCon.basket session is authenticated."""
import logging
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
    page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_load_state("networkidle", timeout=30000)
    shot(page, "auth_check")
    log.info("URL after load: %s", page.url)
    if "login" in page.url.lower() or page.get_by_role("button", name="Log in").count():
        log.warning("NOT AUTHENTICATED - log in manually in this window, then rerun.")
        page.wait_for_timeout(120000)
    else:
        log.info("Authenticated session detected.")
        for el in page.get_by_role("button").all()[:40]:
            log.info("button: %r", (el.inner_text() or el.get_attribute("aria-label") or "").strip()[:60])
    context.close()
