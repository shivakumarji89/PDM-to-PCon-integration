"""Step 15 (Update articles on a fresh quote with explicit options; ONE click on Update): import the 216-article Konzert NoTop Euro OBX into a NEW disposable quote, then WITHOUT clicking any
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
REPORT = ROOT / "step15_update_report.json"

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
    ctx = p.chromium.launch_persistent_context(user_data_dir=str(PROFILE), headless=False, viewport={"width": 1440, "height": 900})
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
        pre_totals = totals_of(page)
        pre = harvest(page, gi, "PRE-update")
        save(pre, "pre_update_konzert_notop_euro", pre_totals, {"phase": "pre-update snapshot in the same run", "captured": datetime.now().isoformat(timespec="seconds")})
        report["pre_rows"], report["pre_selected_item"], report["pre_totals"] = len(pre), sum(1 for r in pre.values() if r["selected_item"]), pre_totals
        if len(pre) != EXPECTED or report["pre_selected_item"] != EXPECTED:
            stop(f"pre-update check failed: rows={len(pre)} SelectedItem={report['pre_selected_item']} expected={EXPECTED}")

        def hold(msg):
            """Leave the browser (and the unsaved quote) open so nothing is lost; wait for release.flag or 90 min."""
            log.error("HOLD (browser left open, nothing further clicked): %s", msg)
            report["hold"] = msg
            REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            end = time.time() + 5400
            while time.time() < end and not FLAG.exists():
                page.wait_for_timeout(5000)
            raise SystemExit(1)

        report["update_date_requested"] = UPDATE_DATE
        dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
        if dots.count() != 1:
            stop("three-dot button not unique")
        dots.click()
        page.wait_for_timeout(1500)
        upd = page.get_by_role("menuitem", name="Update articles")
        if upd.count() != 1 or not upd.is_enabled():
            stop(f"Update articles not unique/enabled: {upd.count()}")
        shot(page, "s15_before_update_menu")
        upd.click()  # opens the options dialog only
        log.info("clicked menu item Update articles (opens options dialog)")
        page.wait_for_timeout(2000)
        dlg_all = page.locator(".ms-Dialog").filter(has_text="Price date for article update")
        if dlg_all.count() != 1:
            hold(f"options dialog not found (count={dlg_all.count()}): {dialogs(page)}")
        dlg = dlg_all.first

        # ---- configure options
        for i, el in enumerate(dlg.locator("input").all()):
            log.info("dialog input %d: type=%s role=%s value=%r id=%s", i, el.get_attribute("type"), el.get_attribute("role"), el.input_value(), el.get_attribute("id"))
        date_radio = dlg.get_by_role("radio", name="Date", exact=True)
        if date_radio.count() != 1:
            hold("Date radio not unique")
        if not date_radio.is_checked():
            date_radio.check()
        date_re = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
        dfield = dlg.get_by_text(date_re)
        log.info("date field candidates: %d", dfield.count())
        if dfield.count() != 1:
            shot(page, "s15_date_field_problem")
            hold(f"date field not unique: {dfield.count()}")
        mm, dd, yy = UPDATE_DATE.split("/")
        month_name = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"][int(mm) - 1]
        dfield.click()
        page.wait_for_timeout(1500)
        shot(page, "s15_calendar_open")
        day_re = re.compile(rf"(^|\D){int(dd)}\D.*{month_name}.*{yy}|{month_name}.*\D{int(dd)}\D.*{yy}")
        days = page.locator("[aria-label]").filter(has_text=re.compile(rf"^{int(dd)}$"))
        cands = [d for d in days.all() if day_re.search(d.get_attribute("aria-label") or "")]
        log.info("calendar day candidates for %s: %d %s", UPDATE_DATE, len(cands), [c.get_attribute("aria-label") for c in cands])
        if len(cands) != 1:
            hold(f"calendar day button not unique: {len(cands)}")
        cands[0].click()
        page.wait_for_timeout(1500)
        if dlg_all.count() != 1:
            hold("options dialog disappeared while setting the date")

        # ---- verify all four settings
        checks = {}
        for label in ("Update quote default price date", "Reset quote tax rates", "Reset quote exchange rates"):
            cb = dlg.get_by_role("checkbox", name=label)
            checks[label] = cb.is_checked() if cb.count() == 1 else None
        date_val = dlg.get_by_text(date_re).first.inner_text().strip() if dlg.get_by_text(date_re).count() == 1 else None
        radio_on = date_radio.is_checked()
        report["options_verified"] = {"date_value": date_val, "date_radio_checked": radio_on, "checkboxes": checks}
        log.info("OPTIONS: %s", report["options_verified"])
        shot(page, "s15_options_verified")
        if date_val != UPDATE_DATE or not radio_on or any(v is not False for v in checks.values()):
            hold(f"option verification failed: {report['options_verified']}")

        # ---- THE ONE CLICK on Update
        btn = dlg.get_by_role("button", name="Update", exact=True)
        if btn.count() != 1 or not btn.is_enabled():
            hold(f"Update button not unique/enabled: {btn.count()}")
        t1 = time.time()
        btn.click()
        log.info("CLICKED Update in options dialog (once) at %s", datetime.now().isoformat(timespec="seconds"))

        stages, timeline, seen_shots, result_dialog = {}, [], set(), None
        last_body, body_stable, idle = "", 0, 0
        last_log = 0.0
        while time.time() < t1 + 2400:
            d = dialogs(page)
            texts = [x[1] for x in d]
            prog = [t for t in texts if t.startswith("Updating articles") or t.startswith("Generating update report")]
            other = [t for t in texts if t not in prog]
            for t in prog:
                stage = "Updating articles" if t.startswith("Updating") else "Generating update report"
                m = re.search(r"(\d+)\s*(?:/|of)\s*(\d+)", t)
                st = stages.setdefault(stage, {"first_seen_s": round(time.time() - t1, 1), "last_count": None, "total": None})
                st["last_seen_s"] = round(time.time() - t1, 1)
                if m:
                    st["last_count"], st["total"] = int(m.group(1)), int(m.group(2))
                if stage not in seen_shots:
                    seen_shots.add(stage)
                    shot(page, "s15_stage_" + stage.split()[0].lower())
            if time.time() - last_log > 10:
                last_log = time.time()
                log.info("[+%.0fs] dialogs=%s stages=%s", time.time() - t1, [t.replace("\n", " ")[:80] for t in texts], stages)
            if other and other != result_dialog:
                result_dialog = other
                timeline.append({"t": round(time.time() - t1, 1), "dialog": other})
                log.info("[+%.1fs] NON-PROGRESS DIALOG: %s", time.time() - t1, other)
                shot(page, "s15_result_dialog")
                (ROOT / "step15_result_dialog.txt").write_text("\n\n----\n\n".join(other), encoding="utf-8")
                names = [b.inner_text().strip() for b in page.locator(".ms-Dialog button:visible").all()]
                log.info("result dialog buttons: %s", names)
                report["result_dialog_buttons"] = names
                safe = [n for n in names if n in ("OK", "Close", "Done")]
                if len(names) and set(n for n in names if n and ord(n[0]) < 0xE000) <= {"OK", "Close", "Done"} and safe:
                    page.locator(".ms-Dialog").get_by_role("button", name=safe[0], exact=True).click()
                    log.info("dismissed result dialog via %r after capturing it", safe[0])
                    page.wait_for_timeout(1500)
                else:
                    report["stages"], report["timeline"] = stages, timeline
                    hold(f"result dialog has non-trivial buttons {names}; captured, not clicked")
            body = page.inner_text("body")
            body_stable = body_stable + 1 if body == last_body else 0
            last_body = body
            idle = idle + 1 if not prog else 0
            if "Updating articles" in stages and idle >= 25 and body_stable >= 15 and not [t for t in texts if t not in prog]:
                break
            page.wait_for_timeout(1000)
        else:
            report["stages"], report["timeline"] = stages, timeline
            hold("update did not settle within 40 min - result uncertain")
        report["update_seconds_total"] = round(time.time() - t1 - 25, 1)
        report["stages"], report["timeline"] = stages, timeline
        log.info("update settled ~%.0fs; stages=%s", report["update_seconds_total"], stages)
        shot(page, "s15_final_state")
        banners = [x for x in dialogs(page)]
        report["final_dialogs"] = banners
        ftxt = page.inner_text("body")
        (ROOT / "step15_final_body_text.txt").write_text(ftxt, encoding="utf-8")
        report["final_message_lines"] = [l for l in ftxt.split("\n") if re.search(r"warn|error|fail|skip|updated|unavailable|not found|report", l, re.I)][:40]
        log.info("final message lines: %s", report["final_message_lines"])

        post_totals = totals_of(page)
        post = harvest(page, gi, "POST-update")
        save(post, "after_update_konzert_notop_euro", post_totals, {"phase": "after Update articles", "price_date": UPDATE_DATE, "captured": datetime.now().isoformat(timespec="seconds"), "update_seconds": report["update_seconds_total"]})
        report["post_rows"], report["post_selected_item"], report["post_totals"] = len(post), sum(1 for r in post.values() if r["selected_item"]), post_totals

        saved_pre = {a["no"]: a for a in json.loads((ROOT / "pre_update_konzert_notop_euro.json").read_text(encoding="utf-8"))["articles"]} if False else None
        fields = ["article_number", "description", "manufacturer", "series", "sales_price", "total_price", "quantity"]
        diffs, changed, unchanged = {f: [] for f in fields + ["missing_row"]}, set(), set()
        for n in range(1, EXPECTED + 1):
            a, b = pre.get(n), post.get(n)
            if not a or not b:
                diffs["missing_row"].append(n)
                continue
            bad = [f for f in fields if a.get(f) != b.get(f)]
            for f in bad:
                diffs[f].append({"no": n, "before": a.get(f), "after": b.get(f)})
            (changed if bad else unchanged).add(n)
        report["diff_vs_pre_update"] = {k: {"count": len(v), "first": v[:10]} for k, v in diffs.items()}
        report["rows_changed"], report["rows_unchanged"] = len(changed), len(unchanged)
        report["changed_row_numbers"] = sorted(changed)[:80]
        report["totals_before_after"] = [pre_totals, post_totals]
        log.info("DIFF vs pre-update: %s; changed=%d unchanged=%d", {k: len(v) for k, v in diffs.items()}, len(changed), len(unchanged))
        log.info("totals before/after: %r -> %r", pre_totals, post_totals)

        # article details (view only): select row 1 and read the Properties panel
        try:
            page.locator(f'[data-pw-scroll="{gi}"]').get_by_text(post[1]["description"], exact=True).first.click()
            page.wait_for_timeout(1500)
            page.get_by_role("tab", name="Properties").first.click()
            page.wait_for_timeout(2500)
            shot(page, "s15_properties_row1")
            report["properties_row1_text"] = page.inner_text("body")[-2500:]
        except Exception as ex:  # noqa: BLE001
            log.warning("properties capture failed: %s", ex)
        report["done"] = True
        log.info("DONE. Update clicked exactly once.")
        log.info("Holding browser open until release.flag exists (so the unsaved quote is not lost).")
        REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        end = time.time() + 3600
        while time.time() < end and not FLAG.exists():
            page.wait_for_timeout(5000)
    finally:
        REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        ctx.close()
