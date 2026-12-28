"""Step 23 tests. NO pCon, NO real update. Mock pages imitate the pCon dialogs; the code under test is step23_batch_obx.process_after_update / compute_status /
run_batch / write_reports and pcon_migration (BatchMigrationPolicy, monitor_update). Popup decisions are injected with the popup's mock-only --self-test-click.
usage: python step23_mock_validation.py [--only NAME ...]"""
import argparse
import csv
import json
import logging
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, r"C:\pcon_automation")
from playwright.sync_api import sync_playwright  # noqa: E402

import pcon_migration as pm  # noqa: E402
import step23_batch_obx as s23  # noqa: E402

BASE = Path(r"C:\pcon_automation\live_diagnostics\step23_tests")
BASE.mkdir(parents=True, exist_ok=True)
logging.getLogger().handlers = [h for h in logging.getLogger().handlers if not isinstance(h, logging.FileHandler) or "step23_tests" in str(getattr(h, "baseFilename", ""))]
fh = logging.FileHandler(BASE / "step23_tests.log", encoding="utf-8")
fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.getLogger().addHandler(fh)
log = logging.getLogger("step23_tests")
ap = argparse.ArgumentParser()
ap.add_argument("--only", nargs="*")
args = ap.parse_args()

EXPECTED = 882
s23.configure("11/12/2026", r"C:\Users\siaoca\Downloads\OBX")
TMP = Path(tempfile.mkdtemp(prefix="s23_runs_"))
s23.RUNS = TMP / "runs"  # empty: the 'already clicked, skip' guard must not see real results
s23.RUNS.mkdir()

MOCK = r"""<!doctype html><meta charset=utf-8><title>MOCK pCon (simulation)</title>
<style>body{font-family:Segoe UI,sans-serif;background:#eee}.ms-Dialog{position:fixed;left:30%;top:20%;width:40%;background:#fff;border:1px solid #999;padding:20px}
.ms-Button{padding:6px 14px;margin:6px;border:1px solid #888;background:#f4f4f4}.ms-Button--primary{background:#0f6cbd;color:#fff}.ms-Dialog-button--close{float:right}#banner{background:#fde68a;padding:8px;font-weight:bold}</style>
<div id=banner>SIMULATION - local mock of pCon.basket CE dialogs</div><div id=host></div><button id=startUpdate onclick="startUpdate()">Mock: click Update</button>
<script>
const G='\u{F0156}'; window.__log=[];
function show(title, body, buttons, icon, noX){
  const d=document.createElement('div'); d.className='ms-Dialog'; d.setAttribute('role','dialog');
  let h='<div>'+title+'</div>'+(noX?'':'<button class="ms-Button ms-Button--icon ms-Dialog-button ms-Dialog-button--close" aria-label="Close">'+G+'</button>');
  if(icon) h+='<div>'+icon+'</div>';
  h+=body.split('\n').map(l=>'<div>'+(l||'&nbsp;')+'</div>').join(''); d.innerHTML=h;
  (buttons||[]).forEach(b=>{const e=document.createElement('button'); e.className='ms-Button '+(b.cls||'ms-Button--default'); e.textContent=b.t; if(b.k) e.setAttribute('data-mig',b.k); e.onclick=b.fn; d.appendChild(e);});
  document.getElementById('host').innerHTML=''; document.getElementById('host').appendChild(d);
}
function hide(){document.getElementById('host').innerHTML='';}
function spinner(){show('Update articles','',[],null,true);}
function progress(total,label,next){ let i=0; const t=setInterval(()=>{ i+=Math.ceil(total/6); if(i>=total)i=total; show(label,i+' of '+total,[{t:'Abort'}],null,true); if(i>=total){clearInterval(t); setTimeout(next,500);} },300); }
function finalStatus(upd,extra){ show('Update status','Articles updated: '+upd+(extra?'\n\n'+extra:''),[{t:'Close',fn:hide}],'\u{F05E1}'); }
const MSG='One or more articles require migration to match the current product data. During migration, an attempt is made to map the stored article variant as exactly as possible to the current product data. However, deviations in the configuration may still occur.\n\nDo you want to migrate the articles now?';
function yesFlow(){ window.__log.push('MOCK received YES click'); progress(882,'Updating articles',()=>progress(882,'Generating update report',()=>finalStatus(882,'(simulated) 168 articles migrated.'))); }
function noFlow(){ window.__log.push('MOCK received NO click'); spinner(); setTimeout(()=>finalStatus(714,'(simulated) 168 articles require migration and were not updated.'),1000); }
function migDialog(yes,no){ show('Article migration required',MSG,[{t:'Yes',cls:'ms-Button--primary',k:'yes',fn:yes},{t:'No',k:'no',fn:no}],'\u{F04E6}'); }
function startUpdate(){
  const sc=new URLSearchParams(location.search).get('scenario'); spinner();
  setTimeout(()=>{
    if(sc==='none'){ progress(882,'Updating articles',()=>finalStatus(882)); return; }
    if(sc==='autosave'){ show('Auto Save','Do you want to save the current changes now?',[{t:'Yes',cls:'ms-Button--primary',fn:()=>window.__log.push('MOCK received AUTOSAVE YES click')},{t:'No',fn:()=>window.__log.push('MOCK received AUTOSAVE NO click')}]); return; }
    if(sc==='odd_buttons'){ show('Article migration required',MSG.split('\n\n')[0],[{t:'OK',fn:()=>window.__log.push('MOCK received OK click')}],'\u{F04E6}'); return; }
    if(sc==='second_migration'){ migDialog(()=>{window.__log.push('MOCK received YES click'); spinner(); setTimeout(()=>migDialog(()=>window.__log.push('MOCK received SECOND YES click'),()=>window.__log.push('MOCK received SECOND NO click')),1200);}, noFlow); return; }
    migDialog(yesFlow,noFlow);
    if(sc==='direct_yes') setTimeout(()=>document.querySelector('[data-mig=yes]').click(),4000);
    if(sc==='direct_no') setTimeout(()=>document.querySelector('[data-mig=no]').click(),4000);
    if(sc==='direct_vanish') setTimeout(()=>{window.__log.push('MOCK: dialog vanished without any click'); spinner(); setTimeout(()=>finalStatus(714,'(simulated) 168 articles require migration and were not updated.'),1000);},4000);
  },1200);
}
</script>"""


class StubRun:
    def __init__(self, d, page):
        self.dir, self.page, self.n = d, page, 0

    def shot(self, name):
        self.n += 1
        try:
            self.page.screenshot(path=str(self.dir / f"{self.n:02d}_{name}.png"))
        except Exception:  # noqa: BLE001
            pass


def fake_process(browser, scen_by_file, inject_by_file, outdir):
    def process(rec, idx, total):
        name = rec["filename"]
        d = outdir / f"{idx:02d}_{name}"
        d.mkdir(parents=True, exist_ok=True)
        r = {"filename": name, "relative_folder": rec["relative_folder"], "relative_path": rec["relative_path"], "source_bytes": rec["size_bytes"], "source_article_count": EXPECTED,
             "update_date": "11/12/2026", "update_clicked": False, "status": "NOT VERIFIED", "warnings": [], "errors": [], "SIMULATED": True,
             "imported_rows": EXPECTED, "article_numbers_match_in_order": True, "selected_count": EXPECTED, "checkboxes_verified_unchecked": True}
        page = browser.new_page(viewport={"width": 1000, "height": 640})
        page.set_content(MOCK.replace("location.search", f"'?scenario={scen_by_file[name]}'"))
        page.wait_for_timeout(300)
        run = StubRun(d, page)
        r["update_clicked"], r["update_clicked_at"] = True, datetime.now().isoformat(timespec="seconds")
        page.locator("#startUpdate").click()  # stands in for the single real Update click
        try:
            s23.process_after_update(page, run, r, s23.POLICY, name, self_test=inject_by_file.get(name))
            upd = r["articles_updated_reported"]  # synthetic export consistent with what the mock reported
            r.update(export_succeeded=True, exported_article_count=EXPECTED, export_verification={
                "valid_xml": True, "non_empty": True, "export_article_count": EXPECTED, "article_numbers_match_in_order": True,
                "field_differences_count_of_articles": {"short_description": 0, "long_description": 0, "manufacturer_id": 0, "series_id": 0},
                "articles_with_price_date_equal_update_date": upd})
        except s23.FileStop as ex:
            r["errors"].append(str(ex))
        try:
            r["mock_received"] = page.evaluate("() => window.__log")
        except Exception:  # noqa: BLE001
            r["mock_received"] = None
        page.close()
        r["session_closed_without_saving"] = True
        s23.compute_status(r, EXPECTED)
        r["popup_ui_file"] = (d / "migration_popup_ui.json").exists()
        (d / "result.json").write_text(json.dumps(r, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        log.info("  %s -> %s | %s", name, r["status"], r["status_reason"][:140])
        return r
    return process


def run_batch(pw, name, files, inject_first, extra_inject=None, batch_id=None):
    """files: [(filename, scenario)]. inject_first: decision injected into the (single) popup of this batch."""
    inv = [{"relative_path": f"sub\\{fn}", "relative_folder": "sub", "filename": fn, "article_count": EXPECTED, "size_bytes": 1000 + i, "finals": []} for i, (fn, _s) in enumerate(files)]
    s23.POLICY = pm.BatchMigrationPolicy(batch_id or name, reliable_direct=True)
    s23.REPORT_DIR = BASE / name
    s23.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    browser = pw.chromium.launch(headless=False)  # separate, non-persistent: pCon profile untouched
    try:
        inj = {fn: inject_first for fn, _s in files}
        inj.update(extra_inject or {})
        proc = fake_process(browser, {fn: s for fn, s in files}, inj, BASE / name)
        results = s23.run_batch(inv, inv, proc, s23.POLICY, datetime.now().isoformat(timespec="seconds"))
    finally:
        browser.close()
    summary = s23.write_reports(inv, results, "test", "test")
    return {"name": name, "policy": s23.POLICY.snapshot(), "results": results, "summary": summary, "report_json": str(s23.REPORT_DIR / "step23_batch_report.json")}


def clicks(r, key=None):
    m = [x for x in (r.get("mock_received") or []) if x.startswith("MOCK received") and x.endswith("click")]
    return m if key is None else [x for x in m if x == f"MOCK received {key} click"]


MIXED = [("F1_none.obx", "none"), ("F2_mig.obx", "migration"), ("F3_mig.obx", "migration"), ("F4_none.obx", "none"), ("F5_mig.obx", "migration")]
TESTS = {}


def test(fn):
    TESTS[fn.__name__] = fn
    return fn


@test
def one_popup_and_yes_across_batch(pw):
    b = run_batch(pw, "yes_across_batch", MIXED, "yes")
    R, p = {x["filename"]: x for x in b["results"]}, b["policy"]
    mig = [R[f] for f in ("F2_mig.obx", "F3_mig.obx", "F5_mig.obx")]
    c = {
        "exactly_one_popup_for_the_batch": p["popups_shown"] == 1 and [x["filename"] for x in b["results"] if x["popup_ui_file"]] == ["F2_mig.obx"],
        "decision_yes_stored_once": p["decision"] == "yes" and p["decided_on_file"] == "F2_mig.obx",
        "first_file_source_is_user_popup": R["F2_mig.obx"]["migration"]["decision_source"].startswith("user popup"),
        "later_files_auto_applied_no_popup": all(x["migration"]["decision_source"].startswith("global batch policy") and x["migration"]["popup_shown_for_this_file"] is False for x in (R["F3_mig.obx"], R["F5_mig.obx"])),
        "each_migration_dialog_clicked_independently_once": all(len(clicks(x)) == 1 and len(clicks(x, "YES")) == 1 for x in mig),
        "yes_files_PASS_with_deviation_flag": all(x["status"] == "PASS" and x["migration"]["configuration_deviations_possible"] is True and x["migration"]["migration_authorized"] is True for x in mig),
        "files_without_migration_normal": all(R[f]["status"] == "PASS" and R[f]["migration"]["dialog_seen"] is False and not clicks(R[f]) and not R[f]["popup_ui_file"] for f in ("F1_none.obx", "F4_none.obx")),
        "final_popups_captured_and_closed": all(x["popup_captured"] and x["popup_closed"] is True for x in b["results"]),
        "batch_fully_successful": json.load(open(b["report_json"], encoding="utf-8"))["batch_fully_successful"] is True,
    }
    return b, c


@test
def no_across_batch_partial_status_and_counts(pw):
    b = run_batch(pw, "no_across_batch", MIXED, "no")
    R, p = {x["filename"]: x for x in b["results"]}, b["policy"]
    mig = [R[f] for f in ("F2_mig.obx", "F3_mig.obx", "F5_mig.obx")]
    rep = json.load(open(b["report_json"], encoding="utf-8"))
    c = {
        "exactly_one_popup_for_the_batch": p["popups_shown"] == 1,
        "decision_no_stored": p["decision"] == "no",
        "each_migration_dialog_clicked_independently_once_with_NO": all(len(clicks(x)) == 1 and len(clicks(x, "NO")) == 1 and not clicks(x, "YES") for x in mig),
        "later_files_no_popup": all(x["migration"]["popup_shown_for_this_file"] is False for x in (R["F3_mig.obx"], R["F5_mig.obx"])),
        "migration_files_are_PARTIAL_never_PASS": all(x["status"] == "PARTIAL" for x in mig),
        "partial_counts_accurate": all(x["articles_updated_reported"] == 714 and x["articles_requiring_migration"] == 168 and x["partial"] == {"articles_updated": 714, "articles_in_file": 882, "articles_not_updated": 168, "articles_requiring_migration": 168, "migration_decision": "no"} for x in mig),
        "no_deviation_flag_for_no": all(x["migration"]["configuration_deviations_possible"] is False and x["migration"]["migration_authorized"] is False for x in mig),
        "files_without_migration_still_PASS": all(R[f]["status"] == "PASS" for f in ("F1_none.obx", "F4_none.obx")),
        "batch_not_reported_as_full_success": rep["batch_fully_successful"] is False and rep["batch_proof_successful"] is False,
        "summary_counts": rep["summary"]["files_partial"] == 3 and rep["summary"]["files_passed"] == 2 and rep["summary"]["total_articles_not_updated_in_partial_files"] == 504 and rep["summary"]["total_articles_requiring_migration_reported"] == 504,
    }
    return b, c


@test
def direct_pcon_decision_no_detected(pw):
    b = run_batch(pw, "direct_no", [("D1_direct_no.obx", "direct_no"), ("D2_mig.obx", "migration"), ("D3_none.obx", "none")], None)
    R, p = {x["filename"]: x for x in b["results"]}, b["policy"]
    d1, d2 = R["D1_direct_no.obx"], R["D2_mig.obx"]
    c = {
        "script_clicked_nothing_on_first_file": d1["migration"]["clicked_by_script"] is None and d1["migration"]["answered_directly_in_pcon"] is True and len(clicks(d1)) == 1,  # the single click came from the (mock) user
        "actual_choice_detected_no": d1["migration"]["decision"] == "no" and "click detected" in d1["migration"]["decision_source"],
        "stored_as_batch_decision": p["decision"] == "no" and p["decided_on_file"] == "D1_direct_no.obx",
        "no_second_popup": p["popups_shown"] == 1 and not d2["popup_ui_file"] and d2["migration"]["popup_shown_for_this_file"] is False,
        "next_file_auto_NO": len(clicks(d2, "NO")) == 1 and d2["migration"]["decision_source"].startswith("global batch policy"),
        "both_PARTIAL_with_counts": d1["status"] == d2["status"] == "PARTIAL" and d1["articles_updated_reported"] == d2["articles_updated_reported"] == 714,
        "file_without_migration_continues": R["D3_none.obx"]["status"] == "PASS",
    }
    return b, c


@test
def direct_pcon_decision_yes_detected(pw):
    b = run_batch(pw, "direct_yes", [("D1_direct_yes.obx", "direct_yes"), ("D2_mig.obx", "migration")], None)
    R, p = {x["filename"]: x for x in b["results"]}, b["policy"]
    d1, d2 = R["D1_direct_yes.obx"], R["D2_mig.obx"]
    c = {
        "actual_choice_detected_yes": d1["migration"]["decision"] == "yes" and d1["migration"]["answered_directly_in_pcon"] is True and d1["migration"]["clicked_by_script"] is None,
        "stored_and_no_second_popup": p["decision"] == "yes" and p["popups_shown"] == 1 and not d2["popup_ui_file"],
        "next_file_auto_YES_once": len(clicks(d2, "YES")) == 1 and len(clicks(d2)) == 1,
        "both_PASS_with_deviation_flag": d1["status"] == d2["status"] == "PASS" and d2["migration"]["configuration_deviations_possible"] is True,
    }
    return b, c


@test
def direct_pcon_decision_undetermined_stops_batch(pw):
    b = run_batch(pw, "direct_undetermined", [("U1_vanish.obx", "direct_vanish"), ("U2_mig.obx", "migration"), ("U3_none.obx", "none")], None)
    R = {x["filename"]: x for x in b["results"]}
    u1 = R["U1_vanish.obx"]
    c = {
        "undetermined_detected": u1["update_monitor_status"] == "stopped_undetermined" and u1["migration"]["decision"] is None,
        "file_NOT_VERIFIED": u1["status"] == "NOT VERIFIED",
        "script_clicked_nothing": not clicks(u1),
        "batch_stopped_safely": b["policy"]["cancelled"] is True and b["policy"]["decision"] is None and R["U2_mig.obx"]["status"] == R["U3_none.obx"]["status"] == "NOT PROCESSED",
        "no_decision_invented": b["policy"]["applications"] == [],
    }
    return b, c


@test
def cancellation_stops_batch_without_clicking(pw):
    b = run_batch(pw, "cancel", [("C1_none.obx", "none"), ("C2_mig.obx", "migration"), ("C3_mig.obx", "migration"), ("C4_none.obx", "none")], "close")
    R = {x["filename"]: x for x in b["results"]}
    c = {
        "file_before_cancel_unaffected": R["C1_none.obx"]["status"] == "PASS",
        "cancel_recorded": R["C2_mig.obx"]["update_monitor_status"] == "stopped_cancelled" and R["C2_mig.obx"]["status"] == "NOT VERIFIED",
        "no_yes_no_clicked": not clicks(R["C2_mig.obx"]),
        "remaining_not_processed": R["C3_mig.obx"]["status"] == R["C4_none.obx"]["status"] == "NOT PROCESSED",
        "no_decision_stored": b["policy"]["decision"] is None and b["policy"]["cancelled"] is True and b["policy"]["popups_shown"] == 1,
    }
    return b, c


@test
def files_without_migration(pw):
    b = run_batch(pw, "no_migration_files", [("N1.obx", "none"), ("N2.obx", "none"), ("N3.obx", "none")], "yes")
    c = {
        "no_popup_no_decision": b["policy"]["popups_shown"] == 0 and b["policy"]["decision"] is None and not any(x["popup_ui_file"] for x in b["results"]),
        "all_PASS": all(x["status"] == "PASS" and x["articles_updated_reported"] == EXPECTED for x in b["results"]),
    }
    return b, c


@test
def new_batch_resets_decision(pw):
    b1 = run_batch(pw, "reset_batch_1", [("A1.obx", "migration"), ("A2.obx", "migration")], "yes", batch_id="reset_batch_1")
    b2 = run_batch(pw, "reset_batch_2", [("B1.obx", "migration"), ("B2.obx", "migration")], "no", batch_id="reset_batch_2")
    r1, r2 = b1["results"], b2["results"]
    c = {
        "batch1_yes_one_popup": b1["policy"]["decision"] == "yes" and b1["policy"]["popups_shown"] == 1 and all(len(clicks(x, "YES")) == 1 for x in r1),
        "batch2_started_without_inherited_decision": r2[0]["migration"]["decision_source"].startswith("user popup") and r2[0]["migration"]["batch_decision_at_this_time"] == "no" and b2["policy"]["batch_id"] != b1["policy"]["batch_id"],
        "batch2_asked_again_once": b2["policy"]["popups_shown"] == 1 and r2[0]["popup_ui_file"] and not r2[1]["popup_ui_file"],
        "batch2_uses_own_decision_NO": all(len(clicks(x, "NO")) == 1 and not clicks(x, "YES") for x in r2) and all(x["status"] == "PARTIAL" for x in r2),
    }
    return {"name": "new_batch_resets_decision", "policy": [b1["policy"], b2["policy"]], "results": r1 + r2, "summary": [b1["summary"], b2["summary"]]}, c


@test
def unexpected_migration_dialogs(pw):
    b = run_batch(pw, "unexpected", [("X1_second_migration.obx", "second_migration"), ("X2_odd_buttons.obx", "odd_buttons"), ("X3_autosave.obx", "autosave"), ("X4_none.obx", "none")], "yes")
    R = {x["filename"]: x for x in b["results"]}
    x1, x2, x3, x4 = (R[k] for k in ("X1_second_migration.obx", "X2_odd_buttons.obx", "X3_autosave.obx", "X4_none.obx"))
    c = {
        "second_migration_dialog_not_auto_answered": x1["update_monitor_status"] == "unexpected_second_migration_dialog" and len(clicks(x1, "YES")) == 1 and not clicks(x1, "SECOND YES") and not clicks(x1, "SECOND NO"),
        "second_migration_file_NOT_VERIFIED": x1["status"] == "NOT VERIFIED",
        "odd_layout_dialog_left_untouched": x2["update_monitor_status"] == "unexpected_migration_dialog_layout" and not clicks(x2) and x2["status"] == "NOT VERIFIED",
        "autosave_dialog_left_untouched_never_saved": x3["update_monitor_status"] == "unrecognised_dialog" and not clicks(x3) and x3["status"] == "NOT VERIFIED",
        "batch_continues_after_unexpected_dialogs": x4["status"] == "PASS" and b["policy"]["cancelled"] is False,
        "no_extra_popup": b["policy"]["popups_shown"] == 1,
    }
    return b, c


@test
def compute_status_rules(pw):
    def mk(**kw):
        r = {"imported_rows": 882, "article_numbers_match_in_order": True, "selected_count": 882, "checkboxes_verified_unchecked": True, "update_clicked": True, "update_clicked_at": "x",
             "popup_captured": True, "popup_closed": True, "export_succeeded": True, "articles_updated_reported": 882, "session_closed_without_saving": True, "warnings": [], "errors": [],
             "migration": {"decision": None}, "export_verification": {"valid_xml": True, "non_empty": True, "export_article_count": 882, "article_numbers_match_in_order": True,
             "field_differences_count_of_articles": {"short_description": 0, "long_description": 0, "manufacturer_id": 0, "series_id": 0}, "articles_with_price_date_equal_update_date": 882}}
        for k, v in kw.items():
            if k == "ev":
                r["export_verification"].update(v)
            else:
                r[k] = v
        return r
    out = {}
    out["full"] = s23.compute_status(r := mk(), 882)
    out["yes_full"] = s23.compute_status(mk(migration={"decision": "yes"}), 882)
    out["partial_no"] = s23.compute_status(r2 := mk(articles_updated_reported=714, articles_requiring_migration=168, migration={"decision": "no"}, ev={"articles_with_price_date_equal_update_date": 714}), 882)
    out["partial_but_dates_inconsistent"] = s23.compute_status(mk(articles_updated_reported=714, migration={"decision": "no"}), 882)  # export says 882 dated although only 714 updated
    out["no_popup"] = s23.compute_status(mk(popup_captured=False, popup_closed=None, articles_updated_reported=None), 882)
    out["export_count_wrong"] = s23.compute_status(mk(ev={"export_article_count": 880}), 882)
    out["not_all_selected"] = s23.compute_status(mk(selected_count=800), 882)
    out["updated_zero_partial"] = s23.compute_status(mk(articles_updated_reported=0, ev={"articles_with_price_date_equal_update_date": 0}), 882)
    c = {"full_PASS": out["full"] == "PASS", "yes_full_PASS": out["yes_full"] == "PASS", "partial_is_PARTIAL": out["partial_no"] == "PARTIAL" and r2["partial"]["articles_not_updated"] == 168,
         "partial_with_inconsistent_export_is_FAIL": out["partial_but_dates_inconsistent"] == "FAIL", "no_popup_NOT_VERIFIED": out["no_popup"] == "NOT VERIFIED",
         "export_mismatch_FAIL": out["export_count_wrong"] == "FAIL", "selection_mismatch_FAIL": out["not_all_selected"] == "FAIL", "zero_updated_is_PARTIAL_not_PASS": out["updated_zero_partial"] == "PARTIAL",
         "partial_reason_has_counts": "714 of 882" in r2["status_reason"] and "168" in r2["status_reason"]}
    return {"name": "compute_status_rules", "results": out, "policy": None, "summary": None}, c


def main():
    out = {"SIMULATED": True, "note": "mock pages only; no pCon update, no Update click", "tests": []}
    with sync_playwright() as pw:
        for name, fn in TESTS.items():
            if args.only and name not in args.only:
                continue
            log.info("=== TEST %s ===", name)
            b, checks = fn(pw)
            st = "PASS" if all(checks.values()) else "FAIL"
            out["tests"].append({"test": name, "status": st, "checks": checks, "failed_checks": [k for k, v in checks.items() if not v], "detail": b})
            log.info("TEST %s: %s %s", name, st, [k for k, v in checks.items() if not v] or "")
    out["all_passed"] = all(t["status"] == "PASS" for t in out["tests"])
    (BASE / "step23_test_report.json").write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    with open(BASE / "step23_test_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["test", "SIMULATED", "status", "checks_passed", "checks_total", "failed_checks"])
        for t in out["tests"]:
            w.writerow([t["test"], True, t["status"], sum(t["checks"].values()), len(t["checks"]), ",".join(t["failed_checks"])])
    log.info("ALL PASSED: %s", out["all_passed"])
    print("ALL PASSED:", out["all_passed"])


main()
