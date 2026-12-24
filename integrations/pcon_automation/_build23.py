from pathlib import Path

R = Path(r"C:\pcon_automation")
s = (R / "step18_batch_obx.py").read_text(encoding="utf-8")


def rep(old, new, count=1):
    global s
    assert s.count(old) == count, (s.count(old), old[:80])
    s = s.replace(old, new)


# ---- header
rep('"""Step 18: batch proof of concept.', '"""Step 23 (= step18 + ONE GLOBAL MIGRATION DECISION PER BATCH, see pcon_migration.BatchMigrationPolicy; PARTIAL status when migration is skipped).\nStep 18 text follows. Step 18: batch proof of concept.')
rep("usage: step18_batch_obx.py SOURCE_DIR MM/DD/YYYY [--inventory-only] [--only SUBSTR ...]",
    "usage: step23_batch_obx.py SOURCE_DIR MM/DD/YYYY [--inventory-only] [--only SUBSTR ...] [--batch-id ID]\nThe migration decision is asked at most ONCE per run (= one batch) in a separate desktop popup, stored for this batch only and applied to every later\nmigration-required file by clicking Yes/No on that file's own pCon dialog. A new run = a new batch = no inherited decision.")
rep("import zlib\n", "import sys\nimport zlib\n")
rep("from playwright.sync_api import sync_playwright\n", "from playwright.sync_api import sync_playwright\n\nsys.path.insert(0, r\"C:\\pcon_automation\")\nimport pcon_migration as pm  # noqa: E402\n")

# ---- paths / config: separate output folders (step18 evidence untouched), import-safe argument handling
rep('RUNS = ROOT / "batch_runs"\nEXPORTS = ROOT / "batch_exports"', 'RUNS = ROOT / "batch_runs_step23"\nEXPORTS = ROOT / "batch_exports_step23"\nREPORT_DIR = ROOT')
old = s[s.index("ap = argparse.ArgumentParser()"):s.index('logging.basicConfig(')]
new = '''UPDATE_DATE = UPD_ISO = SRC_DIR = None
args = None


def parse_args(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("source_dir")
    ap.add_argument("update_date", help="MM/DD/YYYY, supplied at runtime")
    ap.add_argument("--inventory-only", action="store_true")
    ap.add_argument("--only", nargs="*", default=None, help="process only files whose relative path contains one of these substrings")
    ap.add_argument("--batch-id", default=None)
    return ap.parse_args(argv)


def configure(update_date, source_dir):
    global UPDATE_DATE, UPD_ISO, SRC_DIR
    if not re.fullmatch(r"\\d{2}/\\d{2}/\\d{4}", update_date):
        raise SystemExit("update date must be MM/DD/YYYY")
    UPDATE_DATE = update_date
    UPD_ISO = f"{UPDATE_DATE[6:]}-{UPDATE_DATE[:2]}-{UPDATE_DATE[3:5]}"
    SRC_DIR = Path(source_dir)


RUNS.mkdir(exist_ok=True)
EXPORTS.mkdir(exist_ok=True)
'''
s = s.replace(old, new)
rep('ROOT / "step18_batch.log"', 'ROOT / "step23_batch.log"')
rep('ROOT / "step18_file_inventory.csv"', 'REPORT_DIR / "step23_file_inventory.csv"')
rep('ROOT / "step18_batch_report.json"', 'REPORT_DIR / "step23_batch_report.json"')
rep('ROOT / "step18_batch_summary.csv"', 'REPORT_DIR / "step23_batch_summary.csv"')

# ---- update phase: replace the whole monitoring block by the shared, tested helper
start = s.index("        # ---- THE ONE CLICK")
end = s.index("        # ---- export")
block = '''        # ---- THE ONE CLICK
        phase("update_running")
        r["update_clicked"] = True  # set BEFORE the click: from here on this file is never re-run automatically
        r["update_clicked_at"] = datetime.now().isoformat(timespec="seconds")
        (run.dir / "result.json").write_text(json.dumps(r, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        btn.click()
        log.info("[%s] CLICKED Update once at %s", stem, r["update_clicked_at"])
        process_after_update(page, run, r, POLICY, rec["filename"])  # migration dialog (batch policy), final popup capture + close; raises FileStop otherwise
        phase("final_popup")

'''
s = s[:start] + block + s[end:]

# ---- helpers inserted before process_file
helpers = '''# ----------------------------------------------------------------------------- Step 23: update outcome + migration policy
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
        r["popup_counts"] = {k.strip(): int(v) for k, v in re.findall(r"([A-Za-z][A-Za-z ]+?)\\s*:\\s*(\\d+)", ft)}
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


'''
rep("# ----------------------------------------------------------------------------- one file\n", helpers + "# ----------------------------------------------------------------------------- one file\n")

# ---- status block in process_file -> compute_status
start = s.index("    # ---- status\n    v = r.get(\"export_verification\") or {}")
end = s.index("    (run.dir / \"result.json\").write_text(", start)
s = s[:start] + "    # ---- status\n    compute_status(r, expected)\n" + s[end:]

# FileStop handler: remember batch-stop requests
rep('''    except FileStop as ex:
        r["errors"].append(str(ex))''', '''    except FileStop as ex:
        r["errors"].append(str(ex))
        if r.get("stop_batch"):
            log.error("[%s] this stop also ends the batch (no decision / cancelled): remaining files will not be processed", stem)''')

# ---- reports: partial counts + migration columns
rep('''        "files_not_verified": sum(1 for x in results if x["status"] == "NOT VERIFIED"),''', '''        "files_not_verified": sum(1 for x in results if x["status"] == "NOT VERIFIED"),
        "files_partial": sum(1 for x in results if x["status"] == "PARTIAL"),
        "files_not_processed": sum(1 for x in results if x["status"] == "NOT PROCESSED"),
        "files_requiring_migration": sum(1 for x in results if (x.get("migration") or {}).get("required")),
        "total_articles_requiring_migration_reported": sum(((x.get("migration") or {}).get("articles_requiring_migration_reported") or 0) for x in results),
        "total_articles_not_updated_in_partial_files": sum(((x.get("partial") or {}).get("articles_not_updated") or 0) for x in results),''')
rep('''    batch_complete = (summary["files_discovered"] == len(results) and summary["files_passed"] == len(results))''', '''    batch_complete = (summary["files_discovered"] == len(results) and summary["files_passed"] == len(results))  # PARTIAL / NOT PROCESSED are never full success''')
rep('''"batch_proof_successful": bool(batch_complete), "summary": summary,''', '''"batch_fully_successful": bool(batch_complete), "batch_proof_successful": bool(batch_complete),
              "migration_policy": (POLICY.snapshot() if POLICY else None), "summary": summary,''')
rep('''"update_date", "checkboxes_verified_unchecked", "update_clicked", "articles_updated_reported",''', '''"update_date", "checkboxes_verified_unchecked", "update_clicked", "articles_updated_reported", "articles_requiring_migration", "migration_required", "migration_decision_applied",
            "migration_decision_source", "migration_popup_shown_for_this_file", "migration_authorized", "configuration_deviations_possible",''')
rep('''            row["price_date_distinct_in_export"] = v.get("priceDate_export_distinct")''', '''            row["price_date_distinct_in_export"] = v.get("priceDate_export_distinct")
            m = x.get("migration") or {}
            row.update(migration_required=m.get("required"), migration_decision_applied=m.get("decision") or m.get("decision_raw"), migration_decision_source=m.get("decision_source"),
                       migration_popup_shown_for_this_file=m.get("popup_shown_for_this_file"), migration_authorized=m.get("migration_authorized"),
                       configuration_deviations_possible=m.get("configuration_deviations_possible"))''')

# ---- batch loop (testable) + main
old = s[s.index("    todo = sorted(inv, key=lambda r: r[\"size_bytes\"])"):s.index("    summary = write_reports(inv, results, started, datetime.now()")]
new = '''    todo = sorted(inv, key=lambda r: r["size_bytes"])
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
'''
s = s.replace(old, new)
rep('''def main():
    started''', '''def run_batch(todo, inv, process_fn, policy, started, report_fn=None):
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
    global args
    args = parse_args()
    configure(args.update_date, args.source_dir)
    started''')
rep("    if args.inventory_only:\n        return\n", "    if args.inventory_only:\n        return\n")
rep("\n\nmain()", "\n\nif __name__ == \"__main__\":\n    main()")
(R / "step23_batch_obx.py").write_text(s, encoding="utf-8")
print("built", len(s))
