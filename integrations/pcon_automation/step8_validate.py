"""Step 8: focused validation. (1) Close-quote Yes + clean fresh quote (disposable test quote only, explicitly approved),
(2) re-import Muecke_Tables_GBP.obx and inspect rows 1/6/12, (3) Header Data currency. No Update articles / Save / Delete / Export,
no config/price/currency changes, no batch. Stops on any unexpected dialog."""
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


manifest = json.loads((ROOT / "manifest" / "manifest.json").read_text(encoding="utf-8"))
entry = next(f for f in manifest["files"] if f["filename"] == FILENAME)
SRC = Path(entry["full_path"])
data = SRC.read_bytes()
if hashlib.sha256(data).hexdigest() != entry["sha256"]:
    stop("hash differs from manifest")
top = ET.fromstring(data).find("items").findall("bskArticle")
expected = []
for a in top:
    sale = [p for p in a.findall("itemPrice") if p.get("type") == "sale" and p.get("pd") is None]
    expected.append(
        {
            "final": txt(a, "artNr[@type='final']"),
            "ofml": txt(a, "artNr[@type='ofmlvarcode']"),
            "varcode": txt(a, "artNr[@type='varcode']"),
            "propVarCode": txt(a, "propVarCode"),
            "gbp": float(sale[0].get("value")) if sale else None,
            "variant_en": next((t.text for d in a.findall("description") if d.get("type") == "variant" for t in d.findall("text") if t.get("lang") == "en"), None),
        }
    )
for i in (1, 6, 12):
    log.info("expected row %d: %s", i, expected[i - 1])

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


def new_quote_from_home(page):
    page.get_by_text("New Quote", exact=True).click()
    wait_stable_text(page)
    close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
    if close.count() == 1 and page.get_by_placeholder("Search").is_visible():
        close.click()
        page.wait_for_timeout(1500)
    if page.get_by_placeholder("Search").is_visible():
        stop("B2B popup still open")


def do_import(page, tag):
    page.locator(MDI_MENU).click()
    page.wait_for_timeout(1000)
    page.get_by_text("Import", exact=True).click()
    page.wait_for_timeout(1000)
    page.get_by_text("pCon Article list (OBX)", exact=True).click()
    page.locator(".ms-Dialog").wait_for(state="visible", timeout=15000)
    if page.locator(".ms-Dialog [class*=dropzone-]").count() != 1:
        stop("drop zone not unique")
    t0 = time.time()
    res = page.evaluate(DROP_JS, {"b64": base64.b64encode(data).decode(), "name": SRC.name})
    log.info("[%s] drop dispatched: %s", tag, res)
    if not res.get("ok"):
        stop("drop failed")
    last, stable = "", 0
    while time.time() < t0 + 120:
        text = page.inner_text("body")
        d = dialogs(page)
        stable = stable + 1 if (text == last and "No articles yet" not in text and not d) else 0
        last = text
        if stable >= 5:
            break
        page.wait_for_timeout(1000)
    log.info("[%s] import settled=%s in %.1fs; dialogs=%s", tag, stable >= 5, time.time() - t0, dialogs(page))
    if stable < 5:
        stop("import did not settle")
    return last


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

        # ===== Task 1: disposable quote -> Home -> New Quote -> Yes
        log.info("=== TASK 1: close-quote test on disposable quote (the earlier browser had already closed, so the state is recreated) ===")
        new_quote_from_home(page)
        text1 = do_import(page, "disposable")
        log.info("disposable quote has %d 'Dining table|Coffee table|Side table' rows in text", len(re.findall(r"(Dining table|Coffee table|Side table)", text1)))
        shot(page, "s8_disposable_quote")

        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1000)
        page.get_by_text("Home", exact=True).click()
        page.wait_for_timeout(1500)
        page.get_by_text("New Quote", exact=True).click()
        page.wait_for_timeout(2500)
        d = dialogs(page)
        shot(page, "s8_close_quote_dialog")
        log.info("dialog before Yes: %s", d)
        if not d or "Close quote?" not in d[0][1]:
            stop("expected 'Close quote?' dialog not as expected")
        page.locator(".ms-Dialog").get_by_role("button", name="Yes", exact=True).click()
        log.info("clicked Yes on Close quote dialog (approved for this disposable quote only)")
        page.wait_for_timeout(3000)
        after_yes = wait_stable_text(page, minimum=20)
        shot(page, "s8_after_yes")
        log.info("after Yes: dialogs=%s url=%s body=%r", dialogs(page), page.url, after_yes[:500])
        if dialogs(page):
            stop("unexpected dialog after Yes")
        # if Yes landed on the home page, create the fresh quote; if it already opened one, use it
        if "No articles yet" not in after_yes and "Open Quote" in after_yes:
            log.info("landed on home page; clicking New Quote")
            new_quote_from_home(page)
        else:
            log.info("Yes opened a new quote workspace directly")
            if page.get_by_placeholder("Search").is_visible():
                page.get_by_role("button").filter(has_text=MDI_CLOSE).click()
                page.wait_for_timeout(1500)
        fresh = wait_stable_text(page)
        shot(page, "s8_fresh_quote")
        leftovers = re.findall(r"(Dining table|Coffee table|Side table|MW\d+|MWCT|MWST)", fresh)
        log.info("fresh quote: empty_state=%s leftover_article_text=%s total_line=%r", "No articles yet" in fresh, leftovers, fresh[-120:])
        if "No articles yet" not in fresh or leftovers:
            stop("fresh quote is not clean")
        log.info("TASK 1 RESULT: Yes closed the quote and a clean fresh quote is open")

        # ===== Task 2: re-import and inspect rows 1, 6, 12
        log.info("=== TASK 2: re-import and inspect ===")
        text2 = do_import(page, "inspect")
        shot(page, "s8_inspect_after_import")
        implied = []
        for e in expected:
            m = re.search(re.escape(e["final"]) + r" \| [^\n]*\n([\d,\.]+)\n([\d,\.]+)", text2)
            if m and e["gbp"]:
                usd = float(m.group(1).replace(",", ""))
                implied.append((e["final"], e["gbp"], usd, round(e["gbp"] / usd, 6)))
        for row in implied:
            log.info("price row final=%s GBP=%.2f displayed_USD=%.2f implied GBP/USD=%.6f", *row)
        log.info("implied rates distinct (6dp): %s", sorted({r[3] for r in implied}))

        for idx in (1, 6, 12):
            e = expected[idx - 1]
            pat = re.compile(rf"^\s*{idx}\s+(Dining|Coffee|Side)")
            cand = page.get_by_text(pat)
            vis = [cand.nth(i) for i in range(cand.count()) if cand.nth(i).is_visible()]
            log.info("row %d outline candidates: %d", idx, len(vis))
            if not vis:
                log.warning("row %d: outline entry not found", idx)
                continue
            vis[0].click()
            page.wait_for_timeout(2000)
            if dialogs(page):
                stop(f"unexpected dialog after selecting row {idx}: {dialogs(page)}")
            panel_all = page.inner_text("body")
            shot(page, f"s8_row{idx}_selected")
            log.info("row %d selected: expected final=%s -> in text=%s", idx, e["final"], e["final"] in panel_all)
            log.info("row %d panel text: %r", idx, panel_all[panel_all.find("Configuration") :][:2200] if "Configuration" in panel_all else panel_all[-1500:])
            for tab in ("Configuration", "Images"):
                cand = page.get_by_text(tab, exact=True)
                vis = [cand.nth(i) for i in range(cand.count()) if cand.nth(i).is_visible()]
                log.info("row %d tab '%s' visible matches: %d", idx, tab, len(vis))
                if vis:
                    vis[0].click()
                    page.wait_for_timeout(2500)
                    if dialogs(page):
                        stop(f"unexpected dialog on {tab}: {dialogs(page)}")
                    body = page.inner_text("body")
                    shot(page, f"s8_row{idx}_{tab.lower()}")
                    log.info("row %d %s text: %r", idx, tab, body[body.find(tab) :][:2000])
                    for key in ("ofml", "varcode", "propVarCode", "variant_en"):
                        v = e.get(key)
                        log.info("row %d %s: source=%r visible in UI=%s", idx, key, v, bool(v) and v in body)
            # return to the default properties view
            cand = page.get_by_text("Properties", exact=True)
            vis = [cand.nth(i) for i in range(cand.count()) if cand.nth(i).is_visible()]
            if vis:
                vis[-1].click()
                page.wait_for_timeout(1000)

        # ===== Task 3: Header Data -> Currency and Taxes (view only)
        log.info("=== TASK 3: currency ===")
        page.get_by_role("tab", name="Header Data").click()
        page.wait_for_timeout(2500)
        sect = page.get_by_text("Currency and Taxes", exact=True)
        log.info("'Currency and Taxes' matches: %d", sect.count())
        if sect.count() >= 1:
            sect.first.click()
            page.wait_for_timeout(2000)
        shot(page, "s8_header_currency")
        body = page.inner_text("body")
        log.info("Header Data text: %r", body[:3000])
        for sel in ("input", "[role=combobox]", "select", "[role=spinbutton]"):
            els = page.locator(sel)
            for i in range(min(els.count(), 40)):
                el = els.nth(i)
                if el.is_visible():
                    try:
                        log.info("header %s[%d] id=%r value=%r text=%r", sel, i, el.get_attribute("id"), el.input_value() if sel == "input" else None, el.inner_text()[:80])
                    except Exception:
                        pass
        if dialogs(page):
            stop(f"unexpected dialog: {dialogs(page)}")
        log.info("DONE: no save/update/delete/export performed")
    finally:
        ctx.close()
