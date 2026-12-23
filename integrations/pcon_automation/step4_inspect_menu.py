"""Step 4 (inspection only): close the B2B Catalog popup, open the hamburger menu, identify the Import entry. Clicks nothing else."""
import logging
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
PROFILE = ROOT / "chrome_profile"
SHOTS = ROOT / "screenshots"
SHOTS.mkdir(exist_ok=True)

MDI_CLOSE = "\U000f0156"  # mdi-close
MDI_MENU = "\U000f035c"  # mdi-menu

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


def describe(el):
    return el.evaluate(
        """e => ({tag: e.tagName, id: e.id, cls: e.className && e.className.toString().slice(0,120),
                  role: e.getAttribute('role'), aria: e.getAttribute('aria-label'), title: e.getAttribute('title'),
                  text: (e.innerText||'').trim().slice(0,60), html: e.outerHTML.slice(0,300)})"""
    )


with sync_playwright() as p:
    context = p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900}
    )
    page = context.pages[0] if context.pages else context.new_page()
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            log.error("Not authenticated - stopping.")
            raise SystemExit(1)

        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        shot(page, "s4_workspace_with_popup")

        # 1. close popup via its X
        popup_title = page.get_by_text("B2B Catalog", exact=True).first
        close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        log.info("close-X candidates: %d", close.count())
        for i in range(close.count()):
            log.info("  close[%d]: %s", i, describe(close.nth(i)))
        if close.count() != 1:
            log.error("Close button not unique - stopping.")
            raise SystemExit(1)
        close.click()
        page.wait_for_timeout(1500)
        still = page.get_by_placeholder("Search").is_visible()
        log.info("Popup search box still visible after close: %s", still)
        shot(page, "s4_popup_closed")
        if still:
            log.error("Popup still open - stopping.")
            raise SystemExit(1)

        # 2. inspect workspace toolbar
        log.info("--- workspace controls (visible) ---")
        for sel in ("button", "[role=menuitem]", "[role=tab]", "[title]", "[aria-label]"):
            els = page.locator(sel)
            for i in range(els.count()):
                el = els.nth(i)
                if el.is_visible():
                    d = describe(el)
                    log.info("%s | tag=%s role=%s aria=%r title=%r text=%r cls=%s", sel, d["tag"], d["role"], d["aria"], d["title"], d["text"], d["cls"])

        # 3. open hamburger
        burger = page.locator("header, .v-app-bar, body").locator(f"xpath=.//*[contains(text(),'{MDI_MENU}')]").first
        log.info("hamburger: %s", describe(burger))
        burger.click()
        page.wait_for_timeout(1500)
        shot(page, "s4_hamburger_open")

        log.info("--- menu entries after opening hamburger ---")
        entries = page.get_by_text("Import")
        log.info("elements containing text 'Import': %d", entries.count())
        for i in range(entries.count()):
            el = entries.nth(i)
            log.info("  Import[%d] visible=%s %s", i, el.is_visible(), describe(el))
        log.info("exact-text 'Import' count: %d", page.get_by_text("Import", exact=True).count())
        log.info("role=menuitem name~Import count: %d", page.get_by_role("menuitem", name="Import").count())
        for role in ("menuitem", "listitem", "option"):
            items = page.get_by_role(role).all()
            log.info("visible %s: %s", role, [i.inner_text().strip().replace("\n", " ")[:40] for i in items if i.is_visible()])
        log.info("menu body text: %r", page.inner_text("body")[:800])
        shot(page, "s4_hamburger_final")
    finally:
        context.close()
