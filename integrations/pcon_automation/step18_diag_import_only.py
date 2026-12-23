"""Diagnostic (import only, NO update click): why do some rows of the large Konzert overhead files not yield the expected article number?"""
import sys
src = open(r"C:\pcon_automation\step18_batch_obx.py", encoding="utf-8").read()
assert src.rstrip().endswith("main()")
src = src.rstrip()[:-len("main()")]
sys.argv = ["x", r"C:\Users\siaoca\Downloads\OBX", "11/12/2026"]
ns = {"__name__": "step18lib"}
exec(compile(src, "step18_batch_obx.py", "exec"), ns)
inv = ns["build_inventory"]()
rec = next(r for r in inv if r["filename"] == "Konzert_Storage_Overhead_No_UpDown_Lighting_GBP.obx")
data = open(rec["full_path"], "rb").read()
base64, json, re, time = ns["base64"], ns["json"], ns["re"], ns["time"]
with ns["sync_playwright"]() as pw:
    ctx = pw.chromium.launch_persistent_context(user_data_dir=str(ns["PROFILE"]), headless=True, viewport={"width": 1440, "height": 900})
    page = ctx.pages[0]
    try:
        page.goto("https://basket.pcon-solutions.com/", wait_until="domcontentloaded")
        page.wait_for_load_state("networkidle")
        page.get_by_text("New Quote", exact=True).click()
        ns["wait_stable_text"](page)
        page.wait_for_timeout(3000)
        c = page.get_by_role("button").filter(has_text=ns["MDI_CLOSE"])
        if c.count() == 1:
            c.click()
        page.wait_for_timeout(1500)
        page.locator(ns["MDI_MENU"]).click(); page.wait_for_timeout(1000)
        page.get_by_text("Import", exact=True).click(); page.wait_for_timeout(1000)
        page.get_by_text("pCon Article list (OBX)", exact=True).click()
        page.locator(".ms-Dialog").wait_for(state="visible")
        page.evaluate(ns["DROP_JS"], {"b64": base64.b64encode(data).decode(), "name": rec["filename"]})
        last, stable, t0 = "", 0, time.time()
        while time.time() < t0 + 900 and stable < 8:
            t = page.inner_text("body")
            stable = stable + 1 if (t == last and "No articles yet" not in t and not ns["dialogs"](page)) else 0
            last = t
            page.wait_for_timeout(1000)
        page.wait_for_timeout(3000)
        page.screenshot(path=r"C:\pcon_automation\step18_diag_after_import.png")
        sc = [s for s in page.evaluate(ns["SCROLLERS_JS"]) if s["pipes"] >= 3]
        gi = max(sc, key=lambda s: s["sh"])["i"]
        rows = ns["harvest"](page, gi, rec["article_count"], "DIAG")
        # raw cell texts of rows lacking an article number
        bad = [n for n in range(1, rec["article_count"] + 1) if n not in rows or not rows[n].get("article_number")]
        got = {n: rows[n]["article_number"] for n in rows}
        src_f = rec["finals"]
        mism = [(n, src_f[n - 1], got.get(n)) for n in range(1, len(src_f) + 1) if got.get(n) != src_f[n - 1]]
        out = {"rows": len(rows), "rows_without_number": bad[:30], "mismatches": mism[:30], "n_mismatch": len(mism)}
        # raw text of the first mismatching row(s): scroll to it
        loc = page.locator(f'[data-pw-scroll="{gi}"]')
        raws = []
        for n, s, g in mism[:3]:
            loc.evaluate(f"e => e.scrollTop = {max(0, (n - 3)) * 57}")
            page.wait_for_timeout(800)
            for cell in page.evaluate(ns["CELLS_JS"], gi):
                m = re.match(r"^\s*(\d+)\b", cell["text"])
                if m and int(m.group(1)) == n:
                    raws.append({"n": n, "text": cell["text"]})
        out["raw_cells"] = raws
        open(r"C:\pcon_automation\step18_diag_result.json", "w", encoding="utf-8").write(json.dumps(out, indent=2, ensure_ascii=False))
        print(json.dumps(out, ensure_ascii=False)[:3000])
    finally:
        ctx.close()
