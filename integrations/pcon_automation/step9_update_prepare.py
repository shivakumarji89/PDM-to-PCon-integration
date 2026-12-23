"""Step 9 (preparation only): import Muecke_Tables_GBP.obx into a new quote, record a baseline for all 12 articles,
then open the toolbar three-dot menu to identify 'Update articles'. Does NOT click Update articles, Save, Delete or Export."""
import base64
import csv
import hashlib
import json
import logging
import re
import time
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


manifest = json.loads((ROOT / "manifest" / "manifest.json").read_text(encoding="utf-8"))
entry = next(f for f in manifest["files"] if f["filename"] == FILENAME)
SRC = Path(entry["full_path"])
data = SRC.read_bytes()
if hashlib.sha256(data).hexdigest() != entry["sha256"]:
    stop("hash differs from manifest")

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


def field(text, label):
    m = re.search(rf"\n{re.escape(label)}\n\t+([^\n]*)", text)
    return m.group(1).strip().replace("\xa0", " ") if m else None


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

        # ---- Phase 1: new quote + import
        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        if close.count() != 1:
            stop(f"close button count {close.count()}")
        close.click()
        page.wait_for_timeout(1500)
        if page.get_by_placeholder("Search").is_visible():
            stop("popup still open")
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
        while time.time() < t0 + 120:
            text = page.inner_text("body")
            d = dialogs(page)
            stable = stable + 1 if (text == last and "No articles yet" not in text and not d) else 0
            last = text
            if stable >= 5:
                break
            page.wait_for_timeout(1000)
        log.info("import settled=%s in %.1fs; dialogs=%s", stable >= 5, time.time() - t0, dialogs(page))
        if stable < 5:
            stop("import did not settle")
        list_text = last
        shot(page, "s9_baseline_list")

        # ---- Phase 2: baseline for all 12 articles
        grid = {}
        for m in re.finditer(r"\n(\d+)\n([^\n]+)\n([^\n|]+) \| ([^\n|]+) \| ([^\n]+)\n([\d,\.]+)\n([\d,\.]+)\n", list_text):
            grid[int(m.group(1))] = {
                "no": int(m.group(1)),
                "description": m.group(2),
                "list_article_number": m.group(3).strip(),
                "manufacturer": m.group(4).strip(),
                "series": m.group(5).strip(),
                "list_sales_price_usd": m.group(6),
                "list_total_price_usd": m.group(7),
            }
        log.info("grid rows parsed: %d", len(grid))
        baseline = []
        for idx in range(1, 13):
            rec = dict(grid.get(idx, {"no": idx}))
            cand = page.get_by_text(re.compile(rf"^\s*{idx}\s+(Dining|Coffee|Side)"))
            vis = [cand.nth(i) for i in range(cand.count()) if cand.nth(i).is_visible()]
            if not vis:
                log.warning("row %d outline entry not found", idx)
                rec["error"] = "outline entry not found"
                baseline.append(rec)
                continue
            vis[0].click()
            deadline = time.time() + 10
            while time.time() < deadline:
                body = page.inner_text("body")
                if rec.get("list_article_number") and f"Article Number\n\t{rec['list_article_number']}" in body:
                    break
                page.wait_for_timeout(500)
            if dialogs(page):
                stop(f"unexpected dialog on row {idx}: {dialogs(page)}")
            cfg_tab = page.get_by_text("Configuration", exact=True)
            cvis = [cfg_tab.nth(i) for i in range(cfg_tab.count()) if cfg_tab.nth(i).is_visible()]
            if cvis:
                cvis[0].click()
                page.wait_for_timeout(2000)
            body = page.inner_text("body")
            m = re.search(r"Characteristics\n.*?(?=\nQuantity\nManufacturer)", body, re.S)
            rec.update(
                {
                    "panel_manufacturer": field(body, "Manufacturer"),
                    "panel_series": field(body, "Series"),
                    "panel_article_number": field(body, "Article Number"),
                    "quantity": field(body, "Quantity"),
                    "price_date": field(body, "Price Date"),
                    "purchase_price": field(body, "Purchase Price"),
                    "base_price": field(body, "baseprice"),
                    "variant_price": field(body, "Variant Price"),
                    "net_value_for_item": field(body, "Net Value for Item"),
                    "currency": "USD" if "USD" in (field(body, "Net Value for Item") or "") else None,
                    "exchange_rate_text": (re.search(r"Prices are based on exchange rates:\n([^\n]+)", body) or [None, None])[1],
                    "short_text": field(body, "Short Text") or (re.search(r"Short Text\n([^\n]+)", body) or [None, None])[1],
                    "long_text": (re.search(r"Long Text\n([^\n]+)", body) or [None, None])[1],
                    "variant_text": (re.search(r"Variant Text\n([^\n]+)", body) or [None, None])[1],
                    "configuration": m.group(0).replace("\xa0", " ").replace("\n", " | ") if m else None,
                    "configuration_tab_visible": bool(cvis),
                }
            )
            baseline.append(rec)
            log.info("baseline %d: %s", idx, {k: v for k, v in rec.items() if k != "long_text"})
            if idx in (1, 6, 12):
                shot(page, f"s9_baseline_row{idx}")
        baseline_doc = {
            "captured": datetime.now().isoformat(timespec="seconds"),
            "source_file": str(SRC),
            "source_sha256": entry["sha256"],
            "quote_totals_text": re.search(r"Net Value for Item:[^\n]*", page.inner_text("body")).group(0).replace("\xa0", " "),
            "articles": baseline,
        }
        (ROOT / "baseline_muecke_before_update.json").write_text(json.dumps(baseline_doc, indent=2, ensure_ascii=False), encoding="utf-8")
        cols = sorted({k for r in baseline for k in r})
        with open(ROOT / "baseline_muecke_before_update.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(baseline)
        log.info("baseline saved: baseline_muecke_before_update.json/.csv")

        # ---- Phase 3: identify Update articles (open menu only; never click an entry)
        page.get_by_text("Article List", exact=True).first.click() if False else None
        cands = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu")
        log.info("toolbar buttons with a menu: %d", cands.count())
        dots = None
        for i in range(cands.count()):
            b = cands.nth(i)
            if b.is_visible():
                log.info("  menu button[%d] text=%r title=%r aria=%r html=%s", i, b.inner_text(), b.get_attribute("title"), b.get_attribute("aria-label"), b.evaluate("e => e.outerHTML")[:400])
                if "\U000f01d9" in b.inner_text():
                    dots = b
        if dots is None:
            stop("three-dot button (mdi-dots-vertical) not found")
        shot(page, "s9_before_opening_menu")
        dots.click()
        page.wait_for_timeout(1500)
        shot(page, "s9_three_dot_menu_open")
        if dialogs(page):
            stop(f"dialog after opening menu: {dialogs(page)}")
        menus = page.locator(".ms-ContextualMenu-container, .ms-ContextualMenu")
        log.info("contextual menus visible: %d", sum(1 for i in range(menus.count()) if menus.nth(i).is_visible()))
        items = page.locator(".ms-ContextualMenu-link, [role=menuitem]:not(.ms-CommandBarItem-link)")
        for i in range(items.count()):
            it = items.nth(i)
            if it.is_visible():
                log.info("menu item[%d]: text=%r title=%r aria=%r disabled=%s class=%s", i, it.inner_text().strip().replace("\n", " "), it.get_attribute("title"), it.get_attribute("aria-label"), it.get_attribute("aria-disabled") or it.get_attribute("disabled"), (it.get_attribute("class") or "")[:100])
        upd = page.get_by_text("Update articles", exact=True)
        log.info("'Update articles' exact matches: %d", upd.count())
        for i in range(upd.count()):
            u = upd.nth(i)
            log.info("  Update[%d] visible=%s html=%s", i, u.is_visible(), u.evaluate("e => e.closest('button,[role=menuitem],a,li') ? e.closest('button,[role=menuitem],a,li').outerHTML : e.outerHTML")[:700])
        mi = page.get_by_role("menuitem", name="Update articles")
        log.info("role=menuitem name='Update articles' matches: %d", mi.count())
        if mi.count() == 1:
            log.info("  aria-disabled=%r title=%r", mi.get_attribute("aria-disabled"), mi.get_attribute("title"))
            mi.hover()
            page.wait_for_timeout(1500)
            shot(page, "s9_update_articles_hover")
            log.info("tooltip/after-hover body tail: %r", page.inner_text("body")[-400:])
        if upd.count() != 1:
            log.warning("could not uniquely identify Update articles; see menu screenshot")
        log.info("Menu text: %r", page.inner_text("body")[-900:])
        page.keyboard.press("Escape")
        page.wait_for_timeout(800)
        log.info("DONE. Update articles NOT clicked. Dialogs now: %s", dialogs(page))
    finally:
        ctx.close()
