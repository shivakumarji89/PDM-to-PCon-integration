"""Step 25: import many OBX batches into one quote, update once, export once.

The effective date comes from --date (Workbench hand-off) or a consistent
priceDate in the OBX inputs. The user confirms/overrides it before Update.
This script intentionally stops before Update unless the user types UPDATE.
"""
import argparse
import json
import logging
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

import step24_import_batches as step24
import step23_batch_obx as step23

LOG = logging.getLogger("shared_quote")
MONTHS = ["January", "February", "March", "April", "May", "June",
          "July", "August", "September", "October", "November", "December"]


def parse_iso_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ValueError(f"Invalid date '{value}'; expected YYYY-MM-DD") from None


def infer_obx_date(records):
    """Return a single consistent source priceDate, otherwise None."""
    found = set()
    for rec in records:
        root = ET.parse(rec["path"]).getroot()
        for article in root.findall("./items/bskArticle"):
            node = article.find("priceDate")
            value = node.get("value") if node is not None else None
            if value:
                found.add(value[:10])
    return next(iter(found)) if len(found) == 1 else None


def combine_sources(records, target):
    """Build a temporary comparison OBX with top-level articles in import order."""
    roots = [ET.parse(rec["path"]).getroot() for rec in records]
    if not roots:
        raise step24.ImportStop("No source OBX files to combine")
    combined = ET.Element(roots[0].tag, roots[0].attrib)
    for child in roots[0]:
        if child.tag != "items":
            combined.append(ET.fromstring(ET.tostring(child, encoding="unicode")))
    items = ET.SubElement(combined, "items")
    for rec, root in zip(records, roots):
        source_items = root.find("items")
        if source_items is None:
            raise step24.ImportStop(f"{rec['filename']}: missing items node")
        for article in source_items.findall("bskArticle"):
            items.append(ET.fromstring(ET.tostring(article, encoding="unicode")))
    ET.ElementTree(combined).write(target, encoding="utf-8", xml_declaration=True)
    return target


def choose_effective_date(cli_date, inferred):
    suggested = parse_iso_date(cli_date) if cli_date else inferred
    if suggested:
        raw = input(f"Effective price date [{suggested}] (Enter accepts; type another YYYY-MM-DD to override): ").strip()
        return parse_iso_date(raw) if raw else suggested
    while True:
        raw = input("Enter effective price date (YYYY-MM-DD): ").strip()
        try:
            return parse_iso_date(raw)
        except ValueError as exc:
            print(exc)


def set_update_date(page, iso_date):
    """Open Update articles options and select the requested calendar date."""
    mm, dd, yyyy = iso_date[5:7], iso_date[8:10], iso_date[:4]
    display = f"{int(mm)}/{int(dd)}/{yyyy}"
    dots = page.locator("button.ms-CommandBarItem-link.ms-Button--hasMenu").filter(
        has=page.locator('i[data-icon-name="mdi-dots-vertical"]'))
    if dots.count() != 1:
        raise step24.ImportStop(f"Update menu button not unique: {dots.count()}")
    dots.click()
    page.get_by_role("menuitem", name="Update articles").wait_for(state="visible", timeout=15000)
    page.get_by_role("menuitem", name="Update articles").click()
    dlg_all = page.locator(".ms-Dialog").filter(has_text="Price date for article update")
    dlg_all.wait_for(state="visible", timeout=15000)
    if dlg_all.count() != 1:
        raise step24.ImportStop(f"Update options dialog not unique: {dlg_all.count()}")
    dlg = dlg_all.first
    radio = dlg.get_by_role("radio", name="Date", exact=True)
    if radio.count() != 1:
        raise step24.ImportStop("Date radio is not unique")
    if not radio.is_checked():
        radio.check()
    date_re = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
    field = dlg.get_by_text(date_re)
    if field.count() != 1:
        raise step24.ImportStop(f"Date field not unique: {field.count()}")
    field.click()
    page.wait_for_timeout(700)

    # Navigate the calendar by accessible month controls; fail closed if labels differ.
    target_month = date(int(yyyy), int(mm), int(dd)).replace(day=1)
    month_pattern = re.compile(rf"{MONTHS[int(mm)-1]}.*{yyyy}", re.I)
    calendar = page.locator("[role=dialog]").filter(has=page.locator("[aria-label]"))
    body = page.inner_text("body")
    for _ in range(24):
        if month_pattern.search(body):
            break
        prev = page.get_by_role("button", name=re.compile("previous month|prev month", re.I))
        nxt = page.get_by_role("button", name=re.compile("next month", re.I))
        # Infer direction from visible month/year text only when a parseable header exists.
        headers = re.findall(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})", body, re.I)
        if not headers:
            raise step24.ImportStop("Calendar month heading is not identifiable; Update was not clicked")
        shown = date(int(headers[-1][1]), MONTHS.index(headers[-1][0].capitalize()) + 1, 1)
        control = nxt if shown < target_month else prev
        if control.count() != 1:
            raise step24.ImportStop("Calendar navigation button is ambiguous")
        control.click()
        page.wait_for_timeout(250)
        body = page.inner_text("body")
    if not month_pattern.search(body):
        raise step24.ImportStop(f"Calendar did not reach {iso_date[:7]}; Update was not clicked")
    day_name = re.compile(rf"(^|\D){int(dd)}(\D|$)")
    candidates = []
    for loc in page.locator("[aria-label]").all():
        label = loc.get_attribute("aria-label") or ""
        if day_name.search(label) and month_pattern.search(label):
            candidates.append(loc)
    if len(candidates) != 1:
        raise step24.ImportStop(f"Calendar day is not unique for {iso_date}: {len(candidates)}")
    candidates[0].focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    if field.count() != 1 or field.inner_text().strip() != display:
        raise step24.ImportStop(f"Selected date did not verify as {display}")
    checks = dlg.locator("input[type=checkbox]").evaluate_all("els => els.map(e => ({checked:e.checked,label:((e.closest('.ms-Checkbox')||e.parentElement).innerText||'').trim()}))")
    expected_labels = ["Update quote default price date", "Reset quote tax rates", "Reset quote exchange rates"]
    if len(checks) != 3 or [x["label"].split("\n")[-1].strip() for x in checks] != expected_labels or any(x["checked"] for x in checks):
        raise step24.ImportStop(f"Update options checkboxes are not in the safe default state: {checks}")
    button = dlg.get_by_role("button", name="Update", exact=True)
    if button.count() != 1 or not button.is_enabled():
        raise step24.ImportStop("Update button is not uniquely enabled")
    return dlg, button, display, checks


def export_all(page, target):
    downloads = []
    page.on("download", lambda item: downloads.append(item))
    page.locator(step24.MENU_ICON).click()
    page.get_by_text("Export", exact=True).click()
    page.get_by_text("pCon Article list (OBX)", exact=True).click()
    dlg = page.locator(".ms-Dialog").filter(has_text="Export Options")
    dlg.wait_for(state="visible", timeout=15000)
    if dlg.count() != 1:
        raise step24.ImportStop("Export Options dialog is not unique")
    all_items = dlg.get_by_role("radio", name="all items", exact=True)
    if all_items.count() != 1:
        raise step24.ImportStop("'all items' option is not unique")
    if not all_items.is_checked():
        all_items.check()
    if not all_items.is_checked():
        raise step24.ImportStop("'all items' option did not remain selected")
    button = dlg.get_by_role("button", name="Export", exact=True)
    if button.count() != 1:
        raise step24.ImportStop("Export button is not unique")
    button.click()
    deadline = datetime.now().timestamp() + 3600
    while not downloads and datetime.now().timestamp() < deadline:
        page.wait_for_timeout(500)
    if not downloads:
        raise step24.ImportStop("No export download arrived within 60 minutes")
    target.parent.mkdir(parents=True, exist_ok=True)
    downloads[0].save_as(str(target))
    return {"path": str(target), "bytes": target.stat().st_size,
            "suggested_filename": downloads[0].suggested_filename}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("--date", help="Workbench effective date YYYY-MM-DD; user may override")
    parser.add_argument("--profile", type=Path, default=step24.PROFILE_DEFAULT)
    parser.add_argument("--report-dir", type=Path, default=step24.REPORT_DEFAULT)
    parser.add_argument("--max-per-file", type=int, default=5000)
    args = parser.parse_args(argv)
    source = args.source_dir.expanduser().resolve()
    if not source.is_dir():
        parser.error(f"Source directory not found: {source}")
    if args.date:
        parse_iso_date(args.date)
    records = step24.inventory(source, args.max_per_file)
    expected = [n for rec in records for n in rec["finals"]]
    total = len(expected)
    inferred = infer_obx_date(records)
    args.report_dir.mkdir(parents=True, exist_ok=True)
    run_dir = args.report_dir / datetime.now().strftime("shared_quote_%Y%m%d_%H%M%S")
    run_dir.mkdir()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(run_dir / "run.log", encoding="utf-8"), logging.StreamHandler()])
    combined = combine_sources(records, run_dir / "combined_source.obx")
    report = {"mode": "shared_quote_update_export", "source_dir": str(source),
              "source_files": [{"filename": r["filename"], "article_count": r["article_count"], "sha256": r["sha256"]} for r in records],
              "expected_articles": total, "inferred_obx_date": inferred, "status": "PREFLIGHT_PASSED",
              "update_clicked": False, "exported": False}
    (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    LOG.info("Preflight passed: %d OBX files, %d unique articles", len(records), total)
    effective_date = choose_effective_date(args.date, inferred)
    report["effective_date"] = effective_date
    (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nEffective date confirmed: {effective_date}")
    print(f"Files: {len(records)} | Articles: {total}")
    print("The script will import all files into one new quote, verify cumulative order, then request one Update confirmation.")

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(user_data_dir=str(args.profile.resolve()),
                    headless=False, viewport={"width": 1440, "height": 900}, accept_downloads=True)
        page = context.pages[0] if context.pages else context.new_page()
        update_run = None
        try:
            step24.start_quote(page)
            cumulative = []
            report["status"] = "IMPORTING"
            for index, rec in enumerate(records, 1):
                LOG.info("[%d/%d] Import %s (%d articles)", index, len(records), rec["filename"], rec["article_count"])
                seconds = step24.import_file(page, rec)
                cumulative.extend(rec["finals"])
                verified = step24.verify_quote(page, cumulative)
                report.setdefault("batches", []).append({"filename": rec["filename"], "articles": rec["article_count"],
                    "cumulative_articles": len(cumulative), "import_seconds": seconds, "verification": verified})
                (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            if cumulative != expected:
                raise step24.ImportStop("Internal cumulative article inventory changed unexpectedly")
            report["status"] = "ALL_BATCHES_IMPORTED_AND_VERIFIED"
            (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(f"\nAll {total} articles verified in one quote.")
            answer = input("Type UPDATE to run Update Article ONCE for all imported articles, or anything else to stop safely: ").strip()
            if answer != "UPDATE":
                report["status"] = "STOPPED_BEFORE_UPDATE_BY_USER"
                (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
                print(f"Stopped before Update. Report: {run_dir / 'report.json'}")
                return
            dlg, button, display, checkbox_state = set_update_date(page, effective_date)
            report["update_options"] = {"display_date": display, "checkboxes": checkbox_state}
            report["update_clicked"] = True
            report["update_clicked_at"] = datetime.now().isoformat(timespec="seconds")
            (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            button.click()
            LOG.info("Update clicked once for %d articles, date %s", total, effective_date)

            # Reuse Step23's established migration/update monitor and its one-decision-per-run policy.
            step23.RUNS.mkdir(parents=True, exist_ok=True)
            update_run = step23.Run({"filename": "shared_quote_all_batches.obx"}, 1)
            update_run.page = page
            policy = step23.pm.BatchMigrationPolicy(None, reliable_direct=True)
            step23.POLICY = policy
            update_report = {"warnings": [], "errors": [], "update_clicked": True}
            step23.process_after_update(page, update_run, update_report, policy, "shared quote")
            report["update_result"] = update_report
            report["update_completed"] = True

            export_path = run_dir / "combined_updated.obx"
            export_info = export_all(page, export_path)
            report["export"] = export_info
            report["exported"] = True
            step23.UPDATE_DATE = display
            step23.UPD_ISO = effective_date
            validation = step23.verify_export(export_path, combined)
            report["export_validation"] = validation
            report["status"] = "PASS" if (validation.get("valid_xml") and validation.get("export_article_count") == total
                and validation.get("article_numbers_match_in_order") and validation.get("articles_with_price_date_equal_update_date") == total) else "EXPORT_VALIDATION_FAILED"
            (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"\nRun status: {report['status']}")
            print(f"Report: {run_dir / 'report.json'}")
            print(f"Export: {export_path}")
            input("Press Enter to close the Basket browser...")
        except Exception as exc:
            report.update(status="STOPPED", error=f"{type(exc).__name__}: {exc}",
                          stopped_at=datetime.now().isoformat(timespec="seconds"))
            (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            LOG.exception("Shared quote workflow stopped")
            print(f"\nSTOPPED: {exc}\nBasket remains open for inspection. Report: {run_dir / 'report.json'}")
            input("Press Enter to close the Basket browser...")
        finally:
            if update_run is not None:
                update_run.close()
            context.close()


if __name__ == "__main__":
    main()
