"""Step 23 (= step18 + ONE GLOBAL MIGRATION DECISION PER BATCH, see pcon_migration.BatchMigrationPolicy; PARTIAL status when migration is skipped).
Step 18 text follows. Step 18: batch proof of concept. For every OBX under the source folder (recursive), in its OWN disposable quote and its OWN headless session:
import -> verify -> verify all articles selected -> Update articles (runtime date, three Header Data checkboxes unchecked, ONE click) ->
capture + auto-close Update status popup -> Export 'pCon Article list (OBX)' / all items -> validate the export -> close without saving.
Never saves quotes, never touches the source files, never clicks Update twice for a file (resume skips any file whose Update was already clicked).
usage: step23_batch_obx.py SOURCE_DIR MM/DD/YYYY [--inventory-only] [--only SUBSTR ...] [--batch-id ID]
The migration decision is asked at most ONCE per run (= one batch) in a separate desktop popup, stored for this batch only and applied to every later
migration-required file by clicking Yes/No on that file's own pCon dialog. A new run = a new batch = no inherited decision."""
import argparse
import base64
import csv
import hashlib
import json
import logging
import re
import struct
import time
import traceback
import xml.etree.ElementTree as ET
import sys
import zlib
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, r"C:\pcon_automation")
import pcon_migration as pm  # noqa: E402

ROOT = Path(r"C:\pcon_automation")
PROFILE = ROOT / "chrome_profile"
RUNS = ROOT / "batch_runs_step23"
EXPORTS = ROOT / "batch_exports_step23"
REPORT_DIR = ROOT
MANIFEST = ROOT / "manifest" / "manifest.json"
MDI_CLOSE = "\U000f0156"
MDI_MENU = 'i[data-icon-name="mdi-menu"]'
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

UPDATE_DATE = UPD_ISO = SRC_DIR = None
HEADED = False  # --headed shows the pCon browser window (the migration decision popup is a desktop window either way)
args = None


def parse_args(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("source_dir")
    ap.add_argument("update_date", help="MM/DD/YYYY, supplied at runtime")
    ap.add_argument("--inventory-only", action="store_true")
    ap.add_argument("--only", nargs="*", default=None, help="process only files whose relative path contains one of these substrings")
    ap.add_argument("--batch-id", default=None)
    ap.add_argument("--headed", action="store_true", help="visible browser window instead of headless")
    return ap.parse_args(argv)


def configure(update_date, source_dir):
    global UPDATE_DATE, UPD_ISO, SRC_DIR
    if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", update_date):
        raise SystemExit("update date must be MM/DD/YYYY")
    UPDATE_DATE = update_date
    UPD_ISO = f"{UPDATE_DATE[6:]}-{UPDATE_DATE[:2]}-{UPDATE_DATE[3:5]}"
    SRC_DIR = Path(source_dir)


RUNS.mkdir(exist_ok=True)
EXPORTS.mkdir(exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(ROOT / "step23_batch.log", encoding="utf-8"), logging.StreamHandler()])
log = logging.getLogger("batch")


class FileStop(Exception):
    """This file cannot continue safely; the session is closed and the batch moves on."""


class BatchAbort(Exception):
    """Environment problem (e.g. not authenticated): every later file would fail the same way."""


# ----------------------------------------------------------------------------- inventory
def article_final(a):
    e = a.find("artNr[@type='final']")
    return e.text if e is not None else None


def build_inventory():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    by_name = {f["filename"]: f for f in manifest["files"]}
    recs = []
    for p in sorted(SRC_DIR.rglob("*")):
        if not (p.is_file() and p.suffix.lower() == ".obx"):
            continue
        data = p.read_bytes()
        root = ET.fromstring(data)
        items = root.find("items")
        top = items.findall("bskArticle") if items is not None else []
        finals = [article_final(a) for a in top]
        cur = Counter()
        for a in top:
            for ip in a.findall("itemPrice"):
                cur[ip.get("currency")] += 1
        m = by_name.get(p.name, {})
        rec = {"relative_path": str(p.relative_to(SRC_DIR)), "relative_folder": str(p.parent.relative_to(SRC_DIR)), "filename": p.name, "full_path": str(p),
               "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "root_tag": root.tag,
               "article_count": len(top), "bskArticle_total_incl_nested": sum(1 for _ in root.iter("bskArticle")),
               "item_types": dict(Counter(a.get("itemType") for a in top)), "currency": ",".join(sorted(c for c in cur if c)) or None,
               "manufacturers": sorted({(a.find("manufacturer").get("id") if a.find("manufacturer") is not None else None) or "" for a in top}),
               "series": sorted({(a.find("series").get("id") if a.find("series") is not None else None) or "" for a in top}),
               "manifest_sha256_match": (m.get("sha256") == hashlib.sha256(data).hexdigest()) if m else None,
               "manifest_article_count": m.get("bskArticle_tags") if m else None, "finals": finals}
        recs.append(rec)
    owners = defaultdict(set)
    for r in recs:
        for n in set(r["finals"]):
            owners[n].add(r["relative_path"])
    for r in recs:
        shared = [n for n in set(r["finals"]) if len(owners[n]) > 1]
        r["article_numbers_shared_with_other_files"] = len(shared)
        r["duplicate_numbers_inside_file"] = len(r["finals"]) - len(set(r["finals"]))
        r["same_article_set_as"] = [o["relative_path"] for o in recs if o is not r and Counter(o["finals"]) == Counter(r["finals"])]
        r["files_sharing_numbers"] = sorted({f for n in shared for f in owners[n] if f != r["relative_path"]})
    return recs


def write_inventory(recs):
    cols = ["relative_folder", "filename", "relative_path", "size_bytes", "sha256", "article_count", "bskArticle_total_incl_nested", "item_types", "currency", "manufacturers", "series",
            "manifest_sha256_match", "manifest_article_count", "duplicate_numbers_inside_file", "article_numbers_shared_with_other_files", "same_article_set_as", "files_sharing_numbers"]
    with open(REPORT_DIR / "step23_file_inventory.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in recs:
            w.writerow([json.dumps(r[c], ensure_ascii=False) if isinstance(r[c], (list, dict)) else r[c] for c in cols])


# ----------------------------------------------------------------------------- page helpers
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
  return {i, sh: e.scrollHeight, ch: e.clientHeight, w: e.clientWidth, pipes: t.split(' | ').length - 1}; })
"""
CELLS_JS = """
(idx) => { const root = idx === null ? document : document.querySelector(`[data-pw-scroll="${idx}"]`);
  return [...root.querySelectorAll('.ms-List-cell')].map(c => ({text: c.innerText || '', sel: !!c.querySelector('[class*=SelectedItem]'),
    qty: [...c.querySelectorAll('input')].map(i => i.value)})); }
"""


class Run:
    """Per-file context: logging handler, screenshot counter, page."""
    def __init__(self, rec, idx):
        self.rec = rec
        self.dir = RUNS / f"{idx:02d}_{Path(rec['filename']).stem}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.n = 0
        self.page = None
        self.handler = logging.FileHandler(self.dir / "run.log", encoding="utf-8")
        self.handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(self.handler)

    def shot(self, name):
        self.n += 1
        path = self.dir / f"{self.n:02d}_{name}.png"
        try:
            self.page.screenshot(path=str(path))
            log.info("screenshot %s", path.name)
        except Exception as ex:  # noqa: BLE001
            log.warning("screenshot failed: %s", ex)

    def close(self):
        log.removeHandler(self.handler)
        self.handler.close()


def dialogs(page):
    out = []
    for sel in ("[role=dialog]", "[role=alertdialog]", ".ms-Dialog", ".ms-MessageBar"):
        els = page.locator(sel)
        for i in range(els.count()):
            if els.nth(i).is_visible():
                out.append((sel, els.nth(i).inner_text()[:1500]))
    return out


def wait_stable_text(page, minimum=60, rounds=4, tries=60):
    last, stable = "", 0
    for _ in range(tries):
        text = page.inner_text("body")
        stable = stable + 1 if text == last and len(text) > minimum else 0
        last = text
        if stable >= rounds:
            return last
        page.wait_for_timeout(1000)
    return last


def totals_of(page):
    m = re.search(r"Net Value for Item:[^\n]*", page.inner_text("body"))
    return m.group(0).replace("\xa0", " ") if m else None


def parse_cell(text):
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    if not lines or not re.fullmatch(r"\d+", lines[0]):
        return None
    info = next((i for i, l in enumerate(lines) if " | " in l), None)
    if info is None:
        return {"no": int(lines[0]), "article_number": None, "lines": lines[:8]}
    parts = [x.strip() for x in lines[info].split(" | ")]
    prices = [l for l in lines[info + 1:] if re.fullmatch(r"[\d,\.]+", l)]
    return {"no": int(lines[0]), "description": lines[info - 1] if info >= 2 else None, "article_number": parts[0],
            "manufacturer": parts[1] if len(parts) > 1 else None, "series": parts[2] if len(parts) > 2 else None,
            "sales_price": prices[0] if prices else None, "total_price": prices[-1] if prices else None}


def read_cells(page, idx, rows):
    for c in page.evaluate(CELLS_JS, idx):
        pc = parse_cell(c["text"])
        if pc:
            pc["selected_item"] = c["sel"]
            pc["quantity"] = c["qty"][0] if c["qty"] else None
            pc["raw_head"] = c["text"][:160]
            old = rows.get(pc["no"])
            if old is None or not old.get("article_number") or pc.get("article_number"):
                rows[pc["no"]] = pc


def scan_grid(page, idx, frac, delay_ms=250):
    rows = {}
    if idx is None:  # list shorter than the viewport: nothing to scroll
        for _ in range(3):
            read_cells(page, None, rows)
            page.wait_for_timeout(1000)
        return rows, 1
    loc = page.locator(f'[data-pw-scroll="{idx}"]')
    loc.evaluate("e => e.scrollTop = 0")
    page.wait_for_timeout(600)
    steps, prev, at_bottom = 0, -1, 0
    while steps < 5000:
        read_cells(page, idx, rows)
        top, ch, sh = loc.evaluate("e => [e.scrollTop, e.clientHeight, e.scrollHeight]")
        if top + ch >= sh - 2 or top == prev:
            at_bottom += 1
            if at_bottom >= 3:
                break
            page.wait_for_timeout(1000)
            continue
        at_bottom, prev = 0, top
        loc.evaluate(f"e => e.scrollTop = e.scrollTop + e.clientHeight * {frac}")
        page.wait_for_timeout(delay_ms)
        steps += 1
    loc.evaluate("e => e.scrollTop = 0")
    return rows, steps + 1


def harvest(page, idx, expected, label):
    rows, steps = scan_grid(page, idx, 0.6)
    if len(rows) < expected:
        log.info("%s: first pass %d/%d rows, rescanning with smaller steps", label, len(rows), expected)
        rows2, steps2 = scan_grid(page, idx, 0.3)
        for n, pc in rows2.items():
            if n not in rows or not rows[n].get("article_number"):
                rows[n] = pc
        steps += steps2
    # rows rendered without their content (virtualised cells still loading): go back to each and wait for the content
    for attempt in range(6):
        bad = sorted(n for n in range(1, expected + 1) if not rows.get(n, {}).get("article_number"))
        if not bad or idx is None:
            break
        log.info("%s: %d rows without article number after pass (attempt %d), e.g. %s - revisiting", label, len(bad), attempt + 1, bad[:6])
        loc = page.locator(f'[data-pw-scroll="{idx}"]')
        sh = loc.evaluate("e => e.scrollHeight")
        for n in bad[::4] if len(bad) > 40 else bad:
            loc.evaluate(f"e => e.scrollTop = {max(0, int((n - 3) * sh / expected))}")
            page.wait_for_timeout(1200 + attempt * 600)
            read_cells(page, idx, rows)
        loc.evaluate("e => e.scrollTop = 0")
    still = [n for n in range(1, expected + 1) if not rows.get(n, {}).get("article_number")]
    log.info("%s harvest: %d rows (%d steps), SelectedItem=%d, rows still without article number=%d %s", label, len(rows), steps, sum(1 for r in rows.values() if r["selected_item"]), len(still), [rows.get(n, {}).get("raw_head") for n in still[:2]])
    return rows


def png_pixels(b):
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


# ----------------------------------------------------------------------------- export validation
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


def prices_of(a):
    return sorted((ip.get("type"), ip.get("currency"), ip.get("value")) for ip in a.findall("itemPrice"))


def text_of(a, xp):
    e = a.find(xp)
    return (e.text or "").strip() if e is not None else None


def verify_export(path, src_path):
    res = {"file": str(path), "bytes": path.stat().st_size, "non_empty": path.stat().st_size > 0}
    try:
        root = ET.parse(path).getroot()
    except Exception as ex:  # noqa: BLE001
        res.update(valid_xml=False, parse_error=repr(ex)[:300])
        return res
    items = root.find("items")
    exp = items.findall("bskArticle") if items is not None else []
    src_root = ET.parse(src_path).getroot()
    src = src_root.find("items").findall("bskArticle")
    ef, sf = [article_final(a) for a in exp], [article_final(a) for a in src]
    res.update(valid_xml=True, root_tag=root.tag, root_children=[c.tag for c in root], export_article_count=len(exp), source_article_count=len(src),
               article_numbers_match_in_order=ef == sf, article_numbers_match_as_multiset=Counter(ef) == Counter(sf),
               missing_from_export=sorted((Counter(sf) - Counter(ef)).elements())[:20], extra_in_export=sorted((Counter(ef) - Counter(sf)).elements())[:20])
    vi = root.find("versionInfo")
    res["export_writer"] = dict(vi.attrib) if vi is not None else None
    sv = src_root.find("versionInfo")
    res["source_writer"] = dict(sv.attrib) if sv is not None else None

    def pdate(a):
        e = a.find("priceDate")
        return e.get("value") if e is not None else None
    ed, sd = [pdate(a) for a in exp], [pdate(a) for a in src]
    res["priceDate_export_distinct"] = dict(Counter(ed))
    res["priceDate_source_distinct"] = dict(Counter(sd))
    res["articles_with_price_date_equal_update_date"] = sum(1 for d in ed if d == UPD_ISO)
    res["articles_price_date_unchanged_vs_source"] = sum(1 for a, b in zip(sd, ed) if a == b)
    res["updateState_export"] = dict(Counter(a.get("updateState") for a in exp))
    res["updateState_source"] = dict(Counter(a.get("updateState") for a in src))
    res["itemType_export"] = dict(Counter(a.get("itemType") for a in exp))
    n = min(len(src), len(exp))
    cmp = {"short_description": 0, "long_description": 0, "manufacturer_id": 0, "manufacturer_name": 0, "series_id": 0, "series_name": 0, "itemPrice_values": 0}
    agg_changed, agg_missing, agg_new = Counter(), Counter(), Counter()
    for s, e in zip(src, exp):
        cmp["short_description"] += text_of(s, "description[@type='short']/text[@lang='en']") != text_of(e, "description[@type='short']/text[@lang='en']")
        cmp["long_description"] += text_of(s, "description[@type='long']/text[@lang='en']") != text_of(e, "description[@type='long']/text[@lang='en']")
        cmp["manufacturer_id"] += (s.find("manufacturer").get("id") if s.find("manufacturer") is not None else None) != (e.find("manufacturer").get("id") if e.find("manufacturer") is not None else None)
        cmp["manufacturer_name"] += text_of(s, "manufacturer/name[@lang='en']") != text_of(e, "manufacturer/name[@lang='en']") and text_of(s, "manufacturer/name[@lang='en']") != text_of(e, "manufacturer/name")
        cmp["series_id"] += (s.find("series").get("id") if s.find("series") is not None else None) != (e.find("series").get("id") if e.find("series") is not None else None)
        cmp["series_name"] += text_of(s, "series/name[@lang='en']") != text_of(e, "series/name[@lang='en']") and text_of(s, "series/name[@lang='en']") != text_of(e, "series/name")
        cmp["itemPrice_values"] += [x for x in prices_of(s)] != [x for x in prices_of(e)]
        fs, fe = {}, {}
        _flat(s, "", fs)
        _flat(e, "", fe)
        for k in fs.keys() | fe.keys():
            gk = re.sub(r"#\d+", "", re.sub(r"feature\[(?:id=feature\.\d+,)?name=\w+\]", "feature[*]", k))
            gk = re.sub(r"\[lang=[^\]]*\]", "[lang]", gk)
            gk = re.sub(r"\[id=feature\.\d+,name=\w+\]", "[feature]", gk)
            if k not in fe:
                agg_missing[gk] += 1
            elif k not in fs:
                agg_new[gk] += 1
            elif fs[k] != fe[k]:
                agg_changed[gk] += 1
    res["field_differences_count_of_articles"] = cmp
    res["structure_changed_paths_top"] = dict(agg_changed.most_common(15))
    res["structure_missing_in_export_top"] = dict(agg_missing.most_common(15))
    res["structure_new_in_export_top"] = dict(agg_new.most_common(15))
    return res


# ----------------------------------------------------------------------------- Step 23: update outcome + migration policy
POLICY = None  # set by main(): a NEW BatchMigrationPolicy per batch (decision reset)
BATCH_STOP_STATUSES = {"stopped_cancelled", "stopped_popup_failed", "stopped_undetermined"}


def finish_update(page, run, r, policy, label, self_test=None):
    """Runs pcon_migration.monitor_update after the single Update click and maps its evidence into the file result r."""
    res = pm.monitor_update(page, run.dir, log, run.shot, self_test_decision=self_test, policy=policy, file_label=label)
    r["update_monitor_status"] = res["status"]
    r["stages"] = res["stages"]
    r["update_seconds"] = res.get("seconds_to_final_popup")
    if res.get("final_popup_captured"):
        ft = res["final_popup_text"]
        r["popup_text"], r["popup_captured"] = ft, True
        r["popup_counts"] = {k.strip(): int(v) for k, v in re.findall(r"([A-Za-z][A-Za-z ]+?)\s*:\s*(\d+)", ft)}
        r["articles_updated_reported"] = res.get("articles_updated")
    r["popup_closed"] = res.get("final_popup_closed")
    r["close_button_matches"] = res.get("close_button_matches")
    r["articles_requiring_migration"] = res.get("articles_requiring_migration")
    for w in res.get("warnings", []):
        r["warnings"].append({"popup_line": w})
    r["errors"].extend(res.get("errors", []))
    seen = bool(res.get("migration_dialog_seen"))
    dec = res.get("decision") if res.get("decision") in ("yes", "no") else None
    r["migration"] = {
        "dialog_seen": seen,
        "required": seen or bool(res.get("articles_requiring_migration")),
        "decision": dec,
        "decision_raw": res.get("decision"),
        "decision_source": res.get("decision_source"),
        "popup_shown_for_this_file": res.get("popup_shown_for_this_file"),
        "clicked_by_script": res.get("clicked_button"),
        "answered_directly_in_pcon": bool(res.get("answered_directly_in_pcon")),
        "migration_authorized": (dec == "yes") if dec else None,
        "configuration_deviations_possible": dec == "yes",
        "articles_requiring_migration_reported": res.get("articles_requiring_migration"),
        "count_source": res.get("migration_count_source"),
        "batch_id": policy.batch_id if policy else None,
        "batch_decision_at_this_time": policy.decision if policy else None,
    }
    return res["status"]


def process_after_update(page, run, r, policy, label, self_test=None):
    st = finish_update(page, run, r, policy, label, self_test)
    if st != "completed":
        r["stop_batch"] = st in BATCH_STOP_STATUSES
        raise FileStop(f"update monitor ended with status '{st}': " + "; ".join(r.get("errors", [])[-2:]))
    if r.get("popup_closed") is not True:
        raise FileStop("final popup did not close")


def compute_status(r, expected):
    """PASS only when ALL articles were updated and every validation passed; PARTIAL when the update completed but fewer articles were updated
    (e.g. migration skipped) and everything else is consistent; NOT VERIFIED when Update was clicked but no final result was captured; FAIL otherwise."""
    v = r.get("export_verification") or {}
    fd = v.get("field_differences_count_of_articles") or {}
    upd = r.get("articles_updated_reported")
    mig = r.get("migration") or {}
    core = {
        "import_count_and_numbers": r.get("imported_rows") == expected and r.get("article_numbers_match_in_order") is True,
        "all_selected": r.get("selected_count") == expected,
        "checkboxes_unchecked_verified": r.get("checkboxes_verified_unchecked") is True,
        "update_clicked_once": r.get("update_clicked") is True and "update_clicked_at" in r,
        "popup_captured_and_closed": bool(r.get("popup_captured") and r.get("popup_closed")),
        "export_valid": r.get("export_succeeded") is True,
        "export_count_and_numbers": v.get("export_article_count") == expected and v.get("article_numbers_match_in_order") is True,
        "export_descriptions_mfr_series_match": bool(fd) and all(fd.get(k, 1) == 0 for k in ("short_description", "long_description", "manufacturer_id", "series_id")),
        "export_price_date_matches_reported_updates": upd is not None and v.get("articles_with_price_date_equal_update_date") == upd,
        "cleanup": r.get("session_closed_without_saving") is True,
    }
    full = {"popup_updated_equals_selected": upd == expected, "export_price_date_all_updated": v.get("articles_with_price_date_equal_update_date") == expected}
    checks = {**core, **full}
    r["checks"] = checks
    if upd is not None and upd < expected:
        r["partial"] = {"articles_updated": upd, "articles_in_file": expected, "articles_not_updated": expected - upd,
                        "articles_requiring_migration": r.get("articles_requiring_migration"), "migration_decision": mig.get("decision")}
    if all(checks.values()):
        r["status"], r["status_reason"] = "PASS", "all checks passed" + (" (migration was authorized by the user: configuration deviations may have occurred)" if mig.get("decision") == "yes" else "")
    elif r.get("update_clicked") and not r.get("popup_captured"):
        r["status"], r["status_reason"] = "NOT VERIFIED", "Update was clicked but the final result was not captured: " + "; ".join(r["errors"])
    elif all(core.values()) and upd is not None and upd < expected:
        why = "migration skipped by the batch decision (No)" if mig.get("decision") == "no" else "fewer articles updated than selected"
        r["status"] = "PARTIAL"
        r["status_reason"] = f"PARTIAL: {upd} of {expected} articles updated, {r.get('articles_requiring_migration')} reported as requiring migration; {why}"
    else:
        r["status"], r["status_reason"] = "FAIL", "failed checks: " + ", ".join(k for k, ok in checks.items() if not ok) + ((" | " + "; ".join(r["errors"])) if r["errors"] else "")
    return r["status"]


# ----------------------------------------------------------------------------- one file
def process_file(pw, rec, idx, total):
    run = Run(rec, idx)
    stem = Path(rec["filename"]).stem
    export_target = EXPORTS / f"{stem}_updated.obx"
    r = {"filename": rec["filename"], "relative_folder": rec["relative_folder"], "relative_path": rec["relative_path"], "source_bytes": rec["size_bytes"],
         "source_article_count": rec["article_count"], "manifest_article_count": rec["manifest_article_count"], "currency": rec["currency"],
         "update_date": UPDATE_DATE, "started": datetime.now().isoformat(timespec="seconds"), "update_clicked": False, "status": "NOT VERIFIED",
         "phase": "start", "warnings": [], "errors": [], "evidence_dir": str(run.dir), "export_file": None}
    expected = rec["article_count"]
    log.info("=== [%d/%d] %s (%d articles, %.2f MB) ===", idx, total, rec["relative_path"], expected, rec["size_bytes"] / 1e6)
    if export_target.exists():
        r["status"], r["status_reason"] = "NOT VERIFIED", f"export target already exists, refusing to overwrite or reprocess: {export_target.name}"
        run.close()
        return r
    data = Path(rec["full_path"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != rec["sha256"]:
        r["status"], r["status_reason"] = "FAIL", "source hash changed since inventory"
        run.close()
        return r
    ctx = None
    t_file = time.time()

    def phase(name):
        r["phase"] = name
        r.setdefault("phase_times", {})[name] = round(time.time() - t_file, 1)
        log.info("[%s] phase: %s", stem, name)

    try:
        ctx = pw.chromium.launch_persistent_context(user_data_dir=str(PROFILE), headless=not HEADED, viewport={"width": 1440, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        run.page = page
        downloads = []
        page.on("download", lambda dl: downloads.append(dl))
        phase("open")
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            raise BatchAbort("not authenticated in headless profile")
        if "New Quote" not in page.inner_text("body") or dialogs(page):
            raise FileStop(f"unexpected start state: {dialogs(page)}")
        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        page.wait_for_timeout(3000)
        close = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        if close.count() > 1:
            raise FileStop(f"close button count {close.count()}")
        if close.count() == 1:
            close.click()
        page.wait_for_timeout(1500)
        if re.search(r"\n\d+\n", page.inner_text("body")) and "No articles yet" not in page.inner_text("body"):
            raise FileStop("new quote is not empty")

        # ---- import
        phase("import")
        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click()
        page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        page.locator(".ms-Dialog").wait_for(state="visible", timeout=15000)
        t0 = time.time()
        res = page.evaluate(DROP_JS, {"b64": base64.b64encode(data).decode(), "name": rec["filename"]})
        if not res.get("ok"):
            raise FileStop(f"drop failed: {res}")
        limit = max(600, 120 + rec["size_bytes"] / 1e6 * 180)
        last, stable = "", 0
        while time.time() < t0 + limit:
            text = page.inner_text("body")
            stable = stable + 1 if (text == last and "No articles yet" not in text and not dialogs(page)) else 0
            last = text
            if stable >= 8:
                break
            page.wait_for_timeout(1000)
        if stable < 8:
            run.shot("import_not_settled")
            raise FileStop(f"import did not settle in {limit:.0f}s")
        r["import_seconds"] = round(time.time() - t0, 1)
        page.wait_for_timeout(3000)
        r["totals_after_import"] = totals_of(page)
        run.shot("after_import")
        msgs = [d for d in dialogs(page) if d[0] == ".ms-MessageBar"]
        if msgs:
            r["warnings"].append({"after_import_messagebar": [m[1] for m in msgs]})

        # ---- verify import
        phase("verify_import")
        scrollers = page.evaluate(SCROLLERS_JS)
        grid_c = [s for s in scrollers if s["pipes"] >= 3]
        if grid_c:
            gi = max(grid_c, key=lambda s: s["sh"])["i"]
        elif expected <= 12 and page.locator(".ms-List-cell").count() > 0:
            gi = None  # short list that fits on screen: read it in place
        else:
            raise FileStop("grid scroller not found")
        rows = harvest(page, gi, expected, "IMPORTED")
        r["imported_rows"] = len(rows)
        got = [rows[n]["article_number"] if n in rows else None for n in range(1, expected + 1)]
        src_f = rec["finals"]
        r["missing_numbers"] = sorted((Counter(src_f) - Counter(x for x in got if x)).elements())[:50]
        r["unexpected_numbers"] = sorted((Counter(x for x in got if x) - Counter(src_f)).elements())[:50]
        r["extra_row_numbers_beyond_expected"] = sorted(n for n in rows if n > expected)[:20]
        r["article_numbers_match_in_order"] = got == src_f
        r["manifest_count_match"] = (str(rec["manifest_article_count"]) == str(expected)) if rec["manifest_article_count"] is not None else None
        r["selected_count"] = sum(1 for n in range(1, expected + 1) if rows.get(n, {}).get("selected_item"))
        log.info("[%s] imported=%d expected=%d order_match=%s selected=%d missing=%d unexpected=%d", stem, len(rows), expected, r["article_numbers_match_in_order"], r["selected_count"], len(r["missing_numbers"]), len(r["unexpected_numbers"]))
        if len(rows) != expected or not r["article_numbers_match_in_order"]:
            raise FileStop("imported articles do not match the source (count/order)")
        if r["selected_count"] != expected:
            raise FileStop(f"selected count {r['selected_count']} != imported {expected}; Update not clicked")

        # ---- Update articles options
        phase("update_options")
        dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
        if dots.count() != 1:
            raise FileStop("three-dot button not unique")
        dots.click()
        page.wait_for_timeout(1500)
        upd = page.get_by_role("menuitem", name="Update articles")
        if upd.count() != 1 or not upd.is_enabled():
            raise FileStop(f"Update articles not unique/enabled: {upd.count()}")
        upd.click()
        page.wait_for_timeout(2000)
        dlg_all = page.locator(".ms-Dialog").filter(has_text="Price date for article update")
        if dlg_all.count() != 1:
            run.shot("options_missing")
            raise FileStop(f"options dialog not found: {dialogs(page)}")
        dlg = dlg_all.first
        date_radio = dlg.get_by_role("radio", name="Date", exact=True)
        if date_radio.count() != 1:
            raise FileStop("Date radio not unique")
        if not date_radio.is_checked():
            date_radio.check()
        date_re = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
        dfield = dlg.get_by_text(date_re)
        if dfield.count() != 1:
            raise FileStop(f"date field not unique: {dfield.count()}")
        mm, dd, yy = UPDATE_DATE.split("/")
        month_name = MONTHS[int(mm) - 1]
        dfield.click()
        page.wait_for_timeout(1500)
        day_re = re.compile(rf"(^|\D){int(dd)}\D.*{month_name}.*{yy}|{month_name}.*\D{int(dd)}\D.*{yy}")
        days = page.locator("[aria-label]").filter(has_text=re.compile(rf"^{int(dd)}$"))
        cands = [d for d in days.all() if day_re.search(d.get_attribute("aria-label") or "")]
        if len(cands) != 1:
            run.shot("calendar_problem")
            raise FileStop(f"calendar day button not unique for {UPDATE_DATE}: {len(cands)} (date must be in the month the picker opens on)")
        cands[0].focus()
        page.keyboard.press("Enter")  # keyboard, not mouse: a click can fall through onto the checkbox beneath the closing calendar
        page.wait_for_timeout(2000)
        if dlg_all.count() != 1:
            raise FileStop("options dialog disappeared while setting the date")
        labels = ("Update quote default price date", "Reset quote tax rates", "Reset quote exchange rates")

        def verify_options():
            dom = dlg.locator("input[type=checkbox]").evaluate_all("els => els.map(e => ({checked: e.checked, label: ((e.closest('.ms-Checkbox') || e.parentElement).innerText || '').trim().split('\\n').pop().trim()}))")
            boxes = dlg.locator(".ms-Checkbox-checkbox")
            visual = []
            if boxes.count() == 3:
                for i in range(3):
                    bb = boxes.nth(i).bounding_box()
                    png = page.screenshot(clip={"x": bb["x"], "y": bb["y"], "width": bb["width"], "height": bb["height"]})
                    w, h, bpp, prow = png_pixels(png)
                    inner = [sum(rw[x * bpp:x * bpp + 3]) / 3 for rw in prow[4:h - 4] for x in range(4, w - 4)]
                    visual.append(round(min(inner), 1) if inner else None)
            out = {"dom": dom, "visual_min_inner_brightness": visual,
                   "date_text": dlg.get_by_text(date_re).first.inner_text().strip() if dlg.get_by_text(date_re).count() == 1 else None,
                   "date_radio_checked": date_radio.is_checked()}
            ok = (len(dom) == 3 and [d["label"] for d in dom] == list(labels) and all(d["checked"] is False for d in dom)
                  and len(visual) == 3 and all(v is not None and v >= 230 for v in visual) and out["date_text"] == UPDATE_DATE and out["date_radio_checked"])
            return ok, out

        ok1, v1 = verify_options()
        run.shot("options_verified")
        ok2, v2 = verify_options()
        run.shot("options_pre_click")
        r["options_verification"], r["options_verification_pre_click"] = v1, v2
        r["checkboxes_verified_unchecked"] = bool(ok1 and ok2)
        if not (ok1 and ok2):
            raise FileStop(f"options verification failed; Update NOT clicked: {v2}")
        btn = dlg.get_by_role("button", name="Update", exact=True)
        if btn.count() != 1 or not btn.is_enabled():
            raise FileStop(f"Update button not unique/enabled: {btn.count()}")

        # ---- THE ONE CLICK
        phase("update_running")
        r["update_clicked"] = True  # set BEFORE the click: from here on this file is never re-run automatically
        r["update_clicked_at"] = datetime.now().isoformat(timespec="seconds")
        (run.dir / "result.json").write_text(json.dumps(r, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        btn.click()
        log.info("[%s] CLICKED Update once at %s", stem, r["update_clicked_at"])
        process_after_update(page, run, r, POLICY, rec["filename"])  # migration dialog (batch policy), final popup capture + close; raises FileStop otherwise
        phase("final_popup")

        # ---- export
        phase("export")
        page.locator(MDI_MENU).click()
        page.wait_for_timeout(1200)
        page.get_by_text("Export", exact=True).click()
        page.wait_for_timeout(1200)
        item = page.get_by_text("pCon Article list (OBX)", exact=True)
        if item.count() != 1:
            raise FileStop(f"export menu item not unique: {item.count()}")
        item.click()
        page.wait_for_timeout(2000)
        edlg = page.locator(".ms-Dialog").filter(has_text="Export Options")
        if edlg.count() != 1:
            run.shot("export_dialog_missing")
            raise FileStop(f"Export Options dialog not found: {dialogs(page)}")
        edlg = edlg.first
        radio_all = edlg.get_by_role("radio", name="all items", exact=True)
        if radio_all.count() != 1:
            raise FileStop("'all items' radio not unique")
        if not radio_all.is_checked():
            radio_all.check()
        r["export_all_items_selected"] = radio_all.is_checked()
        run.shot("export_options")
        if not r["export_all_items_selected"]:
            raise FileStop("'all items' not selected")
        ex_btn = edlg.get_by_role("button", name="Export", exact=True)
        if ex_btn.count() != 1:
            raise FileStop(f"Export button not unique: {ex_btn.count()}")
        t2 = time.time()
        ex_btn.click()
        while time.time() < t2 + 3600 and not downloads:
            page.wait_for_timeout(500)
        if not downloads:
            run.shot("no_download")
            raise FileStop("no download event within 60 min")
        r["export_seconds"] = round(time.time() - t2, 1)
        r["export_suggested_filename"] = downloads[0].suggested_filename
        downloads[0].save_as(str(export_target))
        r["export_file"] = str(export_target)
        r["export_bytes"] = export_target.stat().st_size
        run.shot("after_export")
        log.info("[%s] export saved %s (%d bytes, %.1fs)", stem, export_target.name, r["export_bytes"], r["export_seconds"])
        phase("validate_export")
        v = verify_export(export_target, Path(rec["full_path"]))
        r["export_verification"] = v
        r["export_succeeded"] = bool(v.get("valid_xml") and v.get("non_empty"))
        r["exported_article_count"] = v.get("export_article_count")
        phase("done")
    except BatchAbort:
        raise
    except FileStop as ex:
        r["errors"].append(str(ex))
        if r.get("stop_batch"):
            log.error("[%s] this stop also ends the batch (no decision / cancelled): remaining files will not be processed", stem)
        log.error("[%s] STOP: %s", stem, ex)
        if run.page is not None:
            run.shot("stop_state")
    except Exception as ex:  # noqa: BLE001
        r["errors"].append(f"unexpected {type(ex).__name__}: {ex}"[:600])
        log.error("[%s] unexpected error: %s", stem, traceback.format_exc()[-1500:])
        try:
            if run.page is not None:
                run.shot("error_state")
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            if ctx is not None:
                ctx.close()
                r["session_closed_without_saving"] = True
        except Exception as ex:  # noqa: BLE001
            r["session_closed_without_saving"] = False
            r["errors"].append(f"cleanup error: {ex!r}"[:300])
        r["finished"] = datetime.now().isoformat(timespec="seconds")
        r["seconds_total"] = round(time.time() - t_file, 1)

    # ---- status
    compute_status(r, expected)
    (run.dir / "result.json").write_text(json.dumps(r, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    log.info("[%s] RESULT %s - %s", stem, r["status"], r["status_reason"])
    run.close()
    return r


# ----------------------------------------------------------------------------- reports
def write_reports(inv, results, started, finished=None):
    done = [x for x in results if x["status"] != "NOT PROCESSED"]
    tot = lambda k: sum((x.get(k) or 0) for x in results)  # noqa: E731
    summary = {
        "files_discovered": len(inv), "files_processed": len([x for x in results if x.get("update_clicked") or x.get("phase") not in (None, "start")]),
        "files_passed": sum(1 for x in results if x["status"] == "PASS"), "files_failed": sum(1 for x in results if x["status"] == "FAIL"),
        "files_not_verified": sum(1 for x in results if x["status"] == "NOT VERIFIED"),
        "files_partial": sum(1 for x in results if x["status"] == "PARTIAL"),
        "files_not_processed": sum(1 for x in results if x["status"] == "NOT PROCESSED"),
        "files_requiring_migration": sum(1 for x in results if (x.get("migration") or {}).get("required")),
        "total_articles_requiring_migration_reported": sum(((x.get("migration") or {}).get("articles_requiring_migration_reported") or 0) for x in results),
        "total_articles_not_updated_in_partial_files": sum(((x.get("partial") or {}).get("articles_not_updated") or 0) for x in results),
        "total_source_articles": sum(r["article_count"] for r in inv), "total_imported_articles": tot("imported_rows"), "total_selected_articles": tot("selected_count"),
        "total_updated_articles_reported_by_popup": tot("articles_updated_reported"),
        "total_exported_articles": tot("exported_article_count"), "export_failures": sum(1 for x in results if not x.get("export_succeeded")),
    }
    batch_complete = (summary["files_discovered"] == len(results) and summary["files_passed"] == len(results))  # PARTIAL / NOT PROCESSED are never full success
    report = {"update_date_runtime_argument": UPDATE_DATE, "source_dir": str(SRC_DIR), "started": started, "finished": finished,
              "batch_fully_successful": bool(batch_complete), "batch_proof_successful": bool(batch_complete),
              "migration_policy": (POLICY.snapshot() if POLICY else None), "summary": summary,
              "inventory": [{k: v for k, v in r.items() if k != "finals"} for r in inv], "results": results}
    (REPORT_DIR / "step23_batch_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    cols = ["relative_folder", "filename", "status", "status_reason", "source_bytes", "source_article_count", "imported_rows", "missing_numbers", "unexpected_numbers", "selected_count",
            "update_date", "checkboxes_verified_unchecked", "update_clicked", "articles_updated_reported", "articles_requiring_migration", "migration_required", "migration_decision_applied",
            "migration_decision_source", "migration_popup_shown_for_this_file", "migration_authorized", "configuration_deviations_possible", "warnings", "errors", "popup_captured", "popup_closed", "export_succeeded",
            "export_file", "export_bytes", "exported_article_count", "article_numbers_match_in_order", "price_date_all_updated", "price_date_distinct_in_export", "update_seconds", "export_seconds", "seconds_total", "evidence_dir"]
    with open(REPORT_DIR / "step23_batch_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for x in results:
            v = x.get("export_verification") or {}
            row = dict(x)
            row["price_date_all_updated"] = (v.get("articles_with_price_date_equal_update_date") == x.get("source_article_count")) if v else None
            row["price_date_distinct_in_export"] = v.get("priceDate_export_distinct")
            m = x.get("migration") or {}
            row.update(migration_required=m.get("required"), migration_decision_applied=m.get("decision") or m.get("decision_raw"), migration_decision_source=m.get("decision_source"),
                       migration_popup_shown_for_this_file=m.get("popup_shown_for_this_file"), migration_authorized=m.get("migration_authorized"),
                       configuration_deviations_possible=m.get("configuration_deviations_possible"))
            w.writerow([json.dumps(row.get(c), ensure_ascii=False) if isinstance(row.get(c), (list, dict)) else row.get(c) for c in cols])
    return summary


def run_batch(todo, inv, process_fn, policy, started, report_fn=None):
    """Process files one by one. Stops the batch when the migration decision was cancelled/undetermined; remaining files are recorded as NOT PROCESSED."""
    report_fn = report_fn or write_reports
    results = []
    for rec in todo:
        idx = inv.index(rec) + 1
        prior = RUNS / f"{idx:02d}_{Path(rec['filename']).stem}" / "result.json"
        if prior.exists():
            pr = json.loads(prior.read_text(encoding="utf-8"))
            if pr.get("update_clicked"):
                log.info("SKIP %s: Update was already clicked in an earlier run (status %s); never repeating", rec["filename"], pr.get("status"))
                results.append(pr)
                report_fn(inv, results, started)
                continue
        if policy.cancelled:
            results.append({"filename": rec["filename"], "relative_folder": rec["relative_folder"], "relative_path": rec["relative_path"], "source_bytes": rec["size_bytes"],
                            "source_article_count": rec["article_count"], "status": "NOT PROCESSED", "status_reason": "NOT PROCESSED (batch stopped: migration decision cancelled or undetermined)",
                            "update_clicked": False, "warnings": [], "errors": []})
            report_fn(inv, results, started)
            continue
        r = process_fn(rec, idx, len(inv))
        results.append(r)
        if r.get("stop_batch"):
            policy.cancelled = True
        report_fn(inv, results, started)
    return results


def main():
    global args, HEADED
    args = parse_args()
    HEADED = args.headed
    configure(args.update_date, args.source_dir)
    started = datetime.now().isoformat(timespec="seconds")
    inv = build_inventory()
    write_inventory(inv)
    log.info("inventory: %d files, %d top-level articles, %.2f MB", len(inv), sum(r["article_count"] for r in inv), sum(r["size_bytes"] for r in inv) / 1e6)
    for r in inv:
        log.info("  %s | %s | %d bytes | %d articles | cur=%s | manifest_sha_ok=%s manifest_count=%s | shared_numbers=%d | same_set_as=%s", r["relative_path"], r["root_tag"], r["size_bytes"], r["article_count"], r["currency"], r["manifest_sha256_match"], r["manifest_article_count"], r["article_numbers_shared_with_other_files"], r["same_article_set_as"])
    if args.inventory_only:
        return
    todo = sorted(inv, key=lambda r: r["size_bytes"])
    if args.only:
        todo = [r for r in todo if any(s.lower() in r["relative_path"].lower() for s in args.only)]
    global POLICY
    POLICY = pm.BatchMigrationPolicy(args.batch_id, reliable_direct=True)  # NEW policy per batch: the decision is reset
    log.info("batch %s: migration decision will be asked at most once (first migration-required file)", POLICY.batch_id)
    results = []
    try:
        with sync_playwright() as pw:
            results = run_batch(todo, inv, lambda rec, idx, total: process_file(pw, rec, idx, total), POLICY, started)
    except BatchAbort as ex:
        log.error("BATCH ABORTED: %s", ex)
    summary = write_reports(inv, results, started, datetime.now().isoformat(timespec="seconds"))
    log.info("BATCH SUMMARY %s", summary)


if __name__ == "__main__":
    main()
