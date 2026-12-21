"""Real-MDB verification of article text-block pricing + export (works on a COPY only).

    python scripts/verify_article_text_export.py <source.mdb> <work_dir> [article_code] [--reuse]

``--reuse`` skips the (slow, live-PDM) computation and reloads <work_dir>/computed.pkl.

Reads <source.mdb> (never writes it; its SHA-256 is compared before/after), copies it to
<work_dir>/work.mdb, deletes every upcharge row of one article from the COPY, computes prices
against the live PDM, exports them into the copy and reads everything back. Prints a JSON report.
"""
from __future__ import annotations

import hashlib
import json
import pickle
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.application_context import ApplicationContext  # noqa: E402
from services.mdb_reverse_engineering_service import MdbReverseEngineeringService  # noqa: E402
from services.price_mdb_export_service import PriceMdbExportService  # noqa: E402
from services.price_text_blocks import name_key, surcharge_option_id  # noqa: E402
from services.pricing_service import PriceParams, PricingService  # noqa: E402


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_prices(svc, mdb):
    arts = {str(r["com_ArticleID"]): r["com_ArticleCode"]
            for r in svc.read_table(mdb, "SELECT com_ArticleID, com_ArticleCode FROM tCOMd_Article")}
    rows = svc.read_table(
        mdb, "SELECT com_PriceID, com_ArticleID, com_PriceListID, com_VariantCondition, "
             "com_PriceLevelCode, sys_ISOCurrencyCode, com_PriceValue, com_TextID FROM tCOMd_Price")
    out = {}
    for r in rows:
        key = (arts.get(str(r["com_ArticleID"]), "?"), str(r["com_PriceListID"]),
               r["com_VariantCondition"] or "", r["com_PriceLevelCode"], r["sys_ISOCurrencyCode"])
        out.setdefault(key, []).append(r)
    return out, rows


def table_counts(svc, mdb):
    names = [r["n"] for r in svc.read_table(
        mdb, "SELECT Name AS n FROM MSysObjects WHERE Type=1 AND Name LIKE 'tCOMd_*'")] \
        if False else ["tCOMd_Article", "tCOMd_Price", "tCOMd_GlobalPrice", "tCOMd_Text",
                       "tCOMd_PriceList2", "tCOMd_Package", "tCOMd_Class", "tCOMd_Property"]
    out = {}
    for n in names:
        try:
            out[n] = int(svc.read_table(mdb, f"SELECT COUNT(*) AS n FROM {n}")[0]["n"])
        except Exception as exc:  # table absent in this MDB
            out[n] = f"n/a ({type(exc).__name__})"
    return out


def main(src: str, work_dir: str, article: str = "AER1A11", reuse: bool = False) -> dict:
    src_p = Path(src)
    work_d = Path(work_dir)
    work_d.mkdir(parents=True, exist_ok=True)
    work = work_d / "work.mdb"
    sha_before = sha(src_p)
    shutil.copy2(src_p, work)

    ctx = ApplicationContext()
    svc = ctx.mdb_service
    report: dict = {"source": str(src_p), "work_copy": str(work), "article_deleted": article}

    # 1. import + compute (source read-only)
    imp = MdbReverseEngineeringService(ctx)
    pkl = work_d / "computed.pkl"
    if reuse and pkl.is_file():
        snap, res = pickle.loads(pkl.read_bytes())
    else:
        snap = imp.import_snapshot(imp.read(src_p, include_prices=True))
        baseline = list(snap.price_records)        # imported rows, before compute replaces them
        snap_for_pickle_baseline = baseline
        pricing = PricingService(ctx)
        res = pricing.compute(PriceParams(mydate="21-Dec-2026", site_id=1, program_code="seating"), snap)
        res.baseline = baseline
        pkl.write_bytes(pickle.dumps((snap, res)))
    baseline = res.baseline
    report["import"] = {
        "articles": len(snap.articles), "price_records_imported": len(baseline),
        "price_text_names": len(snap.price_text_names_by_id),
        "article_rows_with_text_id": sum(1 for r in baseline if not r.is_global and r.text_id),
    }
    names = snap.price_text_names_by_id
    mislinked = [r for r in baseline
                 if not r.is_global and r.level == "X" and r.text_id
                 and name_key(names.get(r.text_id, "")) != name_key(surcharge_option_id(r.variant_condition))]
    report["mislinked_in_source_mdb"] = len(mislinked)
    ts = res.text_summary
    report["compute"] = {
        "records": len(res.records), "unresolved_items": len(res.unresolved),
        "text_summary": {k: v for k, v in ts.items() if k not in ("conflict_details", "mislinked_details")},
        "mislinked_details": ts.get("mislinked_details", [])[:3],
        "warnings_about_mislinked": [w for w in res.warnings if "different option" in w],
    }

    # 2. reference state of the copy, then delete one article's upcharges from the COPY
    before, before_rows = read_prices(svc, work)
    counts_before = table_counts(svc, work)
    victims = [r for k, rs in before.items() if k[0] == article and k[3] == "X" for r in rs]
    ops = [{"op": "delete", "table": "tCOMd_Price", "where": {"com_PriceID": r["com_PriceID"]}}
           for r in victims]
    batch = svc.execute_batch(work, ops, transaction=True)
    report["deleted_from_copy"] = {"rows": len(victims), "ok": bool(batch.ok)}
    original_text_by_key = {k: rs[0]["com_TextID"] for k, rs in before.items()
                            if k[0] == article and k[3] == "X"}

    # 3. export (preview, then real) into the copy
    export = PriceMdbExportService(ctx)
    preview = export.export(snap, work, dry_run=True)
    report["preview"] = {k: preview.get(k) for k in
                         ("ok", "inserted_prices", "updated_prices", "skipped_existing", "error")}
    result = export.export(snap, work)
    report["export"] = {k: result.get(k) for k in
                        ("ok", "inserted_prices", "updated_prices", "skipped_existing", "failed",
                         "verified", "verification_failure_count", "verification_failures", "error")}

    # 4. independent read-back of the copy
    after, after_rows = read_prices(svc, work)
    counts_after = table_counts(svc, work)
    texts = {str(r["com_TextID"]): (r["com_TextName"], r["com_TextTypeCode"])
             for r in svc.read_table(work, "SELECT com_TextID, com_TextName, com_TextTypeCode FROM tCOMd_Text")}
    vic_keys = {k for k in original_text_by_key}
    restored = [k for k in vic_keys if k in after]
    wrong_id = [k for k in restored
                if str(after[k][-1]["com_TextID"]) != str(original_text_by_key[k])]
    mismatched_name = [k for k in restored
                       if after[k][-1]["com_TextID"] is not None
                       and name_key(texts.get(str(after[k][-1]["com_TextID"]), ("", ""))[0])
                       != name_key(surcharge_option_id(k[2]))]
    base_with_text = [k for k, rs in after.items() if k[3] == "B" and any(r["com_TextID"] is not None for r in rs)]
    dup_keys = [k for k, rs in after.items() if len(rs) > 1]
    dup_before = [k for k, rs in before.items() if len(rs) > 1]
    changed_other = []
    for k, rs in before.items():
        if k in vic_keys:
            continue
        a = after.get(k)
        if a is None:
            changed_other.append((k, "missing after export"))
        elif str(a[-1]["com_TextID"]) != str(rs[-1]["com_TextID"]):
            changed_other.append((k, "text link changed"))
    value_updates = sum(1 for k, rs in before.items()
                        if k not in vic_keys and k in after
                        and abs(float(after[k][-1]["com_PriceValue"]) - float(rs[-1]["com_PriceValue"])) > 1e-9)
    report["readback"] = {
        "price_rows_before_delete": len(before_rows), "price_rows_after_export": len(after_rows),
        "deleted_keys": len(vic_keys), "restored_keys": len(restored),
        "restored_with_original_text_id": len(restored) - len(wrong_id),
        "restored_wrong_text_id": len(wrong_id), "restored_text_name_not_option": len(mismatched_name),
        "base_rows_with_text": len(base_with_text),
        "duplicate_keys_after": len(dup_keys), "duplicate_keys_before": len(dup_before),
        "untouched_rows_missing_or_text_changed": len(changed_other),
        "untouched_rows_value_updated_to_live_pdm": value_updates,
        "text_types_of_restored_links": dict(Counter(
            texts.get(str(after[k][-1]["com_TextID"]), ("", "?"))[1] for k in restored
            if after[k][-1]["com_TextID"] is not None)),
        "table_counts_before": counts_before, "table_counts_after": counts_after,
    }
    report["source_mdb_unchanged"] = sha(src_p) == sha_before
    return report


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--reuse"]
    out = main(*args[:3], reuse="--reuse" in sys.argv)
    print(json.dumps(out, indent=2, default=str))
