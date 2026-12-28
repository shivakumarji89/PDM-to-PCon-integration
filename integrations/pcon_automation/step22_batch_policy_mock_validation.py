"""Step 22: mock tests for ONE GLOBAL MIGRATION DECISION PER BATCH (pcon_migration.BatchMigrationPolicy). No pCon update is executed.
Each mock 'file' gets its own page with its own dialog, so a policy decision must be APPLIED by a separate Yes/No click on every file's dialog.
All results are SIMULATED. The popup decision is injected with the popup's --self-test-click (mock only); a live run always needs a human click.
usage: step22_batch_policy_mock_validation.py [--only NAME ...]"""
import argparse
import csv
import json
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, r"C:\pcon_automation")
from playwright.sync_api import sync_playwright  # noqa: E402

import pcon_migration as pm  # noqa: E402

BASE = Path(r"C:\pcon_automation\live_diagnostics\migration_batch_policy")
BASE.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(BASE / "step22.log", encoding="utf-8"), logging.StreamHandler()])
log = logging.getLogger("step22")
ap = argparse.ArgumentParser()
ap.add_argument("--only", nargs="*")
args = ap.parse_args()

# the mock page is the one used (and validated) in step20
_s20 = Path(r"C:\pcon_automation\step20_mock_validation.py").read_text(encoding="utf-8")
MOCK = re.search(r'MOCK = r"""(.*?)"""\n\nSCENARIOS', _s20, re.S).group(1)

BATCHES = {
    "batch_yes": {"files": [("F1_no_migration", "none"), ("F2_migration", "migration"), ("F3_migration", "migration"), ("F4_no_migration", "none"), ("F5_migration", "migration")], "click": "yes"},
    "batch_no": {"files": [("F1_no_migration", "none"), ("F2_migration", "migration"), ("F3_migration", "migration"), ("F4_no_migration", "none"), ("F5_migration", "migration")], "click": "no"},
    "batch_cancel": {"files": [("F1_no_migration", "none"), ("F2_migration", "migration"), ("F3_migration", "migration"), ("F4_no_migration", "none")], "click": "close"},
    "batch_no_migration_at_all": {"files": [("F1", "none"), ("F2", "none"), ("F3", "none")], "click": "yes"},
    "batch_resolved_directly_in_pcon": {"files": [("F1_answered_in_pcon", "resolve_manually", None), ("F2_migration", "migration")], "click": "yes"},
}
# "new batch resets the decision": two consecutive batches with different answers
RESET_PAIR = [("reset_batch_1_yes", {"files": [("A1_migration", "migration"), ("A2_migration", "migration")], "click": "yes"}),
              ("reset_batch_2_no", {"files": [("B1_migration", "migration"), ("B2_migration", "migration")], "click": "no"})]


def run_batch(pw, name, spec):
    policy = pm.BatchMigrationPolicy(name)  # a NEW policy object per batch = decision reset
    browser = pw.chromium.launch(headless=False)  # separate, non-persistent: pCon profile untouched
    files = []
    try:
        for i, entry in enumerate(spec["files"], 1):
            fname, scen = entry[0], entry[1]
            inject = entry[2] if len(entry) > 2 else spec["click"]  # per-file override: None = nobody clicks the popup (mock resolves the pCon dialog itself)
            d = BASE / name / f"{i:02d}_{fname}"
            d.mkdir(parents=True, exist_ok=True)
            rec = {"file": fname, "mock_scenario": scen, "SIMULATED": True}
            if policy.cancelled:
                rec["status"] = "NOT PROCESSED (batch cancelled)"
                files.append(rec)
                log.info("[%s] %s: not processed - batch cancelled", name, fname)
                continue
            counter = [0]
            page = browser.new_page(viewport={"width": 1000, "height": 640})
            page.set_content(MOCK.replace("location.search", f"'?scenario={scen}'"))
            page.wait_for_timeout(300)

            def shot(n, page=page, d=d, counter=counter):
                counter[0] += 1
                page.screenshot(path=str(d / f"{counter[0]:02d}_{n}.png"))
            page.locator("#startUpdate").click()  # stands in for the one real Update click
            res = pm.monitor_update(page, d, log, shot, self_test_decision=inject, stall_s=120, max_s=300, policy=policy, file_label=fname)
            rec["mock_received"] = page.evaluate("() => window.__log") if not page.is_closed() else None
            page.close()
            rec["result"] = res
            rec["popup_ui_file_present"] = (d / "migration_popup_ui.json").exists()
            rec["popup_ui"] = json.loads((d / "migration_popup_ui.json").read_text(encoding="utf-8")) if rec["popup_ui_file_present"] else None
            rec["status"] = res["status"]
            files.append(rec)
            log.info("[%s] %s -> %s decision=%s source=%s popup_shown=%s clicked=%s updated=%s", name, fname, res["status"], res.get("decision"), res.get("decision_source"),
                     res.get("popup_shown_for_this_file"), res.get("clicked_button"), res.get("articles_updated"))
            if res["status"].startswith("stopped_"):
                policy.cancelled = True
    finally:
        browser.close()
    return {"batch": name, "click_injected_at_first_popup": spec["click"], "policy": policy.snapshot(), "files": files}


def clicks(rec, which=None):
    msgs = [x for x in (rec.get("mock_received") or []) if x.startswith("MOCK received")]
    return msgs if which is None else [m for m in msgs if m.endswith(f"{which} click")]


def check_batch(name, b, spec):
    c, f, pol = {}, b["files"], b["policy"]
    mig = [x for x in f if x["mock_scenario"] in ("migration",) and "result" in x]
    non = [x for x in f if x["mock_scenario"] == "none"]
    if name in ("batch_yes", "batch_no"):
        dec = "yes" if name == "batch_yes" else "no"
        lab = "YES" if dec == "yes" else "NO"
        c["exactly_one_popup_for_the_batch"] = pol["popups_shown"] == 1
        c["popup_only_on_first_migration_file"] = [x["file"] for x in f if x.get("popup_ui_file_present")] == ["F2_migration"]
        c["popup_labels_are_batch_wide"] = bool(f[1]["popup_ui"]) and f[1]["popup_ui"]["buttons"] == [pm.BATCH_YES_LABEL, pm.BATCH_NO_LABEL] and "ONE decision" in (f[1]["popup_ui"].get("scope_note") or "") and f[1]["popup_ui"].get("trigger_file") == "F2_migration"
        c["global_decision_stored"] = pol["decision"] == dec and pol["decided_on_file"] == "F2_migration"
        c["first_file_answered_by_user_popup"] = f[1]["result"]["decision_source"].startswith("user popup")
        c["later_files_used_global_policy_no_popup"] = all(x["result"]["decision_source"].startswith("global batch policy") and x["result"]["popup_shown_for_this_file"] is False for x in (f[2], f[4]))
        c["each_migration_file_clicked_independently_once"] = all(len(clicks(x)) == 1 and len(clicks(x, lab)) == 1 and x["result"]["clicked_button"] == ("Yes" if dec == "yes" else "No") for x in mig)
        c["files_without_migration_continue_normally"] = all(x["result"]["migration_dialog_seen"] is False and x["result"]["status"] == "completed" and x["result"]["articles_updated"] == 882 and not x["popup_ui_file_present"] and not clicks(x) for x in non)
        c["every_final_popup_captured_and_closed"] = all(x["result"]["final_popup_captured"] and x["result"]["final_popup_closed"] is True and x["result"]["status"] == "completed" for x in f)
        c["updated_counts_match_decision"] = all(x["result"]["articles_updated"] == (882 if dec == "yes" else 714) for x in mig)
        c["decision_recorded_per_file"] = [a["file"] for a in pol["applications"]] == ["F2_migration", "F3_migration", "F5_migration"] and all(a["decision"] == dec for a in pol["applications"])
    elif name == "batch_cancel":
        c["one_popup_shown"] = pol["popups_shown"] == 1
        c["cancel_recorded"] = f[1]["result"]["decision"] == "cancelled" and f[1]["status"] == "stopped_cancelled" and pol["cancelled"] and pol["decision"] is None
        c["nothing_clicked_in_pcon"] = not clicks(f[1])
        c["batch_stopped_remaining_not_processed"] = [x["status"] for x in f[2:]] == ["NOT PROCESSED (batch cancelled)"] * 2
        c["file_before_cancel_unaffected"] = f[0]["result"]["status"] == "completed"
    elif name == "batch_no_migration_at_all":
        c["no_popup"] = pol["popups_shown"] == 0 and pol["decision"] is None and not any(x["popup_ui_file_present"] for x in f)
        c["all_completed"] = all(x["result"]["status"] == "completed" and x["result"]["articles_updated"] == 882 for x in f)
    elif name == "batch_resolved_directly_in_pcon":
        c["first_answered_directly_no_script_click"] = f[0]["result"]["decision"] == "resolved_in_pcon" and not [m for m in clicks(f[0])]
        c["no_decision_stored_from_direct_answer"] = pol["decision"] == "yes" and pol["decided_on_file"] == "F2_migration"
        c["second_file_asked_because_no_decision_existed"] = f[1]["result"]["popup_shown_for_this_file"] is True and f[1]["result"]["clicked_button"] == "Yes"
        c["informational_popups_shown"] = pol["popups_shown"]  # 2: the first popup was dismissed by the direct pCon answer (documented edge case)
    return c


def main():
    out = {"SIMULATED": True, "note": "mock pages only - no pCon update was executed", "batches": [], "reset_test": None}
    with sync_playwright() as pw:
        for name, spec in BATCHES.items():
            if args.only and name not in args.only:
                continue
            b = run_batch(pw, name, spec)
            b["checks"] = check_batch(name, b, spec)
            b["status"] = "PASS" if all(v for v in b["checks"].values() if isinstance(v, bool)) else "FAIL"
            log.info("BATCH %s: %s %s", name, b["status"], {k: v for k, v in b["checks"].items() if v is False} or "")
            out["batches"].append(b)
        if not args.only or "new_batch_resets_decision" in args.only:
            runs = [run_batch(pw, n, s) for n, s in RESET_PAIR]
            b1, b2 = runs
            chk = {
                "batch1_decision_yes_one_popup": b1["policy"]["decision"] == "yes" and b1["policy"]["popups_shown"] == 1 and all(len(clicks(x, "YES")) == 1 for x in b1["files"]),
                "batch2_is_a_new_policy_object_with_no_inherited_decision": b2["policy"]["batch_id"] != b1["policy"]["batch_id"],
                "batch2_asks_again_once": b2["policy"]["popups_shown"] == 1 and b2["files"][0]["popup_ui_file_present"] and not b2["files"][1]["popup_ui_file_present"],
                "batch2_uses_its_own_decision_no": b2["policy"]["decision"] == "no" and all(len(clicks(x, "NO")) == 1 and not clicks(x, "YES") for x in b2["files"]),
                "batch2_first_file_source_is_user_popup_not_batch1_policy": b2["files"][0]["result"]["decision_source"].startswith("user popup"),
            }
            out["reset_test"] = {"batch_1": b1, "batch_2": b2, "checks": chk, "status": "PASS" if all(chk.values()) else "FAIL"}
            log.info("RESET TEST: %s %s", out["reset_test"]["status"], {k: v for k, v in chk.items() if not v} or "")
    out["all_passed"] = all(b["status"] == "PASS" for b in out["batches"]) and (out["reset_test"] is None or out["reset_test"]["status"] == "PASS")
    (BASE / "batch_policy_report.json").write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    rows = []
    for b in out["batches"] + ([out["reset_test"]["batch_1"], out["reset_test"]["batch_2"]] if out["reset_test"] else []):
        for x in b["files"]:
            r = x.get("result") or {}
            rows.append([b["batch"], b["policy"]["decision"], x["file"], x["mock_scenario"], x["status"], r.get("migration_dialog_seen"), r.get("decision") if r.get("decision") in ("yes", "no") else (r.get("decision") if r.get("migration_dialog_seen") else None),
                         r.get("decision_source"), r.get("popup_shown_for_this_file"), r.get("clicked_button"), r.get("articles_updated"), r.get("articles_requiring_migration"), r.get("final_popup_closed"),
                         json.dumps(r.get("warnings", []), ensure_ascii=False), json.dumps(r.get("errors", []), ensure_ascii=False)])
    with open(BASE / "batch_policy_summary.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["batch", "global_decision_at_end", "file", "mock_scenario", "file_status", "migration_required", "decision_applied_to_this_file", "decision_source", "popup_shown_for_this_file",
                    "clicked_button", "articles_updated", "articles_requiring_migration", "final_popup_closed", "warnings", "errors"])
        w.writerows(rows)
    log.info("ALL PASSED: %s", out["all_passed"])


main()
