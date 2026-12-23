"""Step 12 (Article Selector > Select; no Add/Remove/Update)
Orig step 11 doc: (preparation only): import Konzert_Storage_Lower_Storage_NoTop_Euro.obx (216 articles), save a full baseline,
verify Ctrl+A selects every article, open the three-dot menu and check Update articles is enabled. STOPS before clicking it.
No save / delete / export / currency or configuration changes."""
import base64
import hashlib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
PROFILE = ROOT / "chrome_profile"
SHOTS = ROOT / "screenshots"
SHOTS.mkdir(exist_ok=True)
FILENAME = "Konzert_Storage_Lower_Storage_NoTop_Euro.obx"
MDI_CLOSE = "\U000f0156"
MDI_MENU = 'i[data-icon-name="mdi-menu"]'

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


def stop(msg):
    log.error("STOP: %s", msg)
    raise SystemExit(1)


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
    for sel in ("[role=dialog]", "[role=alertdialog]", ".ms-Dialog", ".ms-MessageBar"):
        els = page.locator(sel)
        for i in range(els.count()):
            if els.nth(i).is_visible():
                out.append((sel, els.nth(i).inner_text()[:600]))
    return out


manifest = json.loads((ROOT / "manifest" / "manifest.json").read_text(encoding="utf-8"))
entry = next(f for f in manifest["files"] if f["filename"] == FILENAME)
SRC = Path(entry["full_path"])
data = SRC.read_bytes()
if hashlib.sha256(data).hexdigest() != entry["sha256"]:
    stop("hash differs from manifest")
top = ET.fromstring(data).find("items").findall("bskArticle")
EXPECTED = len(top)
expected_finals = [(a.find("artNr[@type='final']").text if a.find("artNr[@type='final']") is not None else None) for a in top]
log.info("Source %s: %d bytes, %d top-level articles expected", SRC, len(data), EXPECTED)

DROP_JS = """
async ({b64, name}) => {
  const bin = atob(b64); const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const file = new File([bytes], name, {type: 'application/octet-stream', lastModified: Date.now()});
  const dt = new DataTransfer(); dt.items.add(file);
  const zone = document.querySelector('.ms-Dialog [class*=dropzone-]');
  if (!zone) return {ok: false, why: 'no dropzone'};
  const fire = t => zone.dispatchEvent(new DragEvent(t, {bubbles: true, cancelable: true, dataTransfer: dt}));
  fire('dragenter'); fire('dragover'); fire('drop');
  return {ok: true, files: dt.files.length, fileName: dt.files[0].name, size: dt.files[0].size};
}
"""
SCROLLERS_JS = """
() => [...document.querySelectorAll('*')].filter(e => {
  const s = getComputedStyle(e);
  return (s.overflowY === 'auto' || s.overflowY === 'scroll') && e.scrollHeight > e.clientHeight + 30 && e.clientHeight > 100;
}).map((e, i) => { e.setAttribute('data-pw-scroll', i);
  const t = e.innerText || '';
  return {i, cls: e.className.toString().slice(0, 80), sh: e.scrollHeight, ch: e.clientHeight, w: e.clientWidth, pipes: t.split(' | ').length - 1, lead: t.slice(0, 50)}; })
"""
SELECTED_JS = """
() => { const out = [];
  for (const e of document.querySelectorAll('*')) {
    const c = (e.className && e.className.toString()) || '';
    if (/selected/i.test(c) || e.getAttribute('aria-selected') === 'true')
      out.push({c: c.slice(0, 60), t: (e.innerText || '').trim().slice(0, 40), tag: e.tagName});
  } return out; }
"""
ROW_RE = re.compile(r"\n(\d+)\n([^\n]+)\n([^\n|]+) \| ([^\n|]+) \| ([^\n]+)\n([\d,\.]+)\n([\d,\.]+)\n")


def scroll_all(page, idx, fn):
    """Scroll scroller #idx top to bottom, call fn(text) at each position; returns number of steps."""
    loc = page.locator(f'[data-pw-scroll="{idx}"]')
    loc.evaluate("e => e.scrollTop = 0")
    page.wait_for_timeout(500)
    steps, prev_top, at_bottom = 0, -1, 0
    while steps < 800:
        fn(loc.inner_text())
        top, ch, sh = loc.evaluate("e => [e.scrollTop, e.clientHeight, e.scrollHeight]")
        if top + ch >= sh - 2 or top == prev_top:
            at_bottom += 1  # the list may grow as pages render: give it three more reads at the bottom
            if at_bottom >= 3:
                break
            page.wait_for_timeout(1200)
            continue
        at_bottom = 0
        prev_top = top
        loc.evaluate("e => e.scrollTop = e.scrollTop + e.clientHeight * 0.35")
        page.wait_for_timeout(450)
        steps += 1
    return steps + 1


def selected_numbers(page):
    nums = set()
    for it in page.evaluate(SELECTED_JS):
        m = re.match(r"^(\d+)\b", it["t"])
        if m:
            nums.add(int(m.group(1)))
    return nums



with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            stop("not authenticated")
        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        page.wait_for_timeout(3000)
        shot(page, "s12_new_quote")
        close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        log.info("close buttons: %d; dialogs: %s", close.count(), dialogs(page))
        if close.count() > 1:
            stop(f"close button count {close.count()}")
        if close.count() == 1:
            close.click()
        page.wait_for_timeout(1500)
        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click()
        page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        page.locator(".ms-Dialog").wait_for(state="visible", timeout=15000)
        t0 = time.time()
        res = page.evaluate(DROP_JS, {"b64": base64.b64encode(data).decode(), "name": SRC.name})
        log.info("drop dispatched: %s", res)
        if not res.get("ok"):
            stop("drop failed")
        last, stable = "", 0
        while time.time() < t0 + 360:
            text = page.inner_text("body")
            d = dialogs(page)
            stable = stable + 1 if (text == last and "No articles yet" not in text and not d) else 0
            last = text
            if stable >= 8:
                break
            page.wait_for_timeout(1000)
        if stable < 8:
            stop("import did not settle")
        log.info("import settled in %.1fs", time.time() - t0)
        shot(page, "s12_after_import")

        # ---- Article Selector
        btn = page.locator("button").filter(has=page.locator('i[data-icon-name="mdi-checkbox-multiple-marked-outline"]'))
        log.info("Article Selector buttons: %d", btn.count())
        if btn.count() != 1:
            stop("Article Selector button not unique")
        btn.click()
        page.wait_for_timeout(2500)
        shot(page, "s12_selector_dialog")
        d = dialogs(page)
        log.info("dialogs after opening selector: %s", d)
        if not d:
            stop("no dialog detected after clicking Article Selector")
        dlg = page.locator(".ms-Dialog:visible, [role=dialog]:visible").first
        log.info("dialog text: %r", dlg.inner_text())
        for el in dlg.locator("input, select, textarea, [role=combobox]").all():
            log.info("field: tag=%s type=%s placeholder=%r aria=%r value=%r", el.evaluate("e=>e.tagName"), el.get_attribute("type"), el.get_attribute("placeholder"), el.get_attribute("aria-label"), el.input_value() if el.evaluate("e=>e.tagName") in ("INPUT","TEXTAREA") else None)
        for b in dlg.locator("button").all():
            log.info("dialog button: text=%r disabled=%s aria-disabled=%r", b.inner_text().strip(), b.is_disabled(), b.get_attribute("aria-disabled"))
        sel_btn = dlg.get_by_role("button", name="Select", exact=True)
        log.info("Select button matches: %d", sel_btn.count())
        if sel_btn.count() != 1 or not sel_btn.is_enabled():
            stop("Select button not unique/enabled - dialog captured for review")

        sel_btn.click()
        log.info("clicked Select once")
        page.wait_for_timeout(3000)
        shot(page, "s12_after_select")
        d2 = dialogs(page)
        log.info("dialogs after Select: %s", d2)
        if d2 and any("Select" in x[1] and "Folder" in x[1] for x in d2):
            log.info("selector dialog still open; not clicking anything else")
        body = page.inner_text("body")
        log.info("body tail after Select: %r", body[-600:])

        scrollers = page.evaluate(SCROLLERS_JS)
        grid_c = [s for s in scrollers if s["pipes"] >= 3]
        outline_c = [s for s in scrollers if s["pipes"] == 0 and s["w"] < 320]
        union_g, union_o = set(), set()
        if grid_c:
            gi = max(grid_c, key=lambda s: s["sh"])["i"]
            scroll_all(page, gi, lambda _: union_g.update(selected_numbers(page)))
            page.locator(f'[data-pw-scroll="{gi}"]').evaluate("e => e.scrollTop = 0")
        if outline_c:
            oi = outline_c[0]["i"]
            scroll_all(page, oi, lambda _: union_o.update(selected_numbers(page)))
            page.locator(f'[data-pw-scroll="{oi}"]').evaluate("e => e.scrollTop = 0")
        union = union_g | union_o
        log.info("SELECTED after Select: grid=%d outline=%d union=%d expected=%d", len(union_g), len(union_o), len(union), EXPECTED)
        log.info("not detected as selected: %d %s", EXPECTED - len(union), sorted(set(range(1, EXPECTED + 1)) - union)[:30])
        shot(page, "s12_selected_top")

        if dialogs(page):
            log.info("dialog still open; closing is not done by script. Menu check skipped.")
        else:
            dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
            if dots.count() != 1:
                stop("three-dot button not unique")
            dots.click()
            page.wait_for_timeout(1500)
            upd = page.get_by_role("menuitem", name="Update articles")
            log.info("Update articles matches=%d", upd.count())
            if upd.count() == 1:
                log.info("Update articles enabled=%s aria-disabled=%r", upd.is_enabled(), upd.get_attribute("aria-disabled"))
            shot(page, "s12_menu_after_select")
            page.keyboard.press("Escape")
        log.info("DONE. Add/Remove/Update articles NOT clicked.")
    finally:
        ctx.close()
