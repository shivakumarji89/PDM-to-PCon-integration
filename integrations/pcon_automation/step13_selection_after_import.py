"""Step 13 (read-only inspection): import the 216-article Konzert NoTop Euro OBX into a NEW disposable quote, then WITHOUT clicking any
article, pressing Ctrl+A or opening Article Selector, inspect the application's real selection state, scroll both lists, open the
three-dot menu and report whether 'Update articles' is enabled. Never clicks Update articles. No save/delete/export."""
import base64
import hashlib
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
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
REPORT = ROOT / "step13_selection_report.json"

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
EXPECTED = len(ET.fromstring(data).find("items").findall("bskArticle"))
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
# For every row-like element (text starts with a row number, height 20-130px) inside scroller #idx: number + every selection-ish signal.
ROW_SIGNALS_JS = """
(idx) => {
  const root = document.querySelector(`[data-pw-scroll="${idx}"]`); const out = [];
  for (const e of root.querySelectorAll('*')) {
    const t = (e.innerText || '').trim(); const m = t.match(/^(\\d+)\\b/);
    if (!m) continue;
    const r = e.getBoundingClientRect(); if (r.height < 20 || r.height > 130) continue;
    const cs = getComputedStyle(e);
    out.push({n: +m[1], tag: e.tagName, role: e.getAttribute('role'), cls: String(e.className).slice(0, 90),
      ariaSel: e.getAttribute('aria-selected'), ariaChk: e.getAttribute('aria-checked'), bg: cs.backgroundColor,
      bl: cs.borderLeftWidth + ' ' + cs.borderLeftColor, h: Math.round(r.height)});
  } return out; }
"""
ROW_NUM = re.compile(r"^\d+")


def scroll_collect(page, idx, label, store):
    """Scroll scroller idx top to bottom; at each step record the row signals of the rows rendered at that moment."""
    loc = page.locator(f'[data-pw-scroll="{idx}"]')
    loc.evaluate("e => e.scrollTop = 0")
    page.wait_for_timeout(600)
    steps, prev, at_bottom = 0, -1, 0
    while steps < 800:
        for r in page.evaluate(ROW_SIGNALS_JS, idx):
            store.setdefault(r["n"], set()).add((r["tag"], r["role"], r["cls"], r["ariaSel"], r["ariaChk"], r["bg"], r["bl"]))
        top, ch, sh = loc.evaluate("e => [e.scrollTop, e.clientHeight, e.scrollHeight]")
        if top + ch >= sh - 2 or top == prev:
            at_bottom += 1
            if at_bottom >= 3:
                break
            page.wait_for_timeout(1200)
            continue
        at_bottom, prev = 0, top
        loc.evaluate("e => e.scrollTop = e.scrollTop + e.clientHeight * 0.35")
        page.wait_for_timeout(400)
        steps += 1
    loc.evaluate("e => e.scrollTop = 0")
    log.info("%s: scrolled in %d steps, saw %d distinct row numbers", label, steps + 1, len(store))
    return steps + 1


report = {"captured": datetime.now().isoformat(timespec="seconds"), "expected": EXPECTED}

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            stop("not authenticated")
        # Safety: only proceed from the Home screen; never discard an unexpected quote.
        body0 = page.inner_text("body")
        if "New Quote" not in body0 or dialogs(page):
            stop(f"unexpected start state (no New Quote entry or dialog open): {dialogs(page)} / {body0[:200]!r}")
        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        page.wait_for_timeout(3000)
        close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        log.info("close buttons: %d; dialogs: %s", close.count(), dialogs(page))
        if close.count() > 1:
            stop(f"close button count {close.count()}")
        if close.count() == 1:
            close.click()
        page.wait_for_timeout(1500)
        if "No articles yet" not in page.inner_text("body") and "Standard Storage" in page.inner_text("body"):
            stop("new quote is not empty - refusing to import into it")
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
        report["import_seconds"] = round(time.time() - t0, 1)
        log.info("import settled in %.1fs", report["import_seconds"])
        totals = re.search(r"Net Value for Item:[^\n]*", last)
        report["quote_totals"] = totals.group(0).replace("\xa0", " ") if totals else None
        log.info("quote totals: %r", report["quote_totals"])
        shot(page, "s13_after_import")

        # ---- inspect immediately: nothing clicked yet
        report["active_element"] = page.evaluate("() => { const a = document.activeElement; return a ? a.tagName + '.' + String(a.className).slice(0, 80) : null }")
        log.info("activeElement right after import: %s", report["active_element"])
        scrollers = page.evaluate(SCROLLERS_JS)
        for s in scrollers:
            log.info("scroller: %s", s)
        grid_c = [s for s in scrollers if s["pipes"] >= 3]
        outline_c = [s for s in scrollers if s["pipes"] == 0 and s["w"] < 320]
        if not grid_c or not outline_c:
            stop("grid/outline scrollers not found")
        gi = max(grid_c, key=lambda s: s["sh"])["i"]
        oi = outline_c[0]["i"]

        # Header/selection text hints (counts like '216 selected')
        hints = re.findall(r"[^\n]*(?:selected|Selected|selection|Selection)[^\n]*", last)
        report["selection_text_hints"] = hints[:10]
        log.info("selection text hints in body: %s", hints[:10])

        grid_sig, out_sig = {}, {}
        report["grid_steps"] = scroll_collect(page, gi, "grid", grid_sig)
        report["outline_steps"] = scroll_collect(page, oi, "outline", out_sig)
        shot(page, "s13_after_scroll_back_top")

        def tally(sig):
            c = Counter()
            for n, variants in sig.items():
                for v in variants:
                    c[v] += 1
            return [{"count": k, "tag": v[0], "role": v[1], "cls": v[2], "ariaSelected": v[3], "ariaChecked": v[4], "bg": v[5], "borderLeft": v[6]} for v, k in c.most_common(12)]

        report["grid_signal_tally"] = tally(grid_sig)
        report["outline_signal_tally"] = tally(out_sig)
        report["grid_rows_seen"] = len(grid_sig)
        report["outline_rows_seen"] = len(out_sig)
        n_aria = sum(1 for sig in (grid_sig, out_sig) for vs in sig.values() if any(v[3] == "true" for v in vs))
        report["rows_with_aria_selected_true"] = n_aria
        for k in ("grid_signal_tally", "outline_signal_tally"):
            for row in report[k]:
                log.info("%s: %s", k, row)
        log.info("rows with aria-selected=true: %d", n_aria)

        # Properties tab: view only (a single-vs-multi selection normally changes it)
        props = page.get_by_role("tab", name="Properties")
        if props.count() >= 1:
            props.first.click()
            page.wait_for_timeout(2000)
            ptxt = page.inner_text("body")
            report["properties_tab_text"] = ptxt[:1500]
            log.info("Properties tab text: %r", ptxt[:800])
            shot(page, "s13_properties_tab")
            art = page.get_by_role("tab", name="Article List")
            if art.count() >= 1:
                art.first.click()
                page.wait_for_timeout(1500)

        # ---- three-dot menu (open only)
        dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
        log.info("three-dot buttons: %d", dots.count())
        if dots.count() != 1:
            stop("three-dot button not unique")
        dots.click()
        page.wait_for_timeout(1500)
        upd = page.get_by_role("menuitem", name="Update articles")
        report["update_matches"] = upd.count()
        if upd.count() == 1:
            report["update_enabled"] = upd.is_enabled()
            report["update_aria_disabled"] = upd.get_attribute("aria-disabled")
        log.info("Update articles matches=%d enabled=%s aria-disabled=%r", upd.count(), report.get("update_enabled"), report.get("update_aria_disabled"))
        shot(page, "s13_menu_open")
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        report["done"] = True
        log.info("DONE. Nothing clicked in the lists; Update articles NOT clicked.")
    finally:
        REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        ctx.close()
