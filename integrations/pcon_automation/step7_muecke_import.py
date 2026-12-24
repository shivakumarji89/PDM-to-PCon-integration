"""Step 7: single-file OBX import (drag-and-drop) of Muecke_Tables_GBP.obx, validation, currency and properties inspection,
then probe Menu > Home > New Quote. One attempt, no retry. No Update articles / Save / Delete / Export, no property edits."""
import base64
import hashlib
import json
import logging
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(r"C:\pcon_automation")
PROFILE = ROOT / "chrome_profile"
SHOTS = ROOT / "screenshots"
SHOTS.mkdir(exist_ok=True)
MANIFEST = ROOT / "manifest" / "manifest.json"
FILENAME = "Muecke_Tables_GBP.obx"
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


def txt(el, path):
    n = el.find(path)
    return n.text if n is not None else None


# ---- expected data from the original (read-only)
entry = next((f for f in json.loads(MANIFEST.read_text(encoding="utf-8"))["files"] if f["filename"] == FILENAME), None)
if not entry:
    stop("file not in manifest")
SRC = Path(entry["full_path"])
data = SRC.read_bytes()
if hashlib.sha256(data).hexdigest() != entry["sha256"]:
    stop("hash differs from manifest")
log.info("Source: %s (%d bytes, sha256 matches manifest)", SRC, len(data))

root = ET.fromstring(data)
items = root.find("items")
top = list(items.findall("bskArticle"))
log.info("Top-level bskArticle: %d; all bskArticle incl. nested: %d", len(top), len(list(root.iter("bskArticle"))))
expected = []
for a in top:
    short = next((t.text for d in a.findall("description") if d.get("type") == "short" for t in d.findall("text") if t.get("lang") == "en"), None)
    sale = [p for p in a.findall("itemPrice") if p.get("type") == "sale" and p.get("pd") is None]
    e = {
        "itemType": a.get("itemType"),
        "updateState": a.get("updateState"),
        "manufacturer": (a.find("manufacturer/name[@lang='en']").text if a.find("manufacturer/name[@lang='en']") is not None else None),
        "series": txt(a, "series/name"),
        "base": txt(a, "artNr[@type='base']"),
        "final": txt(a, "artNr[@type='final']"),
        "ofmlvarcode": txt(a, "artNr[@type='ofmlvarcode']"),
        "short_en": short,
        "qty": a.get("quantity") or txt(a, "quantity"),
        "sale_price": [(p.get("currency"), p.get("value")) for p in sale],
        "children": len(a.findall(".//bskArticle")),
    }
    expected.append(e)
    log.info("expected[%d]: %s", len(expected), e)
log.info("child element tags of first article: %s", sorted({c.tag for c in top[0]}))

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
  return {ok: true, cls: zone.className, files: dt.files.length, fileName: dt.files[0].name, size: dt.files[0].size};
}
"""

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900}
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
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
            stop("popup still open")
        log.info("Workspace ready")

        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click()
        page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        page.locator(".ms-Dialog").wait_for(state="visible", timeout=15000)
        if page.locator(".ms-Dialog [class*=dropzone-]").count() != 1:
            stop("drop zone not unique")
        shot(page, "s7_before_drop")

        t0 = time.time()
        res = page.evaluate(DROP_JS, {"b64": base64.b64encode(data).decode(), "name": SRC.name})
        log.info("drop dispatched: %s", res)
        if not res.get("ok"):
            stop("drop zone not found")

        deadline, last, stable, seen = time.time() + 120, "", 0, []
        while time.time() < deadline:
            text = page.inner_text("body")
            d = dialogs(page)
            if d and d != seen:
                seen = d
                log.info("dialogs now: %s", d)
                shot(page, "s7_dialog_state")
            stable = stable + 1 if (text == last and "No articles yet" not in text and not d) else 0
            last = text
            if stable >= 5:
                break
            page.wait_for_timeout(1000)
        elapsed = time.time() - t0
        shot(page, "s7_after_import")
        log.info("Import settled=%s after %.1fs; remaining dialogs: %s", stable >= 5, elapsed, dialogs(page))
        if "No articles yet" in last:
            stop("article list still empty - import not accepted")
        log.info("Body text: %r", last[:6000])

        for e in expected:
            key = e["final"] or e["base"]
            log.info("check %s: base=%s final=%s short=%s", key, bool(e["base"] and e["base"] in last), bool(e["final"] and e["final"] in last), bool(e["short_en"] and e["short_en"] in last))

        # ---- Header Data: quote currency (navigation only)
        page.get_by_role("tab", name="Header Data").click()
        page.wait_for_timeout(2500)
        shot(page, "s7_header_data")
        log.info("Header Data text: %r", page.inner_text("body")[:2500])
        for sel in ("input", "select", "[role=combobox]"):
            els = page.locator(sel)
            for i in range(min(els.count(), 40)):
                el = els.nth(i)
                if el.is_visible():
                    try:
                        log.info("header %s[%d] aria=%r value=%r text=%r", sel, i, el.get_attribute("aria-label"), el.input_value() if sel == "input" else None, el.inner_text()[:60])
                    except Exception:
                        pass

        # ---- Article List again + Properties of representative articles (read-only)
        page.get_by_role("tab", name="Article List").first.click()
        page.wait_for_timeout(2000)
        prop_tab = page.get_by_role("tab", name="Properties")
        log.info("Properties tab count: %d", prop_tab.count())
        prop_tab.click()
        page.wait_for_timeout(1500)
        shot(page, "s7_properties_tab_no_selection")
        log.info("Properties (current selection) text: %r", page.inner_text("body")[-1500:])
        # select first, middle, last article in the left outline (selection only)
        outline = page.get_by_text("Mueck", exact=False)
        log.info("elements matching 'Mueck': %d", outline.count())
        page.get_by_role("tab", name="Article List").last.click()
        page.wait_for_timeout(1000)
        rows = page.locator("[class*=row], [role=row]")
        log.info("row-like elements: %d", rows.count())
        for idx in (1, 6, 12):
            cell = page.get_by_text(f"{idx}\u00a0", exact=False).first
            try:
                cell.click(timeout=5000)
                page.wait_for_timeout(1500)
                page.get_by_role("tab", name="Properties").click()
                page.wait_for_timeout(1500)
                shot(page, f"s7_properties_item{idx}")
                log.info("Properties item %d text: %r", idx, page.inner_text("body")[-1800:])
                page.get_by_role("tab", name="Article List").last.click()
                page.wait_for_timeout(800)
            except Exception as ex:
                log.warning("could not inspect item %d: %s", idx, ex)

        # ---- next-quote workflow probe: Menu > Home. Stop on any dialog.
        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1000)
        home = page.get_by_text("Home", exact=True)
        log.info("'Home' matches: %d", home.count())
        if home.count() != 1:
            stop("Home not unique")
        home.click()
        page.wait_for_timeout(2000)
        shot(page, "s7_home_submenu")
        log.info("After Home click, dialogs: %s; body tail: %r", dialogs(page), page.inner_text("body")[-400:])
        if dialogs(page):
            stop("dialog after Home - awaiting your decision")
        nq = page.get_by_text("New Quote", exact=True)
        log.info("'New Quote' matches after Home: %d", nq.count())
        if nq.count() == 1 and nq.is_visible():
            nq.click()
            page.wait_for_timeout(3000)
            shot(page, "s7_after_home_newquote")
            d = dialogs(page)
            log.info("after New Quote click: dialogs=%s", d)
            if d:
                stop("unsaved-changes (or other) dialog appeared - not choosing any option")
            text = wait_stable_text(page)
            log.info("Workspace after new quote: clean=%s text=%r", "No articles yet" in text, text[:300])
            shot(page, "s7_next_quote_workspace")
        else:
            log.info("Home did not directly expose a unique visible New Quote; stopped for review")
    finally:
        ctx.close()
