"""Live Articles + grouping-metadata check: real ratio.mkproj project against a COPY of the real Ratio MDB.

Usage: python scripts/live_ratio_articles_check.py <project.mkproj> <source.mdb> <workdir>
The source MDB and the user's real export-session store are never touched.
"""
from __future__ import annotations

import hashlib, json, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core.application_context import ApplicationContext  # noqa: E402
from services.mdb_grouping_metadata_export_service import METADATA_CODE  # noqa: E402

TABLES = ["tCOMd_Article", "tCOMd_Class", "tCOMd_ArticleClass", "tCOMd_CodeScheme", "tCOMd_Property", "tCOMd_PropValue"]


def snap(db, mdb):
    data = db.read_tables(mdb, {t: f"SELECT * FROM [{t}]" for t in TABLES})
    return {t: (len(r), hashlib.sha256(json.dumps(sorted(json.dumps(x, sort_keys=True, default=str) for x in r)).encode()).hexdigest()[:12]) for t, r in data.items()}


def main(project, source, workdir):
    work = Path(workdir); work.mkdir(parents=True, exist_ok=True)
    mdb = work / "ratio_copy.mdb"; shutil.copy2(source, mdb)
    ctx = ApplicationContext(); db = ctx.mdb_service
    ctx.mdb_export_session_service.store_dir = work / "sessions"      # isolate from the user's real sessions
    ctx.project_service.load_project(project)
    snapshot = ctx.active_snapshot
    sessions = ctx.mdb_export_session_service
    session = sessions.load(snapshot)
    print("session prototypes before:", {t: bool(v) for t, v in session.prototypes.items()}, "template_kind:", session.template_kind)
    session.mdb_path = str(mdb); sessions.save(session)
    sel = set(snapshot.workflow_state.get("articles", {}).get("export_selected_article_ids", []))
    print("selected article ids in project:", len(sel))
    svc = ctx.article_mdb_export_service
    before = snap(db, mdb)

    pre = svc.export_to_session(snapshot, session, sel, dry_run=True)
    print("PREVIEW ok=%s error=%s" % (pre.get("ok"), pre.get("error")))
    print(" inserted/updated/skipped:", pre.get("inserted"), pre.get("updated"), pre.get("skipped"), "| metadata preview:", pre.get("grouping_metadata_preview"))
    mid = snap(db, mdb)
    print("PREVIEW read-only (MDB unchanged):", mid == before, "| session prototypes still empty:", not any(session.prototypes.values()))
    reloaded = sessions.load(snapshot); print("stored session prototypes after preview:", {t: bool(v) for t, v in reloaded.prototypes.items()})

    out = svc.export_to_session(snapshot, session, sel)
    print("EXPORT ok=%s error=%s counts=%s" % (out.get("ok"), out.get("error"), out.get("grouping_metadata")))
    after = snap(db, mdb); print("changed tables:", [t for t in TABLES if after[t] != before[t]], {t: (before[t][0], after[t][0]) for t in TABLES})
    print("session prototypes persisted after export:", {t: bool(v) for t, v in sessions.load(snapshot).prototypes.items()})

    # Close/reopen: fresh read of the file through a new bridge call.
    t = db.read_tables(mdb, {n: f"SELECT * FROM [{n}]" for n in TABLES})
    arts = {r["com_ArticleID"]: r for r in t["tCOMd_Article"]}
    cls = {r["com_ClassID"]: r for r in t["tCOMd_Class"]}
    meta_a = [r for r in t["tCOMd_Article"] if r["com_ArticleCode"] == METADATA_CODE]
    meta_c = [r for r in t["tCOMd_Class"] if r["com_ClassName"] == METADATA_CODE]
    cid = meta_c[0]["com_ClassID"] if meta_c else None
    links = [r for r in t["tCOMd_ArticleClass"] if r["com_ClassID"] == cid]
    print("REOPEN metadata Article rows:", len(meta_a), "| transfer filter:", meta_a[0].get("com_TransferFilterString") if meta_a else None, "| Class rows:", len(meta_c))
    print("articles linked to metadata class:", [arts[r["com_ArticleID"]]["com_ArticleCode"] for r in links])
    print("metadata Article linked to classes:", [cls[r["com_ClassID"]]["com_ClassName"] for r in t["tCOMd_ArticleClass"] if meta_a and r["com_ArticleID"] == meta_a[0]["com_ArticleID"]])
    props = [r for r in t["tCOMd_Property"] if r["com_ClassID"] == cid]
    vals = {}
    pid_name = {r["com_PropertyID"]: r for r in props}
    for r in t["tCOMd_PropValue"]:
        if r["com_PropertyID"] in pid_name:
            vals.setdefault(pid_name[r["com_PropertyID"]]["com_PropName"], []).append(r["com_PropValueFrom"])
    for r in props:
        print("  property", r["com_PropName"], "| label:", r.get("com_PropInfoPicPrefix"), "| width/digits:", [(k, r[k]) for k in r if "Width" in k or "Digits" in k], "| values:", vals.get(r["com_PropName"]))
    mx = max((len(v) for vs in vals.values() for v in vs), default=0); print("max base-code length:", mx)
    meta_scheme = [r for r in t["tCOMd_CodeScheme"] if r["com_CodeSchemeName"] == METADATA_CODE]
    print("metadata CodeScheme rows:", len(meta_scheme), "| body:", meta_scheme[0]["com_CodeSchemeBody"] if meta_scheme else None)
    ord_arts = {r["com_ArticleCode"] for r in t["tCOMd_Article"] if r["com_ArticleCode"] != METADATA_CODE}
    print("ordinary article codes:", len(ord_arts))

    again = svc.export_to_session(snapshot, session, sel)
    final = snap(db, mdb)
    print("REPEAT EXPORT ok=%s | tables changed by repeat:" % again.get("ok"), [t for t in TABLES if final[t] != after[t]])
    codes = [r["com_ArticleCode"] for r in db.read_tables(mdb, {"x": "SELECT com_ArticleCode FROM tCOMd_Article"})["x"]]
    print("duplicate Article codes:", sorted({c for c in codes if codes.count(c) > 1}))

if __name__ == "__main__":
    main(*sys.argv[1:4])
