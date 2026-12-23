"""Step 16 (HEADLESS trial: one article, explicit options, one Update click, auto-close popup): import the 216-article Konzert NoTop Euro OBX into a NEW disposable quote, then WITHOUT clicking any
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
FLAG = ROOT / "release.flag"
UPDATE_DATE = __import__("sys").argv[1] if len(__import__("sys").argv) > 1 else None  # runtime-supplied, no default
REPORT = ROOT / "step17p_unused.json"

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


if not UPDATE_DATE:
    raise SystemExit("usage: step15_update_all.py MM/DD/YYYY")
if FLAG.exists():
    FLAG.unlink()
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


ROW_RE = re.compile(r"\n(\d+)\n([^\n]+)\n([^\n|]+) \| ([^\n|]+) \| ([^\n]+)\n([\d,\.]+)\n([\d,\.]+)(?=\n|$)")
CELLS_JS = """
(idx) => { const root = document.querySelector(`[data-pw-scroll="${idx}"]`);
  return [...root.querySelectorAll('.ms-List-cell')].map(c => { const m = (c.innerText || '').trim().match(/^(\\d+)\\b/);
    return {n: m ? +m[1] : null, sel: !!c.querySelector('[class*=SelectedItem]'), qty: [...c.querySelectorAll('input')].map(i => i.value)}; }); }
"""


def harvest(page, idx, label):
    """Scroll the grid top to bottom; return {n: row dict incl. quantity and selected flag}."""
    loc = page.locator(f'[data-pw-scroll="{idx}"]')
    loc.evaluate("e => e.scrollTop = 0")
    page.wait_for_timeout(600)
    rows, extra = {}, {}
    steps, prev, at_bottom = 0, -1, 0
    while steps < 800:
        for m in ROW_RE.finditer(loc.inner_text()):
            rows[int(m.group(1))] = {"no": int(m.group(1)), "description": m.group(2), "article_number": m.group(3).strip(),
                                    "manufacturer": m.group(4).strip(), "series": m.group(5).strip(),
                                    "sales_price": m.group(6), "total_price": m.group(7)}
        for c in page.evaluate(CELLS_JS, idx):
            if c["n"] is not None:
                extra[c["n"]] = c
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
    for n, r in rows.items():
        e = extra.get(n, {})
        r["quantity"] = e.get("qty", [None])[0] if e.get("qty") else None
        r["selected_item"] = e.get("sel")
    log.info("%s harvest: %d rows (%d steps), selected_item=%d", label, len(rows), steps + 1, sum(1 for r in rows.values() if r["selected_item"]))
    return rows


def save(rows, tag, totals, extra_meta):
    import csv
    arts = [rows[k] for k in sorted(rows)]
    (ROOT / f"{tag}.json").write_text(json.dumps({**extra_meta, "quote_totals": totals, "rows_captured": len(arts), "articles": arts}, indent=2, ensure_ascii=False), encoding="utf-8")
    with open(ROOT / f"{tag}.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["no", "description", "article_number", "manufacturer", "series", "quantity", "sales_price", "total_price", "selected_item"])
        w.writeheader()
        w.writerows(arts)


def totals_of(page):
    m = re.search(r"Net Value for Item:[^\n]*", page.inner_text("body"))
    return m.group(0).replace("\xa0", " ") if m else None


report = {"captured": datetime.now().isoformat(timespec="seconds"), "expected": EXPECTED}

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=str(PROFILE), headless=True, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    (ROOT / "downloads").mkdir(exist_ok=True)
    page.on("download", lambda dl: (log.info("DOWNLOAD event: %s", dl.suggested_filename), dl.save_as(str(ROOT / "downloads" / dl.suggested_filename))))
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            stop("not authenticated")
        body0 = page.inner_text("body")
        if "New Quote" not in body0 or dialogs(page):
            stop(f"unexpected start state: {dialogs(page)} / {body0[:200]!r}")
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
        if "Standard Storage" in page.inner_text("body"):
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
            stable = stable + 1 if (text == last and "No articles yet" not in text and not dialogs(page)) else 0
            last = text
            if stable >= 8:
                break
            page.wait_for_timeout(1000)
        if stable < 8:
            stop("import did not settle")
        report["import_seconds"] = round(time.time() - t0, 1)
        log.info("import settled in %.1fs", report["import_seconds"])
        shot(page, "s14_after_import")

        scrollers = page.evaluate(SCROLLERS_JS)
        grid_c = [s for s in scrollers if s["pipes"] >= 3]
        if not grid_c:
            stop("grid scroller not found")
        gi = max(grid_c, key=lambda s: s["sh"])["i"]
        report = {}
        EXPORTS = ROOT / "exports"
        EXPORTS.mkdir(exist_ok=True)
        downloads = []
        page.on("download", lambda dl: downloads.append(dl))
        HOOK_JS = """
        () => {
          window.__picker_calls = []; window.__captured = [];
          const mk = (name) => {
            const rec = {name, chunks: [], size: 0};
            window.__captured.push(rec);
            return {kind: 'file', name,
              async getFile() { return new File(rec.chunks, name); },
              async createWritable() { return {
                async write(d) { const part = (d && d.data !== undefined) ? d.data : d; rec.chunks.push(part); rec.size += (part.size || part.byteLength || (part.length) || 0); },
                async close() { rec.closed = true; }, async abort() { rec.aborted = true; }, async seek() {}, async truncate() {} }; } };
          };
          window.showSaveFilePicker = async (opts) => { window.__picker_calls.push({api: 'showSaveFilePicker', opts: JSON.stringify(opts || {})}); return mk((opts && opts.suggestedName) || 'export.bin'); };
          for (const a of ['showOpenFilePicker', 'showDirectoryPicker']) {
            const orig = window[a]; window[a] = async (...x) => { window.__picker_calls.push({api: a}); throw new DOMException('blocked by probe', 'AbortError'); };
          }
        }
        """
        page.evaluate(HOOK_JS)
        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1200)
        page.get_by_text("Export", exact=True).click()
        page.wait_for_timeout(1200)
        shot(page, "s17p_export_submenu")
        item = page.get_by_text("pCon Article list (OBX)", exact=True)
        report["obx_item_matches"] = item.count()
        if item.count() != 1:
            stop(f"pCon Article list (OBX) export item not unique: {item.count()}")
        t0 = time.time()
        item.click()
        log.info("clicked Export > pCon Article list (OBX)")
        seen = None
        while time.time() < t0 + 45:
            d = dialogs(page)
            if d != seen:
                seen = d
                log.info("[+%.1fs] dialogs: %s", time.time() - t0, d)
                shot(page, f"s17p_dialog_{int(time.time() - t0)}s")
            if downloads:
                log.info("[+%.1fs] download event: %s", time.time() - t0, [x.suggested_filename for x in downloads])
                break
            cap = page.evaluate("() => ({calls: window.__picker_calls, cap: window.__captured.map(c => ({name: c.name, size: c.size, closed: !!c.closed}))})")
            if cap["calls"] or cap["cap"]:
                log.info("[+%.1fs] picker activity: %s", time.time() - t0, cap)
                if any(c["closed"] for c in cap["cap"]):
                    break
            page.wait_for_timeout(1000)
        report["dialogs"] = dialogs(page)
        report["downloads"] = [x.suggested_filename for x in downloads]
        report["picker"] = page.evaluate("() => ({calls: window.__picker_calls, cap: window.__captured.map(c => ({name: c.name, size: c.size, closed: !!c.closed}))})")
        log.info("PROBE RESULT: dialogs=%s downloads=%s picker=%s", report["dialogs"], report["downloads"], report["picker"])
        shot(page, "s17p_after_export_click")
        for dl in downloads:
            target = EXPORTS / ("probe_download_" + dl.suggested_filename)
            dl.save_as(str(target))
            report["probe_saved"] = str(target)
            log.info("saved download to %s (%d bytes)", target, target.stat().st_size)
        if report["picker"]["cap"]:
            b64 = page.evaluate("async () => { const c = window.__captured[0]; const blob = new Blob(c.chunks); const buf = new Uint8Array(await blob.arrayBuffer()); let s = ''; for (let i = 0; i < buf.length; i += 32768) s += String.fromCharCode(...buf.subarray(i, i + 32768)); return btoa(s); }")
            target = EXPORTS / ("probe_picker_" + report["picker"]["cap"][0]["name"])
            target.write_bytes(base64.b64decode(b64))
            report["probe_saved"] = str(target)
            log.info("saved picker-captured file to %s (%d bytes)", target, target.stat().st_size)
        report["done"] = True
    finally:
        (ROOT / "step17p_probe_report.json").write_text(json.dumps(report if "report" in dir() else {}, indent=2, ensure_ascii=False), encoding="utf-8")
        ctx.close()
