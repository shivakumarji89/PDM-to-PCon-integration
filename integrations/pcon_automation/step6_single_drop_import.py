"""Step 6: single-file OBX import via simulated drag-and-drop (Option A). One attempt, no retry.
No Update articles / Save / Delete / Export. Source file is read-only."""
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
FILENAME = "Albini_MiniDesk_EURO.obx"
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
                out.append((sel, els.nth(i).inner_text()[:500]))
    return out


# --- path + expected content from the original file (read-only)
entry = next((f for f in json.loads(MANIFEST.read_text(encoding="utf-8"))["files"] if f["filename"] == FILENAME), None)
if not entry:
    stop("file not in manifest")
SRC = Path(entry["full_path"])
data = SRC.read_bytes()
if hashlib.sha256(data).hexdigest() != entry["sha256"]:
    stop("hash differs from manifest")
log.info("Source: %s (%d bytes, sha256 matches manifest)", SRC, len(data))

root = ET.fromstring(data)
expected = []
for a in root.iter("bskArticle"):
    short = next((t.text for d in a.findall("description") if d.get("type") == "short" for t in d.findall("text") if t.get("lang") == "en"), None)
    expected.append(
        {
            "itemType": a.get("itemType"),
            "base": (a.find("artNr[@type='base']").text if a.find("artNr[@type='base']") is not None else None),
            "final": (a.find("artNr[@type='final']").text if a.find("artNr[@type='final']") is not None else None),
            "short_en": short,
            "qty": a.get("quantity") or (a.find("quantity").text if a.find("quantity") is not None else None),
        }
    )
log.info("Expected %d bskArticle elements:", len(expected))
for e in expected:
    log.info("  expected: %s", e)

DROP_JS = """
async ({b64, name}) => {
  const bin = atob(b64); const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const file = new File([bytes], name, {type: 'application/octet-stream', lastModified: Date.now()});
  const dt = new DataTransfer(); dt.items.add(file);
  const zone = document.querySelector('.ms-Dialog .dropzone-167, .ms-Dialog [class*=dropzone-]');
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

        page.locator('i[data-icon-name="mdi-menu"]').click()
        page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click()
        page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        page.locator(".ms-Dialog").wait_for(state="visible", timeout=15000)
        zone = page.locator(".ms-Dialog [class*=dropzone-]").first
        log.info("drop zone elements: %d, class=%s, box=%s", page.locator(".ms-Dialog [class*=dropzone-]").count(), zone.get_attribute("class"), zone.bounding_box())
        shot(page, "s6_before_drop")

        t0 = time.time()
        res = page.evaluate(DROP_JS, {"b64": base64.b64encode(data).decode(), "name": SRC.name})
        log.info("drop dispatched: %s", res)
        if not res.get("ok"):
            stop("drop zone not found")

        # content-based wait: dialog closes / article list leaves empty state / text stable
        deadline, last, stable, seen = time.time() + 120, "", 0, []
        while time.time() < deadline:
            text = page.inner_text("body")
            d = dialogs(page)
            if d and d != seen:
                seen = d
                log.info("dialogs now: %s", d)
                shot(page, "s6_dialog_state")
            empty = "No articles yet" in text
            stable = stable + 1 if (text == last and not empty and not d) else 0
            last = text
            if stable >= 5:
                break
            page.wait_for_timeout(1000)
        elapsed = time.time() - t0
        shot(page, "s6_after_import")
        accepted = "No articles yet" not in last
        log.info("Import settled=%s after %.1fs; empty state still shown: %s", stable >= 5, elapsed, not accepted)
        log.info("Remaining dialogs: %s", dialogs(page))
        log.info("Body text: %r", last[:3000])

        rows = page.get_by_role("row")
        log.info("row count: %d", rows.count())
        for i in range(min(rows.count(), 40)):
            if rows.nth(i).is_visible():
                log.info("row[%d]: %r", i, rows.nth(i).inner_text().replace("\n", " | ")[:300])

        # compare expected tokens against visible text
        for e in expected:
            log.info("check %s: base in text=%s final in text=%s short_en in text=%s",
                     e["final"] or e["base"], bool(e["base"] and e["base"] in last), bool(e["final"] and e["final"] in last), bool(e["short_en"] and e["short_en"] in last))

        # responsiveness: Home via menu to see whether a clean workspace opens (does not save anything)
        if accepted:
            page.locator('i[data-icon-name="mdi-menu"]').click()
            page.wait_for_timeout(1000)
            shot(page, "s6_menu_after_import")
            log.info("Menu responsive after import. Stopping here; New Quote re-check left for review (unsaved-changes prompt risk).")
    finally:
        ctx.close()
