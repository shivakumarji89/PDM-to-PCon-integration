"""Step 19: HEADED live diagnostic for Konzert_Storage_Overhead_No_UpDown_Lighting_Euro.obx.
Import -> verify 882 -> verify all selected -> Update options (date, 3 checkboxes verified twice) -> ONE Update click -> monitor.
Whenever a non-progress dialog appears (e.g. 'Article migration required') or the final status shows, it is captured and the window is LEFT OPEN
(no Yes/No, no Close, no export, no save) until C:\\pcon_automation\\live_diagnostics\\overhead_no_updown_euro\\release.flag exists.
usage: step19_live_diagnostic.py MM/DD/YYYY"""
import sys

DATE = sys.argv[1]
src = open(r"C:\pcon_automation\step18_batch_obx.py", encoding="utf-8").read().rstrip()
assert src.endswith("main()")
sys.argv = ["x", r"C:\Users\siaoca\Downloads\OBX", DATE]
ns = {"__name__": "step18lib"}
exec(compile(src[:-len("main()")], "step18_batch_obx.py", "exec"), ns)
Path, json, re, time, base64, hashlib, logging = ns["Path"], ns["json"], ns["re"], ns["time"], ns["base64"], ns["hashlib"], ns["logging"]
datetime, Counter = ns["datetime"], ns["Counter"]
dialogs, harvest, wait_stable_text, png_pixels = ns["dialogs"], ns["harvest"], ns["wait_stable_text"], ns["png_pixels"]
DIR = Path(r"C:\pcon_automation\live_diagnostics\overhead_no_updown_euro")
DIR.mkdir(parents=True, exist_ok=True)
FLAG = DIR / "release.flag"
if FLAG.exists():
    FLAG.unlink()
log = ns["log"]
fh = logging.FileHandler(DIR / "diagnostic.log", encoding="utf-8")
fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(fh)
MDI_CLOSE, MDI_MENU, MONTHS = ns["MDI_CLOSE"], ns["MDI_MENU"], ns["MONTHS"]

inv = ns["build_inventory"]()
rec = next(r for r in inv if r["filename"] == "Konzert_Storage_Overhead_No_UpDown_Lighting_Euro.obx")
manifest = json.loads(ns["MANIFEST"].read_text(encoding="utf-8"))
mentry = next(f for f in manifest["files"] if f["filename"] == rec["filename"])
assert mentry["full_path"] == rec["full_path"], "manifest path differs from discovered path"
data = Path(mentry["full_path"]).read_bytes()
assert hashlib.sha256(data).hexdigest() == mentry["sha256"], "source hash differs from manifest"
expected, src_f = rec["article_count"], rec["finals"]
report = {"started": datetime.now().isoformat(timespec="seconds"), "file": mentry["full_path"], "expected_articles": expected, "headless": False, "update_date": DATE, "update_clicked": False}
counter = [0]


def save_report():
    (DIR / "diagnostic_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


with ns["sync_playwright"]() as pw:
    ctx = pw.chromium.launch_persistent_context(user_data_dir=str(ns["PROFILE"]), headless=False, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()

    def shot(name):
        counter[0] += 1
        p = DIR / f"{counter[0]:02d}_{name}.png"
        page.screenshot(path=str(p))
        log.info("screenshot %s", p.name)

    def hold(stage, msg):
        """Leave the live window exactly as it is; wait for release.flag (max 8 h)."""
        report["stage_reached"], report["hold_reason"] = stage, msg
        report["held_at"] = datetime.now().isoformat(timespec="seconds")
        save_report()
        log.warning("HOLD at stage '%s': %s -- window left open, waiting for %s", stage, msg, FLAG)
        end = time.time() + 8 * 3600
        while time.time() < end and not FLAG.exists():
            page.wait_for_timeout(5000)
        log.info("release.flag found or timeout; ending script (browser will close now)")
        ctx.close()
        sys.exit(0)

    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_load_state("networkidle", timeout=30000)
        if "login" in page.url.lower():
            hold("authentication", "not authenticated")
        if "New Quote" not in page.inner_text("body") or dialogs(page):
            hold("start", f"unexpected start state: {dialogs(page)}")
        page.get_by_text("New Quote", exact=True).click()
        wait_stable_text(page)
        page.wait_for_timeout(3000)
        c = page.get_by_role("button").filter(has_text=MDI_CLOSE)
        if c.count() > 1:
            hold("new_quote", f"close button count {c.count()}")
        if c.count() == 1:
            c.click()
        page.wait_for_timeout(1500)
        shot("new_quote")

        # ---- import
        report["stage"] = "import"
        page.locator(MDI_MENU).click(); page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click(); page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        page.locator(".ms-Dialog").wait_for(state="visible", timeout=15000)
        t0 = time.time()
        res = page.evaluate(ns["DROP_JS"], {"b64": base64.b64encode(data).decode(), "name": rec["filename"]})
        log.info("drop: %s", res)
        last, stable = "", 0
        while time.time() < t0 + 1800 and stable < 8:
            t = page.inner_text("body")
            stable = stable + 1 if (t == last and "No articles yet" not in t and not dialogs(page)) else 0
            last = t
            page.wait_for_timeout(1000)
        if stable < 8:
            shot("import_not_settled")
            hold("import", "import did not settle")
        page.wait_for_timeout(3000)
        report["import_seconds"] = round(time.time() - t0, 1)
        shot("after_import")

        # ---- verify rows
        report["stage"] = "verify_rows"
        sc = [s for s in page.evaluate(ns["SCROLLERS_JS"]) if s["pipes"] >= 3]
        gi = max(sc, key=lambda s: s["sh"])["i"]
        rows = harvest(page, gi, expected, "IMPORTED")
        got = [rows.get(n, {}).get("article_number") for n in range(1, expected + 1)]
        report["rows_rendered"] = len(rows)
        report["rows_without_article_number"] = [n for n in range(1, expected + 1) if not got[n - 1]]
        report["article_numbers_match_in_order"] = got == src_f
        report["selected_count"] = sum(1 for n in range(1, expected + 1) if rows.get(n, {}).get("selected_item"))
        report["missing_numbers"] = sorted((Counter(src_f) - Counter(x for x in got if x)).elements())[:30]
        report["unexpected_numbers"] = sorted((Counter(x for x in got if x) - Counter(src_f)).elements())[:30]
        log.info("rows=%d order_match=%s selected=%d missing=%d unexpected=%d", len(rows), report["article_numbers_match_in_order"], report["selected_count"], len(report["missing_numbers"]), len(report["unexpected_numbers"]))
        save_report()
        if len(rows) != expected or not report["article_numbers_match_in_order"]:
            hold("verify_rows", "imported rows do not match the source; Update NOT clicked")
        if report["selected_count"] != expected:
            hold("verify_selection", f"selected {report['selected_count']} != {expected}; Update NOT clicked")

        # ---- options
        report["stage"] = "update_options"
        dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
        if dots.count() != 1:
            hold("update_options", "three-dot button not unique")
        dots.click(); page.wait_for_timeout(1500)
        upd = page.get_by_role("menuitem", name="Update articles")
        if upd.count() != 1 or not upd.is_enabled():
            hold("update_options", f"Update articles not unique/enabled: {upd.count()}")
        upd.click(); page.wait_for_timeout(2000)
        dlg_all = page.locator(".ms-Dialog").filter(has_text="Price date for article update")
        if dlg_all.count() != 1:
            shot("options_missing")
            hold("update_options", f"options dialog not found: {dialogs(page)}")
        dlg = dlg_all.first
        date_radio = dlg.get_by_role("radio", name="Date", exact=True)
        if not date_radio.is_checked():
            date_radio.check()
        date_re = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
        dfield = dlg.get_by_text(date_re)
        if dfield.count() != 1:
            hold("update_options", f"date field not unique: {dfield.count()}")
        mm, dd, yy = DATE.split("/")
        dfield.click(); page.wait_for_timeout(1500)
        day_re = re.compile(rf"(^|\D){int(dd)}\D.*{MONTHS[int(mm) - 1]}.*{yy}|{MONTHS[int(mm) - 1]}.*\D{int(dd)}\D.*{yy}")
        days = page.locator("[aria-label]").filter(has_text=re.compile(rf"^{int(dd)}$"))
        cands = [d for d in days.all() if day_re.search(d.get_attribute("aria-label") or "")]
        if len(cands) != 1:
            shot("calendar_problem")
            hold("update_options", f"calendar day not unique: {len(cands)}")
        cands[0].focus(); page.keyboard.press("Enter"); page.wait_for_timeout(2000)
        labels = ("Update quote default price date", "Reset quote tax rates", "Reset quote exchange rates")

        def verify():
            dom = dlg.locator("input[type=checkbox]").evaluate_all("els => els.map(e => ({checked: e.checked, label: ((e.closest('.ms-Checkbox') || e.parentElement).innerText || '').trim().split('\\n').pop().trim()}))")
            boxes = dlg.locator(".ms-Checkbox-checkbox")
            vis = []
            if boxes.count() == 3:
                for i in range(3):
                    bb = boxes.nth(i).bounding_box()
                    w, h, bpp, pr = png_pixels(page.screenshot(clip={"x": bb["x"], "y": bb["y"], "width": bb["width"], "height": bb["height"]}))
                    inner = [sum(rw[x * bpp:x * bpp + 3]) / 3 for rw in pr[4:h - 4] for x in range(4, w - 4)]
                    vis.append(round(min(inner), 1) if inner else None)
            out = {"dom": dom, "visual_min_inner_brightness": vis, "date_text": dlg.get_by_text(date_re).first.inner_text().strip() if dlg.get_by_text(date_re).count() == 1 else None, "date_radio_checked": date_radio.is_checked()}
            ok = (len(dom) == 3 and [d["label"] for d in dom] == list(labels) and all(d["checked"] is False for d in dom) and len(vis) == 3
                  and all(v is not None and v >= 230 for v in vis) and out["date_text"] == DATE and out["date_radio_checked"])
            return ok, out
        ok1, v1 = verify(); shot("options_verified")
        ok2, v2 = verify(); shot("options_dialog_complete_pre_click")
        report["options_verification"], report["options_verification_pre_click"] = v1, v2
        log.info("options verify: %s %s", ok1, v1)
        save_report()
        if not (ok1 and ok2):
            hold("update_options", f"options verification failed; Update NOT clicked: {v2}")
        btn = dlg.get_by_role("button", name="Update", exact=True)
        if btn.count() != 1 or not btn.is_enabled():
            hold("update_options", "Update button not unique/enabled")

        # ---- the ONE click
        report["stage"] = "update_running"
        report["update_clicked"], report["update_clicked_at"] = True, datetime.now().isoformat(timespec="seconds")
        save_report()
        t1 = time.time()
        btn.click()
        log.info("CLICKED Update once at %s", report["update_clicked_at"])

        stages, prev, last_log, last_sig, last_change = {}, None, 0.0, None, time.time()
        while True:
            infos = []
            for x in dialogs(page):
                t = x[1]
                kind = "options" if "Price date for article update" in t else "progress1" if t.startswith("Updating articles") else "progress2" if t.startswith("Generating update report") else "other"
                infos.append((kind, t))
            sig = tuple(t for _k, t in infos)
            if sig != last_sig:
                last_sig, last_change = sig, time.time()
            for k, t in infos:
                if k in ("progress1", "progress2"):
                    name = "Updating articles" if k == "progress1" else "Generating update report"
                    m = re.search(r"(\d+)\s*(?:/|of)\s*(\d+)", t)
                    st = stages.setdefault(name, {"first_seen_s": round(time.time() - t1, 1)})
                    st["last_seen_s"] = round(time.time() - t1, 1)
                    if m:
                        st["last_count"], st["total"] = int(m.group(1)), int(m.group(2))
            if time.time() - last_log > 15:
                last_log = time.time()
                log.info("+%.0fs %s", time.time() - t1, [(k, t.replace("\n", " ")[:90]) for k, t in infos])
            cand = None
            for k, t in infos:
                if k == "other":
                    btns = page.locator(".ms-Dialog button:visible")
                    names = []
                    for b in btns.all():
                        names.append({"text": b.inner_text().strip(), "aria_label": b.get_attribute("aria-label"), "class_default": "ms-Button--default" in (b.get_attribute("class") or ""), "primary": "ms-Button--primary" in (b.get_attribute("class") or ""), "disabled": b.is_disabled()})
                    if any(n["text"] and ord(n["text"][0]) < 0xE000 for n in names):
                        cand = (t, names)
                        break
            if cand and cand[0] == prev:
                text, names = cand
                report["stages_seen_before_dialog"] = stages
                report["seconds_after_click"] = round(time.time() - t1, 1)
                report["dialog_text"], report["dialog_buttons"] = text, names
                (DIR / "dialog_text.txt").write_text(text, encoding="utf-8")
                shot("dialog_on_screen")
                kind = "final_update_status" if text.startswith("Update status") else "migration_required" if text.startswith("Article migration required") else "other_dialog"
                report["dialog_kind"] = kind
                log.warning("DIALOG (%s): %r buttons=%s", kind, text, names)
                hold({"migration_required": "Article migration required dialog displayed", "final_update_status": "final Update status displayed"}.get(kind, "unrecognised dialog displayed"), f"{kind}: {text[:300]!r}")
            prev = cand[0] if cand else None
            if time.time() - last_change > 1800:
                shot("stalled")
                report["stages_seen"] = stages
                hold("update_running", "no visible change for 30 minutes (result uncertain)")
            page.wait_for_timeout(1000)
    except SystemExit:
        raise
    except Exception as ex:  # noqa: BLE001
        import traceback
        log.error("unexpected error: %s", traceback.format_exc()[-1500:])
        try:
            shot("error_state")
        except Exception:  # noqa: BLE001
            pass
        hold("error", f"{type(ex).__name__}: {ex}"[:300])
