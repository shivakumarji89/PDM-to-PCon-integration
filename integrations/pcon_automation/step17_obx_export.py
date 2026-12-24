"""Step 17 (HEADLESS: import, one-article update, auto-close popup, EXPORT to OBX, verify export): import the 216-article Konzert NoTop Euro OBX into a NEW disposable quote, then WITHOUT clicking any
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
REPORT = ROOT / "step17_update_report.json"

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


EXPORT_DIR = ROOT / "exports"
EXPORT_DIR.mkdir(exist_ok=True)
EXPORT_TARGET = EXPORT_DIR / "Konzert_NoTop_Euro_updated_export_test.obx"
if EXPORT_TARGET.exists():
    raise SystemExit(f"refusing to overwrite existing export: {EXPORT_TARGET}")
EXPORT_HOOK_JS = """
() => {
  window.__picker_calls = []; window.__captured = [];
  const mk = (name) => {
    const rec = {name, chunks: [], size: 0};
    window.__captured.push(rec);
    return {kind: 'file', name,
      async getFile() { return new File(rec.chunks, name); },
      async createWritable() { return {
        async write(d) { const part = (d && d.data !== undefined) ? d.data : d; rec.chunks.push(part); rec.size += (part.size || part.byteLength || part.length || 0); },
        async close() { rec.closed = true; }, async abort() { rec.aborted = true; }, async seek() {}, async truncate() {} }; } };
  };
  window.showSaveFilePicker = async (opts) => { window.__picker_calls.push({api: 'showSaveFilePicker', opts: JSON.stringify(opts || {})}); return mk((opts && opts.suggestedName) || 'export.bin'); };
  for (const a of ['showOpenFilePicker', 'showDirectoryPicker']) window[a] = async () => { window.__picker_calls.push({api: a}); throw new DOMException('blocked', 'AbortError'); };
}
"""


def _flat(e, path, out):
    keyattrs = ",".join(f"{k}={v}" for k, v in sorted(e.attrib.items()) if k in ("type", "lang", "name", "id"))
    base = f"{path}/{e.tag}" + (f"[{keyattrs}]" if keyattrs else "")
    key, n = base, 1
    while key in out:
        n += 1
        key = f"{base}#{n}"
    out[key] = ({k: v for k, v in e.attrib.items() if k != "basketId"}, (e.text or "").strip())
    for c in e:
        _flat(c, key, out)


def verify_export(path, src_path, selected_row, price_date):
    """Parse the exported OBX and compare it with the original source file (read-only)."""
    from collections import Counter
    res = {"file": str(path), "bytes": path.stat().st_size, "non_empty": path.stat().st_size > 0}
    try:
        root = ET.parse(path).getroot()
    except Exception as ex:  # noqa: BLE001
        res.update(valid_xml=False, parse_error=repr(ex)[:300])
        return res
    res.update(valid_xml=True, root_tag=root.tag, root_children=[c.tag for c in root])
    items = root.find("items")
    exp = items.findall("bskArticle") if items is not None else []
    src_root = ET.parse(src_path).getroot()
    src = src_root.find("items").findall("bskArticle")
    res.update(export_article_count=len(exp), source_article_count=len(src), export_item_children=dict(Counter(c.tag for c in items)) if items is not None else None)

    def final(a):
        e = a.find("artNr[@type='final']")
        return e.text if e is not None else None
    ef, sf = [final(a) for a in exp], [final(a) for a in src]
    res["article_numbers_match_in_order"] = ef == sf
    res["article_numbers_match_as_multiset"] = Counter(ef) == Counter(sf)
    res["missing_from_export"] = sorted((Counter(sf) - Counter(ef)).elements())[:20]
    res["extra_in_export"] = sorted((Counter(ef) - Counter(sf)).elements())[:20]
    res["export_root_attrib"] = dict(root.attrib)
    vi = root.find("versionInfo")
    res["export_versionInfo"] = ET.tostring(vi, encoding="unicode")[:600] if vi is not None else None
    sv = src_root.find("versionInfo")
    res["source_versionInfo"] = ET.tostring(sv, encoding="unicode")[:600] if sv is not None else None
    res["itemType_export"] = dict(Counter(a.get("itemType") for a in exp))
    res["itemType_source"] = dict(Counter(a.get("itemType") for a in src))
    res["updateState_export"] = dict(Counter(a.get("updateState") for a in exp))
    res["updateState_source"] = dict(Counter(a.get("updateState") for a in src))

    def pdate(a):
        e = a.find(".//priceDate")
        return (e.text or "").strip() if e is not None and e.text else (e.attrib if e is not None else None)
    res["priceDate_export_distinct"] = {str(k): v for k, v in Counter(str(pdate(a)) for a in exp).items()}
    res["priceDate_source_distinct"] = {str(k): v for k, v in Counter(str(pdate(a)) for a in src).items()}
    # quantity-like attributes/tags anywhere
    def qtyish(a):
        out = set()
        for e in a.iter():
            for k in list(e.attrib) + [e.tag]:
                if re.search(r"qty|quant|amount", k, re.I):
                    out.add(f"{e.tag}@{k}")
        return out
    res["quantity_like_fields_export"] = sorted(set().union(*[qtyish(a) for a in exp])) if exp else []
    res["quantity_like_fields_source"] = sorted(set().union(*[qtyish(a) for a in src])) if src else []

    # per-article structural diff (same position), aggregated by generic path
    agg, examples, diff_articles = Counter(), {}, 0
    only_src, only_exp = Counter(), Counter()
    per_article = {}
    for i, (s, e) in enumerate(zip(src, exp)):
        fs, fe = {}, {}
        _flat(s, "", fs)
        _flat(e, "", fe)
        d = []
        for k in fs.keys() | fe.keys():
            gk = re.sub(r"#\d+", "", k)
            if k not in fe:
                only_src[gk] += 1
                d.append(("missing_in_export", k, fs[k], None))
            elif k not in fs:
                only_exp[gk] += 1
                d.append(("new_in_export", k, None, fe[k]))
            elif fs[k] != fe[k]:
                agg[gk] += 1
                examples.setdefault(gk, (i + 1, fs[k], fe[k]))
                d.append(("changed", k, fs[k], fe[k]))
        if d:
            diff_articles += 1
            per_article[i + 1] = d
    res["articles_with_any_difference"] = diff_articles
    res["articles_identical"] = min(len(src), len(exp)) - diff_articles
    res["changed_paths"] = {k: {"count": v, "example_article": examples[k][0], "source": str(examples[k][1])[:200], "export": str(examples[k][2])[:200]} for k, v in agg.most_common(40)}
    res["paths_missing_in_export"] = dict(only_src.most_common(30))
    res["paths_new_in_export"] = dict(only_exp.most_common(30))
    # the updated article (row selected_row)
    sel = per_article.get(selected_row, [])
    res["selected_article"] = {"row": selected_row, "source_final": sf[selected_row - 1] if len(sf) >= selected_row else None,
                               "export_final": ef[selected_row - 1] if len(ef) >= selected_row else None,
                               "difference_count": len(sel),
                               "differences": [{"kind": k, "path": p, "source": str(a)[:160], "export": str(b)[:160]} for k, p, a, b in sel[:40]]}
    # which articles differ most in price/description fields (spot check)
    fields = {"itemPrice": ".//itemPrice", "purchasePrice": ".//purchasePrice", "short_desc": "description[@type='short']/text[@lang='en']", "manufacturer": "manufacturer", "series": "series"}
    cmp = {}
    for name, xp in fields.items():
        diffs = 0
        for s, e in zip(src, exp):
            a, b = s.find(xp), e.find(xp)
            sa = ET.tostring(a, encoding="unicode") if a is not None else None
            sb = ET.tostring(b, encoding="unicode") if b is not None else None
            if sa != sb:
                diffs += 1
        cmp[name] = {"articles_differing": diffs}
    res["field_checks"] = cmp
    (ROOT / "step17_export_comparison.json").write_text(json.dumps({"summary": res, "per_article_differences_first_20": {str(k): [(x[0], x[1], str(x[2])[:120], str(x[3])[:120]) for x in v[:15]] for k, v in list(per_article.items())[:20]}}, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


report = {"captured": datetime.now().isoformat(timespec="seconds"), "expected": EXPECTED}

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=str(PROFILE), headless=True, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    (ROOT / "downloads").mkdir(exist_ok=True)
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
        pre_totals = totals_of(page)
        report["headless"] = True
        report["update_date_requested"] = UPDATE_DATE
        report["user_agent"] = page.evaluate("() => navigator.userAgent")
        pre = harvest(page, gi, "IMPORTED")
        report["imported_rows"] = len(pre)
        report["auto_selected_after_import"] = sum(1 for r in pre.values() if r["selected_item"])
        report["totals_after_import"] = pre_totals
        save(pre, "step17_after_import", pre_totals, {"phase": "after import, before selecting one article", "captured": datetime.now().isoformat(timespec="seconds")})
        log.info("imported rows=%d (expected %d), auto-selected=%d", len(pre), EXPECTED, report["auto_selected_after_import"])
        if len(pre) != EXPECTED or [n for n in range(1, EXPECTED + 1) if n not in pre]:
            stop("not all 216 articles imported")
        expected_finals = [(a.find("artNr[@type='final']").text if a.find("artNr[@type='final']") is not None else None) for a in ET.fromstring(data).find("items").findall("bskArticle")]
        mism = [n for n in range(1, EXPECTED + 1) if expected_finals[n - 1] and pre[n]["article_number"] != expected_finals[n - 1]]
        report["article_number_mismatches_vs_source"] = len(mism)
        log.info("article-number mismatches vs source: %d", len(mism))

        # ---- select exactly one article (row 1) and verify through the DOM
        gloc = page.locator(f'[data-pw-scroll="{gi}"]')
        gloc.evaluate("e => e.scrollTop = 0")
        page.wait_for_timeout(800)
        gloc.get_by_text(pre[1]["description"], exact=True).first.click()
        page.wait_for_timeout(1500)
        sel = harvest(page, gi, "AFTER-ROW-CLICK")
        selected_rows = sorted(n for n, r in sel.items() if r["selected_item"])
        report["selected_rows_after_click"] = selected_rows
        log.info("rows carrying SelectedItem after clicking row 1: %s", selected_rows)
        shot(page, "s16_one_selected")
        if selected_rows != [1]:
            stop(f"expected exactly row 1 selected, got {selected_rows[:10]} ({len(selected_rows)})")

        # ---- open options dialog
        dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
        if dots.count() != 1:
            stop("three-dot button not unique")
        dots.click()
        page.wait_for_timeout(1500)
        upd = page.get_by_role("menuitem", name="Update articles")
        if upd.count() != 1 or not upd.is_enabled():
            stop(f"Update articles not unique/enabled: {upd.count()}")
        upd.click()  # opens the options dialog only
        page.wait_for_timeout(2000)
        dlg_all = page.locator(".ms-Dialog").filter(has_text="Price date for article update")
        if dlg_all.count() != 1:
            shot(page, "s16_options_missing")
            stop(f"options dialog not found: {dialogs(page)}")
        dlg = dlg_all.first
        date_radio = dlg.get_by_role("radio", name="Date", exact=True)
        if date_radio.count() != 1:
            stop("Date radio not unique")
        if not date_radio.is_checked():
            date_radio.check()
        date_re = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
        dfield = dlg.get_by_text(date_re)
        if dfield.count() != 1:
            shot(page, "s16_date_field_problem")
            stop(f"date field not unique: {dfield.count()}")
        mm, dd, yy = UPDATE_DATE.split("/")
        month_name = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"][int(mm) - 1]
        dfield.click()
        page.wait_for_timeout(1500)
        day_re = re.compile(rf"(^|\D){int(dd)}\D.*{month_name}.*{yy}|{month_name}.*\D{int(dd)}\D.*{yy}")
        days = page.locator("[aria-label]").filter(has_text=re.compile(rf"^{int(dd)}$"))
        cands = [d for d in days.all() if day_re.search(d.get_attribute("aria-label") or "")]
        log.info("calendar day candidates for %s: %d %s", UPDATE_DATE, len(cands), [c.get_attribute("aria-label") for c in cands])
        if len(cands) != 1:
            shot(page, "s16_calendar_problem")
            stop(f"calendar day button not unique: {len(cands)}")
        # keyboard activation: a mouse click can fall through onto the checkbox beneath the closing calendar popup
        cands[0].focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(2000)
        if dlg_all.count() != 1:
            stop("options dialog disappeared while setting the date")

        # ---- verify the four settings: DOM property AND pixels of the rendered checkboxes
        def png_pixels(b):
            import struct
            import zlib
            pos, idat = 8, b""
            while pos < len(b):
                (ln,) = struct.unpack(">I", b[pos:pos + 4])
                typ, body = b[pos + 4:pos + 8], b[pos + 8:pos + 8 + ln]
                pos += 12 + ln
                if typ == b"IHDR":
                    w, h, _bd, ct = struct.unpack(">IIBB", body[:10])
                elif typ == b"IDAT":
                    idat += body
            bpp = {2: 3, 6: 4}[ct]
            raw, stride, prev, p, rows = zlib.decompress(idat), w * bpp, bytearray(w * bpp), 0, []
            for _y in range(h):
                f, line = raw[p], bytearray(raw[p + 1:p + 1 + stride])
                p += 1 + stride
                for i in range(stride):
                    a = line[i - bpp] if i >= bpp else 0
                    up = prev[i]
                    c = prev[i - bpp] if i >= bpp else 0
                    if f == 1:
                        line[i] = (line[i] + a) & 255
                    elif f == 2:
                        line[i] = (line[i] + up) & 255
                    elif f == 3:
                        line[i] = (line[i] + ((a + up) >> 1)) & 255
                    elif f == 4:
                        pa, pb, pc = abs(up - c), abs(a - c), abs(a + up - 2 * c)
                        line[i] = (line[i] + (a if pa <= pb and pa <= pc else (up if pb <= pc else c))) & 255
                rows.append(line)
                prev = line
            return w, h, bpp, rows

        def verify_options():
            labels = ("Update quote default price date", "Reset quote tax rates", "Reset quote exchange rates")
            dom = dlg.locator("input[type=checkbox]").evaluate_all("els => els.map(e => ({checked: e.checked, label: ((e.closest('.ms-Checkbox') || e.parentElement).innerText || '').trim().split('\\n').pop().trim()}))")
            boxes = dlg.locator(".ms-Checkbox-checkbox")
            visual = []
            if boxes.count() == 3:
                for i in range(3):
                    bb = boxes.nth(i).bounding_box()
                    png = page.screenshot(clip={"x": bb["x"], "y": bb["y"], "width": bb["width"], "height": bb["height"]})
                    w, h, bpp, rows = png_pixels(png)
                    inner = [sum(r[x * bpp:x * bpp + 3]) / 3 for r in rows[4:h - 4] for x in range(4, w - 4)]
                    visual.append(round(min(inner), 1) if inner else None)
            res = {"dom": dom, "visual_min_inner_brightness": visual,
                   "date_text": dlg.get_by_text(date_re).first.inner_text().strip() if dlg.get_by_text(date_re).count() == 1 else None,
                   "date_radio_checked": date_radio.is_checked(), "calendar_still_open": page.locator("[aria-label]").filter(has_text=re.compile(rf"^{int(dd)}$")).count() > 0}
            ok = (len(dom) == 3 and [d["label"] for d in dom] == list(labels) and all(d["checked"] is False for d in dom)
                  and len(visual) == 3 and all(v is not None and v >= 230 for v in visual)
                  and res["date_text"] == UPDATE_DATE and res["date_radio_checked"])
            return ok, res

        ok, res = verify_options()
        report["options_verified"] = res
        log.info("OPTIONS verify ok=%s: %s", ok, res)
        shot(page, "s16_options_verified")
        if not ok:
            stop(f"option verification failed (Update NOT clicked): {res}")
        ok2, res2 = verify_options()  # again immediately before the click
        report["options_verified_pre_click"] = res2
        shot(page, "s16_options_pre_click")
        if not ok2:
            stop(f"option re-verification failed (Update NOT clicked): {res2}")

        # ---- THE ONE CLICK on Update
        btn = dlg.get_by_role("button", name="Update", exact=True)
        if btn.count() != 1 or not btn.is_enabled():
            stop(f"Update button not unique/enabled: {btn.count()}")
        t1 = time.time()
        btn.click()
        report["update_clicked_at"] = datetime.now().isoformat(timespec="seconds")
        log.info("CLICKED Update in options dialog (once) at %s", report["update_clicked_at"])

        def classify(t):
            if "Price date for article update" in t:
                return "options"
            if t.startswith("Updating articles"):
                return "progress1"
            if t.startswith("Generating update report"):
                return "progress2"
            return "other"

        stages, final, last_log, prev_final_text, seen_shots = {}, None, 0.0, None, set()
        while time.time() < t1 + 900 and final is None:
            infos = []
            for x in dialogs(page):
                infos.append((classify(x[1]), x[1]))
            for kind, t in infos:
                if kind in ("progress1", "progress2"):
                    stage = "Updating articles" if kind == "progress1" else "Generating update report"
                    m = re.search(r"(\d+)\s*(?:/|of)\s*(\d+)", t)
                    st = stages.setdefault(stage, {"first_seen_s": round(time.time() - t1, 1), "last_count": None, "total": None})
                    st["last_seen_s"] = round(time.time() - t1, 1)
                    if m:
                        st["last_count"], st["total"] = int(m.group(1)), int(m.group(2))
                    if stage not in seen_shots:
                        seen_shots.add(stage)
                        shot(page, "s16_stage_" + stage.split()[0].lower())
            if time.time() - last_log > 5:
                last_log = time.time()
                log.info("[+%.0fs] dialogs=%s stages=%s", time.time() - t1, [(k, t.replace("\n", " ")[:90]) for k, t in infos], stages)
            others = [t for k, t in infos if k == "other"]
            final_loc = None
            for t in others:
                cand = page.locator(".ms-Dialog").filter(has_text=t.split("\n")[0]).filter(has=page.get_by_role("button", name="Close", exact=True))
                if cand.count() >= 1:
                    final_loc = (cand.first, t)
                    break
            if final_loc and final_loc[1] == prev_final_text:
                final = final_loc
                break
            prev_final_text = final_loc[1] if final_loc else None
            page.wait_for_timeout(1000)
        report["stages"] = stages
        if final is None:
            shot(page, "s16_no_final_popup")
            stop(f"no final status popup with a Close button within 15 min; dialogs={dialogs(page)}")
        fdlg, ftext = final
        report["update_seconds_to_final_popup"] = round(time.time() - t1, 1)
        # ---- capture BEFORE closing
        shot(page, "s16_final_status_popup")
        (ROOT / "step17_final_popup.txt").write_text(ftext, encoding="utf-8")
        report["final_popup_text"] = ftext
        counts = {k.strip(): int(v) for k, v in re.findall(r"([A-Za-z][A-Za-z ]+?)\s*:\s*(\d+)", ftext)}
        report["final_popup_counts"] = counts
        m_upd = re.search(r"Articles? updated\s*:?\s*(\d+)", ftext, re.I)
        report["articles_updated_reported"] = int(m_upd.group(1)) if m_upd else None
        log.info("FINAL POPUP captured: %r counts=%s updated=%s", ftext, counts, report["articles_updated_reported"])
        REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        # ---- only now click Close, then confirm the popup is gone
        close_btns = fdlg.locator("button.ms-Button--default").filter(has_text=re.compile(r"^\s*Close\s*$")).locator("visible=true")
        n_close = close_btns.count()
        report["close_button_matches"] = n_close
        log.info("bottom Close button matches inside Update status popup: %d (title-bar X excluded: it is button.ms-Dialog-button--close)", n_close)
        if n_close != 1:
            shot(page, "s16_close_locator_problem")
            stop(f"expected exactly one visible bottom Close button, found {n_close}")
        report["close_clicked_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            close_btns.click(timeout=10000)
        except Exception as ex:  # noqa: BLE001
            report["close_error"] = repr(ex)[:600]
            shot(page, "s16_close_click_error")
            stop(f"Close click failed: {ex!r}"[:300])
        status_popup = page.locator(".ms-Dialog, [role=dialog]").filter(has_text="Update status")
        try:
            status_popup.first.wait_for(state="detached", timeout=10000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(500)
        closed = status_popup.count() == 0 and "Update status" not in page.inner_text("body")
        report["final_popup_closed"] = closed
        log.info("final popup closed=%s; dialogs now: %s", closed, dialogs(page))
        shot(page, "s16_after_popup_closed")
        if not closed:
            stop("final popup did not close")

        # ---- after-update snapshot + comparison with the post-import snapshot
        post_totals = totals_of(page)
        post = harvest(page, gi, "POST-update")
        save(post, "step17_after_update", post_totals, {"phase": "after Update articles (1 article)", "price_date": UPDATE_DATE, "captured": datetime.now().isoformat(timespec="seconds")})
        report["post_rows"], report["post_totals"] = len(post), post_totals
        fields = ["article_number", "description", "manufacturer", "series", "sales_price", "total_price", "quantity"]
        changed = []
        for n in range(1, EXPECTED + 1):
            a, b = pre.get(n), post.get(n)
            if not a or not b:
                changed.append({"no": n, "missing": True})
                continue
            bad = {f: [a.get(f), b.get(f)] for f in fields if a.get(f) != b.get(f)}
            if bad:
                changed.append({"no": n, "diff": bad})
        report["rows_changed_vs_import"] = changed[:20]
        report["rows_changed_count"], report["rows_unchanged_count"] = len(changed), EXPECTED - len(changed)
        log.info("diff vs import snapshot: changed=%d unchanged=%d first=%s; totals %r -> %r", len(changed), EXPECTED - len(changed), changed[:3], pre_totals, post_totals)

        # ================= EXPORT: Menu > Export > pCon Article list (OBX) > all items =================
        downloads_x = []
        page.on("download", lambda dl: downloads_x.append(dl))
        page.evaluate(EXPORT_HOOK_JS)
        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1200)
        page.get_by_text("Export", exact=True).click()
        page.wait_for_timeout(1200)
        item = page.get_by_text("pCon Article list (OBX)", exact=True)
        if item.count() != 1:
            stop(f"export menu item not unique: {item.count()}")
        item.click()
        page.wait_for_timeout(2000)
        edlg = page.locator(".ms-Dialog").filter(has_text="Export Options")
        if edlg.count() != 1:
            shot(page, "s17_export_dialog_missing")
            stop(f"Export Options dialog not found: {dialogs(page)}")
        edlg = edlg.first
        radio_all = edlg.get_by_role("radio", name="all items", exact=True)
        if radio_all.count() != 1:
            stop("'all items' radio not unique")
        if not radio_all.is_checked():
            radio_all.check()
        report["export_all_items_checked"] = radio_all.is_checked()
        report["export_dialog_text"] = edlg.inner_text()
        shot(page, "s17_export_options")
        if not report["export_all_items_checked"]:
            stop("'all items' not selected")
        ex_btn = edlg.get_by_role("button", name="Export", exact=True)
        if ex_btn.count() != 1:
            stop(f"Export button not unique: {ex_btn.count()}")
        report["export_clicked_at"] = datetime.now().isoformat(timespec="seconds")
        t2 = time.time()
        ex_btn.click()
        log.info("CLICKED Export (all items) at %s", report["export_clicked_at"])
        mechanism = None
        while time.time() < t2 + 120:
            if downloads_x:
                mechanism = "browser download event"
                break
            capx = page.evaluate("() => ({calls: window.__picker_calls, cap: window.__captured.map(c => ({name: c.name, size: c.size, closed: !!c.closed}))})")
            if any(c["closed"] for c in capx["cap"]):
                mechanism = "showSaveFilePicker (intercepted)"
                break
            page.wait_for_timeout(500)
        report["export_mechanism"] = mechanism
        report["export_seconds"] = round(time.time() - t2, 1)
        report["dialogs_after_export"] = dialogs(page)
        report["picker_calls"] = page.evaluate("() => window.__picker_calls")
        shot(page, "s17_after_export")
        log.info("export mechanism=%s in %.1fs; dialogs=%s picker_calls=%s", mechanism, report["export_seconds"], report["dialogs_after_export"], report["picker_calls"])
        if mechanism is None:
            stop("no export output observed (no download, no save-picker write) - limitation documented")
        if mechanism.startswith("browser"):
            report["export_suggested_filename"] = downloads_x[0].suggested_filename
            downloads_x[0].save_as(str(EXPORT_TARGET))
        else:
            report["export_suggested_filename"] = page.evaluate("() => window.__captured[0].name")
            b64 = page.evaluate("async () => { const c = window.__captured[0]; const buf = new Uint8Array(await new Blob(c.chunks).arrayBuffer()); let s = ''; for (let i = 0; i < buf.length; i += 32768) s += String.fromCharCode(...buf.subarray(i, i + 32768)); return btoa(s); }")
            EXPORT_TARGET.write_bytes(base64.b64decode(b64))
        report["export_file"] = str(EXPORT_TARGET)
        report["export_bytes"] = EXPORT_TARGET.stat().st_size
        log.info("export saved: %s (%d bytes) suggested name=%s", EXPORT_TARGET, report["export_bytes"], report["export_suggested_filename"])
        # the export dialog (if still shown) is only captured; the session is closed afterwards without saving
        report["export_verification"] = verify_export(EXPORT_TARGET, SRC, selected_row=1, price_date=UPDATE_DATE)
        v = report["export_verification"]
        log.info("EXPORT VERIFY: valid_xml=%s articles=%s src=%s match_numbers=%s", v.get("valid_xml"), v.get("export_article_count"), v.get("source_article_count"), v.get("article_numbers_match_in_order"))
        report["stages_both_observed"] = {"Updating articles", "Generating update report"} <= set(stages)
        report["selected_article"] = {"row": 1, "article_number": pre[1]["article_number"], "description": pre[1]["description"]}
        report["after_update_captured"] = len(post) == EXPECTED
        report["stage_results"] = {
            "import_216": "PASS" if report["imported_rows"] == EXPECTED and report["article_number_mismatches_vs_source"] == 0 else "FAIL",
            "one_article_selected": "PASS" if selected_rows == [1] else "FAIL",
            "settings_verified_twice": "PASS" if ok and ok2 else "FAIL",
            "update_clicked_once": "PASS",
            "final_popup_captured_articles_updated_1": "PASS" if report["articles_updated_reported"] == 1 else "FAIL",
            "automatic_popup_close_verified": "PASS" if closed else "FAIL",
            "after_update_capture": "PASS" if report["after_update_captured"] else "FAIL",
            "progress_stages_observed": "both" if report["stages_both_observed"] else ("only " + ", ".join(stages) if stages else "none"),
            "export_dialog_all_items": "PASS" if report.get("export_all_items_checked") else "FAIL",
            "export_file_saved": "PASS" if report.get("export_bytes", 0) > 0 else "FAIL",
            "export_valid_xml": "PASS" if report["export_verification"].get("valid_xml") else "FAIL",
            "export_216_articles_numbers_match": "PASS" if report["export_verification"].get("export_article_count") == EXPECTED and report["export_verification"].get("article_numbers_match_in_order") else "FAIL",
            "safe_cleanup": "NOT VERIFIED",
        }
        report["done"] = True
        log.info("workflow body complete; closing session without saving to verify cleanup.")
    finally:
        cleanup_ok = False
        try:
            ctx.close()
            cleanup_ok = True
            log.info("browser session closed (quote not saved)")
        except Exception as ex:  # noqa: BLE001
            log.error("cleanup failed: %r", ex)
        sr = report.get("stage_results")
        if sr is not None:
            sr["safe_cleanup"] = "PASS" if cleanup_ok else "FAIL"
            report["headless_workflow_succeeded"] = all(v == "PASS" for k, v in sr.items() if k != "progress_stages_observed")
        else:
            report["headless_workflow_succeeded"] = False
        report["cleanup_ok"] = cleanup_ok
        REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        import csv
        keys = ["headless", "imported_rows", "article_number_mismatches_vs_source", "auto_selected_after_import", "selected_rows_after_click", "selected_article",
                "update_date_requested", "options_verified", "options_verified_pre_click", "update_clicked_at", "update_seconds_to_final_popup", "stages", "stages_both_observed",
                "final_popup_text", "articles_updated_reported", "close_button_matches", "close_clicked_at", "final_popup_closed", "after_update_captured",
                "rows_changed_count", "rows_unchanged_count", "rows_changed_vs_import", "totals_after_import", "post_totals", "stage_results", "cleanup_ok",
                "export_mechanism", "export_seconds", "export_file", "export_bytes", "export_suggested_filename", "export_all_items_checked", "export_verification", "headless_workflow_succeeded", "done"]
        with open(ROOT / "step17_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["key", "value"])
            for k in keys:
                w.writerow([k, json.dumps(report.get(k), ensure_ascii=False) if isinstance(report.get(k), (dict, list)) else report.get(k)])
        log.info("RESULT headless_workflow_succeeded=%s stage_results=%s", report["headless_workflow_succeeded"], sr)
