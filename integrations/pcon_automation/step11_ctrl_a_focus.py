"""Step 11 (preparation only): import Konzert_Storage_Lower_Storage_NoTop_Euro.obx (216 articles), save a full baseline,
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
    ctx = p.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900}
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            stop("not authenticated")

        # ---- Phase 1: import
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
        shot(page, "s11_before_drop")
        t0 = time.time()
        res = page.evaluate(DROP_JS, {"b64": base64.b64encode(data).decode(), "name": SRC.name})
        log.info("drop dispatched: %s", res)
        if not res.get("ok"):
            stop("drop failed")
        last, stable, seen = "", 0, []
        while time.time() < t0 + 360:
            text = page.inner_text("body")
            d = dialogs(page)
            if d and d != seen:
                seen = d
                log.info("dialogs now: %s", d)
            stable = stable + 1 if (text == last and "No articles yet" not in text and not d) else 0
            last = text
            if stable >= 8:
                break
            page.wait_for_timeout(1000)
        import_s = time.time() - t0
        log.info("import settled=%s in %.1fs; dialogs=%s", stable >= 8, import_s, dialogs(page))
        if stable < 8:
            shot(page, "s11_import_not_settled")
            stop("import did not settle")
        shot(page, "s11_after_import")
        totals = re.search(r"Net Value for Item:[^\n]*", last)
        log.info("quote totals: %r", totals.group(0) if totals else None)

        # ---- baseline: scroll the grid
        scrollers = page.evaluate(SCROLLERS_JS)
        for s in scrollers:
            log.info("scroller: %s", s)
        grid_c = [s for s in scrollers if s["pipes"] >= 3]
        outline_c = [s for s in scrollers if s["pipes"] == 0 and s["w"] < 320]
        log.info("grid scroller candidates: %d, outline candidates: %d", len(grid_c), len(outline_c))
        if len(grid_c) < 1:
            stop("grid scroll container not found")
        grid_idx = max(grid_c, key=lambda s: s["sh"])["i"]
        rows = {}

        def grab(text):
            for m in ROW_RE.finditer(text):
                rows[int(m.group(1))] = {
                    "no": int(m.group(1)), "description": m.group(2), "article_number": m.group(3).strip(),
                    "manufacturer": m.group(4).strip(), "series": m.group(5).strip(),
                    "sales_price": m.group(6), "total_price": m.group(7),
                }

        steps = scroll_all(page, grid_idx, grab)
        log.info("grid harvest: %d rows over %d scroll steps (expected %d)", len(rows), steps, EXPECTED)
        missing = sorted(set(range(1, EXPECTED + 1)) - set(rows))
        log.info("missing row numbers: %s", missing[:40])
        if missing:
            tail = page.locator(f'[data-pw-scroll="{grid_idx}"]').inner_text()
            log.info("grid text at bottom (diagnostic): %r", tail[-1800:])
            log.info("grid scroll metrics at bottom: %s", page.locator(f'[data-pw-scroll="{grid_idx}"]').evaluate("e => [e.scrollTop, e.clientHeight, e.scrollHeight]"))
        mism = [n for n, r in rows.items() if n <= EXPECTED and expected_finals[n - 1] and r["article_number"] != expected_finals[n - 1]]
        log.info("article-number mismatches vs source (by position): %d %s", len(mism), mism[:20])
        page.locator(f'[data-pw-scroll="{grid_idx}"]').evaluate("e => e.scrollTop = 0")

        # Calculation tab (view only) for totals / purchase information
        page.get_by_role("tab", name="Calculation").click()
        page.wait_for_timeout(3000)
        shot(page, "s11_calculation_tab")
        calc_text = page.inner_text("body")
        log.info("Calculation tab text: %r", calc_text[:2500])
        page.get_by_role("tab", name="Article List").first.click()
        page.wait_for_timeout(2500)

        baseline = {
            "captured": datetime.now().isoformat(timespec="seconds"),
            "source_file": str(SRC), "source_sha256": entry["sha256"],
            "expected_articles": EXPECTED, "rows_captured": len(rows), "missing_rows": missing,
            "import_seconds": round(import_s, 1),
            "quote_totals": totals.group(0).replace("\xa0", " ") if totals else None,
            "calculation_tab_text": calc_text[:6000],
            "note": "purchase prices, price dates and variant/configuration detail are only shown per selected article in the properties panel; not captured for all rows",
            "articles": [rows[k] for k in sorted(rows)],
        }
        (ROOT / "baseline_konzert_notop_euro_before_update.json").write_text(json.dumps(baseline, indent=2, ensure_ascii=False), encoding="utf-8")
        log.info("baseline saved: baseline_konzert_notop_euro_before_update.json")

        # ---- Phase 2: select all
        scrollers = page.evaluate(SCROLLERS_JS)
        grid_idx = max([s for s in scrollers if s["pipes"] >= 3], key=lambda s: s["sh"])["i"]
        outline_c = [s for s in scrollers if s["pipes"] == 0 and s["w"] < 320]
        outline_idx = outline_c[0]["i"] if outline_c else None
        log.info("outline scroller idx: %s", outline_idx)
        if outline_idx is None:
            stop("outline scroller not found - cannot verify selection count")
        for idx_ in (grid_idx, outline_idx):
            page.locator(f'[data-pw-scroll="{idx_}"]').evaluate("e => e.scrollTop = 0")
        page.wait_for_timeout(800)

        # click an article in the CENTRE Article List (description of row 1) so the list owns keyboard focus
        desc = rows[1]["description"] if 1 in rows else "Standard Storage Open"
        centre = page.locator(f'[data-pw-scroll="{grid_idx}"]').get_by_text(desc, exact=True).first
        centre.click()
        page.wait_for_timeout(1500)
        log.info("activeElement after centre click: %s", page.evaluate("() => { const a = document.activeElement; return a ? a.tagName + '.' + String(a.className).slice(0, 80) + ' role=' + a.getAttribute('role') : null }"))
        sel1 = selected_numbers(page)
        log.info("after clicking row 1: selected numbers visible in DOM: %s", sorted(sel1))
        if sel1 != {1}:
            log.warning("selection detector check: expected {1}, got %s", sorted(sel1))
        shot(page, "s11_row1_selected")

        page.keyboard.press("Control+A")
        page.wait_for_timeout(2500)
        if dialogs(page):
            stop(f"dialog after Ctrl+A: {dialogs(page)}")
        shot(page, "s11_after_ctrl_a")
        panel = page.inner_text("body")
        log.info("body tail after Ctrl+A: %r", panel[-700:])
        groups = {}
        for it in page.evaluate(SELECTED_JS):
            groups[(it["tag"], it["c"])] = groups.get((it["tag"], it["c"]), 0) + 1
        log.info("'selected' class groups in DOM now: %s", groups)

        union_grid, union_outline = set(), set()

        def collect_grid(_):
            union_grid.update(selected_numbers(page))

        # scroll both containers in turn and union the selected numbers seen in the DOM
        scroll_all(page, grid_idx, collect_grid)
        if outline_idx is not None:
            scroll_all(page, outline_idx, lambda _: union_outline.update(selected_numbers(page)))
        union = union_grid | union_outline
        log.info("selected after Ctrl+A: via grid scroll=%d via outline scroll=%d union=%d (expected %d)", len(union_grid), len(union_outline), len(union), EXPECTED)
        absent = sorted(set(range(1, EXPECTED + 1)) - union)
        log.info("rows NOT detected as selected: %d %s", len(absent), absent[:40])
        page.locator(f'[data-pw-scroll="{grid_idx}"]').evaluate("e => e.scrollTop = 0")
        if outline_idx is not None:
            page.locator(f'[data-pw-scroll="{outline_idx}"]').evaluate("e => e.scrollTop = 0")
        page.wait_for_timeout(1000)
        shot(page, "s11_all_selected_top")

        # ---- Phase 3: Update articles (open menu, do not click)
        dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
        log.info("three-dot buttons: %d", dots.count())
        if dots.count() != 1:
            stop("three-dot button not unique")
        dots.click()
        page.wait_for_timeout(1500)
        if dialogs(page):
            stop(f"dialog after opening menu: {dialogs(page)}")
        upd = page.get_by_role("menuitem", name="Update articles")
        log.info("get_by_role menuitem 'Update articles' matches: %d", upd.count())
        if upd.count() == 1:
            log.info("Update articles enabled=%s aria-disabled=%r", upd.is_enabled(), upd.get_attribute("aria-disabled"))
        shot(page, "s11_menu_all_selected")
        log.info("selection persisted with menu open: %d numbers", len(selected_numbers(page)))
        page.keyboard.press("Escape")
        log.info("DONE. Update articles NOT clicked.")
    finally:
        ctx.close()
