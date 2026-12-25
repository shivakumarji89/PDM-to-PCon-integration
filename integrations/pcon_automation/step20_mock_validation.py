"""Step 20: test the user-controlled migration interaction WITHOUT repeating any pCon update.
Runs pcon_migration.monitor_update() against a LOCAL MOCK page that imitates the pCon dialog markup (class names, button roles, texts) in a separate,
non-persistent Chromium - the pCon profile / live pCon window are not touched. Everything here is SIMULATED and labelled so in the reports.
The mock 'decision' injection (--self-test-click in the popup) exists only here; a real run always waits for a human click.
usage: step20_mock_validation.py [--only NAME ...] [--manual]   (--manual: do not inject a decision; YOU click the popup)"""
import argparse
import csv
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, r"C:\pcon_automation")
from playwright.sync_api import sync_playwright  # noqa: E402

import pcon_migration as pm  # noqa: E402

BASE = Path(r"C:\pcon_automation\live_diagnostics\migration_interaction")
BASE.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(BASE / "step20.log", encoding="utf-8"), logging.StreamHandler()])
log = logging.getLogger("step20")

ap = argparse.ArgumentParser()
ap.add_argument("--only", nargs="*")
ap.add_argument("--manual", action="store_true", help="do not inject decisions: the tester clicks the popup (applies to the migration scenarios)")
args = ap.parse_args()

MOCK = r"""<!doctype html><meta charset=utf-8><title>MOCK pCon (simulation)</title>
<style>body{font-family:Segoe UI,sans-serif;background:#eee} .ms-Dialog{position:fixed;left:30%;top:20%;width:40%;background:#fff;border:1px solid #999;padding:20px}
.ms-Button{padding:6px 14px;margin:6px;border:1px solid #888;background:#f4f4f4}.ms-Button--primary{background:#0f6cbd;color:#fff}.ms-Dialog-button--close{float:right}
#banner{background:#fde68a;padding:8px;font-weight:bold}</style>
<div id=banner>SIMULATION - this is a local mock of the pCon.basket CE dialogs, not pCon.</div><div id=host></div>
<button id=startUpdate onclick="startUpdate()">Mock: click Update</button>
<script>
const G='\u{F0156}';
function show(title, body, buttons, icon, noX){
  document.getElementById('host').innerHTML='';
  const d=document.createElement('div'); d.className='ms-Dialog'; d.setAttribute('role','dialog');
  let h='<div>'+title+'</div>'+(noX?'':'<button class="ms-Button ms-Button--icon ms-Dialog-button ms-Dialog-button--close" aria-label="Close">'+G+'</button>');
  if(icon) h+='<div>'+icon+'</div>';
  h+=body.split('\n').map(l=>'<div>'+(l||'&nbsp;')+'</div>').join('');
  d.innerHTML=h;
  (buttons||[]).forEach(b=>{const e=document.createElement('button'); e.className='ms-Button '+(b.cls||'ms-Button--default'); e.textContent=b.t; e.onclick=b.fn; d.appendChild(e);});
  document.getElementById('host').appendChild(d);
}
function hide(){document.getElementById('host').innerHTML='';}
window.__log=[];
function progress(n,total,label,next){ let i=0; const t=setInterval(()=>{ i+=Math.ceil(total/6); if(i>=total){i=total;} show(label,i+' of '+total,[{t:'Abort'}],null,true); if(i>=total){clearInterval(t); setTimeout(next,600);} },350); }
function finalStatus(upd,extra){ show('Update status','Articles updated: '+upd+(extra?'\n\n'+extra:''),[{t:'Close',fn:hide}],'\u{F05E1}'); }
function startUpdate(){
  const sc=new URLSearchParams(location.search).get('scenario');
  show('Update articles','',[],null,true); // transitional spinner dialog (no buttons)
  setTimeout(()=>{
    if(sc==='none'){ progress(0,882,'Updating articles',()=>finalStatus(882)); return; }
    show('Article migration required','One or more articles require migration to match the current product data. During migration, an attempt is made to map the stored article variant as exactly as possible to the current product data. However, deviations in the configuration may still occur.\n\nDo you want to migrate the articles now?',
      [{t:'Yes',cls:'ms-Button--primary',fn:()=>{window.__log.push('MOCK received YES click'); progress(0,882,'Updating articles',()=>progress(0,882,'Generating update report',()=>finalStatus(882,'(simulated) migration performed: 168 articles migrated.')));}},
       {t:'No',cls:'ms-Button--default',fn:()=>{window.__log.push('MOCK received NO click'); show('Update articles','',[],null,true); setTimeout(()=>finalStatus(714,'(simulated) 168 articles require migration and were not updated.'),1200);}}],'\u{F04E6}');
    if(sc==='resolve_manually'){ setTimeout(()=>{window.__log.push('MOCK: dialog answered directly in the pCon window'); show('Update articles','',[],null,true); setTimeout(()=>finalStatus(714,'(simulated) 168 articles require migration and were not updated.'),1200);},4000); }
  },1500);
}
</script>"""

SCENARIOS = [
    # name, mock scenario, popup self-test click (None = tester/manual), expectation
    ("migration_yes", "migration", "yes", {"decision": "yes", "button": "Yes"}),
    ("migration_no", "migration", "no", {"decision": "no", "button": "No"}),
    ("no_migration_dialog", "none", None, {"decision": None, "button": None}),
    ("popup_closed_cancel", "migration", "close", {"decision": "cancelled", "button": None}),
    ("resolved_in_pcon_window", "resolve_manually", None, {"decision": "resolved_in_pcon", "button": None}),
]

# ---- unit checks of the count parser (formats are GUESSES about pCon wording; unknown wording must yield None, never a number)
PARSER_CASES = [
    ("Update status\nArticles updated: 714\n168 articles require migration", 714, 168),
    ("Articles updated: 714\nArticles requiring migration: 168", 714, 168),
    ("Articles updated: 714\nMigration required: 168", 714, 168),
    ("Update status\nArticles updated: 72\nClose", 72, None),
    ("One or more articles require migration to match the current product data.", None, None),
]


def run_scenario(pw, name, scenario, click, expect):
    d = BASE / "tests" / name
    d.mkdir(parents=True, exist_ok=True)
    counter = [0]
    rec = {"test": name, "SIMULATED": True, "mock_scenario": scenario, "started": datetime.now().isoformat(timespec="seconds"), "expect": expect}
    browser = pw.chromium.launch(headless=False)  # separate, non-persistent browser: pCon profile untouched
    page = browser.new_page(viewport={"width": 1100, "height": 700})
    try:
        page.set_content(MOCK.replace("location.search", f"'?scenario={scenario}'"))
        page.wait_for_timeout(500)

        def shot(n):
            counter[0] += 1
            page.screenshot(path=str(d / f"{counter[0]:02d}_{n}.png"))

        shot("mock_before_update")
        page.locator("#startUpdate").click()  # the mock's own Update button (the real flow does exactly one Update click before this call)
        inject = None if args.manual else click
        res = pm.monitor_update(page, d, log, shot, self_test_decision=inject, stall_s=120, max_s=300)
        rec["result"] = res
        rec["mock_received"] = page.evaluate("() => window.__log") if not page.is_closed() else None
    finally:
        rec["finished"] = datetime.now().isoformat(timespec="seconds")
        browser.close()
    r = rec["result"]
    rec["popup_ui"] = json.loads((d / "migration_popup_ui.json").read_text(encoding="utf-8")) if (d / "migration_popup_ui.json").exists() else None
    checks = {}
    if expect["decision"] in ("yes", "no"):
        checks["migration_dialog_detected"] = r["migration_dialog_seen"] is True
        checks["popup_text_and_buttons"] = bool(rec["popup_ui"]) and rec["popup_ui"]["heading"] == "Article Migration Required" and rec["popup_ui"]["buttons"] == ["YES \u2014 Migrate articles", "NO \u2014 Skip migration"] \
            and "map stored article variants to the current product data" in rec["popup_ui"]["message"] and "Configuration deviations may still occur." in rec["popup_ui"]["message"]
        checks["no_default_focus_on_buttons"] = bool(rec["popup_ui"]) and "button" not in (rec["popup_ui"]["focus_widget"] or "")
        checks["decision_recorded"] = r["decision"] == expect["decision"]
        checks["correct_button_clicked_once"] = r["clicked_button"] == expect["button"] and (rec["mock_received"] or []).count(f"MOCK received {expect['button'].upper()} click") == 1 and len([x for x in (rec["mock_received"] or []) if x.startswith("MOCK received")]) == 1
        checks["final_popup_captured_and_closed"] = r["final_popup_captured"] and r["final_popup_closed"] is True and r["status"] == "completed"
        checks["counts_recorded"] = r.get("articles_updated") == (882 if expect["decision"] == "yes" else 714)
    elif expect["decision"] is None:
        checks["no_migration_dialog_no_popup"] = r["migration_dialog_seen"] is False and r["decision"] is None and rec["popup_ui"] is None
        checks["normal_flow_completed"] = r["status"] == "completed" and r["final_popup_closed"] is True and r.get("articles_updated") == 882
    elif expect["decision"] == "cancelled":
        checks["decision_cancelled"] = r["decision"] == "cancelled" and r["status"] == "stopped_cancelled"
        checks["nothing_clicked"] = r["clicked_button"] is None and not (rec["mock_received"] or [])
        checks["dialog_left_untouched"] = r["migration_dialog_seen"] is True
    elif expect["decision"] == "resolved_in_pcon":
        checks["detected_answer_in_pcon_window"] = r["decision"] == "resolved_in_pcon"
        checks["no_click_by_script"] = r["clicked_button"] is None and not [x for x in (rec["mock_received"] or []) if x.startswith("MOCK received")]
        checks["final_popup_captured_and_closed"] = r["final_popup_captured"] and r["final_popup_closed"] is True
    rec["checks"] = checks
    rec["status"] = "PASS" if all(checks.values()) else "FAIL"
    log.info("TEST %s: %s %s", name, rec["status"], {k: v for k, v in checks.items() if not v} or "")
    (d / "result.json").write_text(json.dumps(rec, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return rec


def main():
    out = {"SIMULATED": True, "note": "mock page, no pCon update was executed", "parser_cases": [], "tests": []}
    for text, upd, mig in PARSER_CASES:
        got = pm.parse_counts(text)
        out["parser_cases"].append({"text": text, "expected": [upd, mig], "got": [got["articles_updated"], got["articles_requiring_migration"]], "ok": [got["articles_updated"], got["articles_requiring_migration"]] == [upd, mig]})
    log.info("parser cases: %s", [c["ok"] for c in out["parser_cases"]])
    with sync_playwright() as pw:
        for name, scen, click, expect in SCENARIOS:
            if args.only and name not in args.only:
                continue
            if scen == "resolve_manually" or click is None:
                pass
            out["tests"].append(run_scenario(pw, name, scen, click, expect))
    out["all_passed"] = all(t["status"] == "PASS" for t in out["tests"]) and all(c["ok"] for c in out["parser_cases"])
    (BASE / "migration_interaction_report.json").write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    with open(BASE / "migration_interaction_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["test", "SIMULATED", "status", "migration_dialog_seen", "user_decision", "clicked_button", "migration_authorized", "articles_updated", "articles_requiring_migration",
                    "migration_count_source", "final_status", "final_popup_closed", "warnings", "errors", "failed_checks"])
        for t in out["tests"]:
            r = t["result"]
            w.writerow([t["test"], True, t["status"], r["migration_dialog_seen"], r["decision"], r["clicked_button"], r.get("migration_authorized"), r.get("articles_updated"),
                        r.get("articles_requiring_migration"), r.get("migration_count_source"), r["status"], r["final_popup_closed"], json.dumps(r["warnings"], ensure_ascii=False),
                        json.dumps(r["errors"], ensure_ascii=False), ",".join(k for k, v in t["checks"].items() if not v)])
    log.info("ALL PASSED: %s", out["all_passed"])


main()
