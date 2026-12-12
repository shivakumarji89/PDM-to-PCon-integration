"""Live Class Creation (+Relation) check: real ratio.mkproj against a COPY of the real Ratio MDB.
Usage: python scripts/live_ratio_class_check.py <project> <source.mdb> <workdir> [apply]
"""
from __future__ import annotations
import hashlib, json, shutil, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core.application_context import ApplicationContext  # noqa: E402

T = ["tCOMd_Class","tCOMd_ArticleClass","tCOMd_Property","tCOMd_PropValue","tCOMd_Text","tCOMd_CodeScheme","tCOMd_RelObj","tCOMd_Relation","tCOMd_RelObjRel"]
def snap(db, mdb):
    d = db.read_tables(mdb, {t: f"SELECT * FROM [{t}]" for t in T})
    return {t: (len(r), hashlib.sha256(json.dumps(sorted(json.dumps(x, sort_keys=True, default=str) for x in r)).encode()).hexdigest()[:10]) for t, r in d.items()}

def main(project, source, workdir):
    work = Path(workdir); work.mkdir(parents=True, exist_ok=True)
    mdb = work / "ratio_copy.mdb"; shutil.copy2(source, mdb)
    ctx = ApplicationContext(); db = ctx.mdb_service
    ctx.mdb_export_session_service.store_dir = work / "sessions"
    ctx.project_service.load_project(project)
    snapshot = ctx.active_snapshot; sessions = ctx.mdb_export_session_service
    session = sessions.load(snapshot); session.mdb_path = str(mdb); sessions.save(session)
    sel = set(snapshot.workflow_state.get("articles", {}).get("export_selected_article_ids", []))
    before = snap(db, mdb)
    wf = ctx.workflow_mdb_export_service
    for name in ("class_creation", "properties_values", "text", "relations"):
        for dry in (True, False):
            try:
                r = wf.export(snapshot, session, name, selected_article_ids=sel, dry_run=dry)
            except Exception:
                import traceback; traceback.print_exc(); r = {"ok": False, "error": "exception"}
            print(f"{name} dry_run={dry} ok={r.get('ok')} error={str(r.get('error'))[:900]}")
            print("   summary:", {k: v for k, v in r.items() if k in ("counts","inserted","updated","skipped","warnings","relation_objects","conflicts")})
            if not r.get("ok"): break
        else:
            continue
        break
    after = snap(db, mdb)
    print("changed:", {t: (before[t][0], after[t][0]) for t in T if before[t] != after[t]})
    rel = db.read_tables(mdb, {"o": "SELECT * FROM tCOMd_RelObj", "l": "SELECT * FROM tCOMd_RelObjRel", "v": "SELECT com_ValueID, com_RelObjID FROM tCOMd_PropValue WHERE com_RelObjID IS NOT NULL"})
    print("RelObj rows:", len(rel["o"]), "RelObjRel rows:", len(rel["l"]), "bound values:", len(rel["v"]))
    names = {r["com_RelObjID"]: r["com_RelObjName"] for r in rel["o"]}
    from collections import Counter
    c = Counter(names[r["com_RelObjID"]] for r in rel["l"]); print("multi-entry objects:", {k: v for k, v in c.items() if v > 1})
    print("value 1955 ->", [names.get(r["com_RelObjID"]) for r in rel["v"] if r["com_ValueID"] == 1955])

if __name__ == "__main__":
    main(*sys.argv[1:4])
