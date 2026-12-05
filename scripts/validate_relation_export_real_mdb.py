"""Dependency-relation export against a COPY of a real OCD MDB (real ACE bridge, real
RelationMdbExportService). The snapshot dependency data is synthetic; the MDB, its driver and the
export writer are real. The source MDB is never touched. Usage:

    python scripts/validate_relation_export_real_mdb.py <source.mdb> <workdir> [report.json]
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.application_context import ApplicationContext  # noqa: E402
from models.mdb_export_session import MdbExportSession  # noqa: E402
from models.option import Option  # noqa: E402
from models.option_value import OptionValue  # noqa: E402
from models.property import Property  # noqa: E402
from models.property_value import PropertyValue  # noqa: E402
from models.snapshot import Snapshot  # noqa: E402
from services import relation_mdb_export_service as module  # noqa: E402
from services.engineering.engineering_relation_service import EngineeringRelationService  # noqa: E402
from services.relation_mdb_export_service import RelationMdbExportService  # noqa: E402
from services.xocd_export_service import XocdExportService  # noqa: E402

REL_TABLES = ("tCOMd_RelObj", "tCOMd_Relation", "tCOMd_RelObjRel")
KEY = {"tCOMd_RelObj": "com_RelObjID", "tCOMd_Relation": "com_RelationID",
       "tCOMd_RelObjRel": "com_RelObjRelID"}


def _rows(db, mdb, table):
    return db.read_tables(mdb, {"t": f"SELECT * FROM [{table}]"})["t"]


def table_hashes(db, mdb, tables):
    """(row count, content hash) of every table, read in one bridge call."""
    data = db.read_tables(mdb, {t: f"SELECT * FROM [{t}]" for t in tables})
    out = {}
    for t in tables:
        rows = data[t]
        blob = json.dumps(sorted(json.dumps(r, sort_keys=True, default=str) for r in rows))
        out[t] = (len(rows), hashlib.sha256(blob.encode()).hexdigest()[:16])
    return out


def main(src, workdir, report_path=None):
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    mdb = work / "relation_export_copy.mdb"
    shutil.copy2(src, mdb)
    ctx = ApplicationContext()
    db = ctx.mdb_service
    assert db.is_available(), "ACE bridge unavailable"
    report = {"source": str(src), "copy": str(mdb), "findings": []}

    package_id = db.read_tables(mdb, {"p": "SELECT com_PackageID FROM tCOMd_Package"})["p"][0]["com_PackageID"]
    art = db.read_tables(mdb, {"a": "SELECT com_ArticleID, com_ArticleCode FROM tCOMd_Article "
                                    f"WHERE com_PackageID = {package_id}"})["a"][0]
    code = str(art["com_ArticleCode"])
    all_tables = sorted(r["TABLE_NAME"] for r in db.read_schema(mdb)["tables"]
                        if r["TABLE_TYPE"] == "TABLE" and not r["TABLE_NAME"].startswith("MSys"))
    report["tables_compared"] = len(all_tables)
    assert "tCOMd_RelObj" in all_tables
    before = table_hashes(db, mdb, all_tables)
    before_rows = {t: _rows(db, mdb, t) for t in REL_TABLES}
    before_other = {t: _rows(db, mdb, t) for t in ("tCOMd_Property", "tCOMd_PropValue", "tCOMd_Article",
                                                   "tCOMd_ArticleClass")}
    report["article"] = code

    # Synthetic dependency data bound to REAL MDB rows: attribute `Application` of class
    # LS_ATTR_FRAMELESS drives option `TrimFinish` of LS_OPT_FRAMELESS (none of those rows carries
    # a relation object yet). Only the dependency edges themselves are synthetic.
    attr_cls, opt_cls = "LS_ATTR_FRAMELESS", "LS_OPT_FRAMELESS"
    leg = Property(id="app", name="Application", display_order=1, values=[
        PropertyValue(id=f"app:{c}", property_id="app", value=c, code=c) for c in ("P", "S", "U")])
    top = Option(id="trim", name="TrimFinish", display_order=1, values=[
        OptionValue(id=f"trim:{c}", option_id="trim", value=c, code=c) for c in ("91", "X1", "G1", "MS")])
    snap = Snapshot(properties=[leg], options=[top],
                    property_values=list(leg.values), option_values=list(top.values),
                    attribute_option_dependencies={"app:P": ["trim:91", "trim:X1"]})
    snap.product = SimpleNamespace(id="p1", code=code, name=code)

    class _Cls:
        @staticmethod
        def resolve_config_codes(_s):
            return {}

    generated = [r for r in EngineeringRelationService(
        SimpleNamespace(engineering_class_service=_Cls())).build_relation_objects(snap)
        if r.name.startswith("B_")]
    report["generated"] = [{"name": r.name, "relation_name": r.relation_name, "type": r.type_code,
                            "domain": r.domain, "order": r.order, "body": r.body,
                            "value_ids": r.value_ids} for r in generated]
    for r in generated:
        assert not any(o["com_RelObjName"] == r.name for o in before_rows["tCOMd_RelObj"]), r.name

    protos = {}
    for t in REL_TABLES:
        row = dict(db.read_tables(mdb, {"p": f"SELECT TOP 1 * FROM [{t}]"})["p"][0])
        row.pop(KEY[t], None)
        protos[t] = {k: v for k, v in row.items() if not str(k).startswith("sys_tmp")}
    session = MdbExportSession(product_key="id:p1", mdb_path=str(mdb), package_id=package_id,
                               attached_existing=True, prototypes=protos,
                               article_map={code: {"mdb_id": art["com_ArticleID"]}})
    classes = [SimpleNamespace(name=attr_cls, properties=[SimpleNamespace(property_id="app")]),
               SimpleNamespace(name=opt_cls, properties=[SimpleNamespace(property_id="trim")])]
    sessions = SimpleNamespace(
        product_key=lambda _s: "id:p1", save=lambda _s: None,
        record_workflow=lambda cur, wf, counts: cur.workflow_status.update({wf: counts}))
    context = SimpleNamespace(
        mdb_service=db, mdb_export_session_service=sessions,
        xocd_export_service=SimpleNamespace(
            base_code_entries=lambda _s: [("a1", code)], _prop_ident=XocdExportService._prop_ident,
            _value_code_map=lambda _s: {v.id: v.code for v in leg.values + top.values}),
        engineering_class_service=SimpleNamespace(get_classes=lambda _s: classes),
        engineering_relation_service=SimpleNamespace(ensure_relation_objects=lambda _s: generated))
    module.build_class_creation_scope = lambda _s, _sel: SimpleNamespace(
        property_ids=["app"], option_ids=["trim"],
        property_value_ids={"app": [v.id for v in leg.values]},
        option_value_ids={"trim": [v.id for v in top.values]})
    module.classes_for_article = lambda *_a, **_k: classes
    service = RelationMdbExportService(context)

    preview = service.export_to_session(snap, session, {"a1"}, dry_run=True)
    report["dry_run"] = {k: preview.get(k) for k in ("ok", "error", "counts", "warnings")}
    assert preview.get("ok"), preview
    mid = table_hashes(db, mdb, all_tables)
    report["dry_run_changed_tables"] = [t for t in all_tables if mid[t] != before[t]]

    result = service.export_to_session(snap, session, {"a1"})
    report["export"] = {k: result.get(k) for k in ("ok", "error", "counts", "warnings")}
    assert result.get("ok"), result

    after = table_hashes(db, mdb, all_tables)
    changed = [t for t in all_tables if after[t] != before[t]]
    report["changed_tables"] = changed
    report["row_counts"] = {t: [before[t][0], after[t][0]] for t in changed}
    after_rows = {t: _rows(db, mdb, t) for t in REL_TABLES}
    for t in REL_TABLES:
        old = {str(r[KEY[t]]): r for r in before_rows[t]}
        new = {str(r[KEY[t]]): r for r in after_rows[t]}
        report["findings"].append({
            "table": t, "existing_rows_unchanged": all(new.get(k) == v for k, v in old.items()),
            "added": len(set(new) - set(old)), "removed": len(set(old) - set(new))})
    names = {g.name for g in generated}
    rel_names = {g.relation_name for g in generated}
    ids_o = {r["com_RelObjID"]: r["com_RelObjName"] for r in after_rows["tCOMd_RelObj"]
             if r["com_RelObjName"] in names}
    ids_r = {r["com_RelationID"]: (r["com_RelationName"], r["com_RelationBody"])
             for r in after_rows["tCOMd_Relation"] if r["com_RelationName"] in rel_names}
    stored = [{"object": ids_o[l["com_RelObjID"]], "relation": ids_r[l["com_RelationID"]][0],
               "body": ids_r[l["com_RelationID"]][1], "type": l["com_RelObjTypeCode"],
               "domain": l["com_RelObjDomainCode"], "order": l["com_RelationOrder"]}
              for l in after_rows["tCOMd_RelObjRel"]
              if l["com_RelObjID"] in ids_o and l["com_RelationID"] in ids_r]
    report["stored"] = stored
    got = {s["object"]: (s["relation"], s["body"], str(s["type"]), str(s["domain"]), int(s["order"]))
           for s in stored}
    report["stored_matches_generated"] = {
        g.name: got.get(g.name) == (g.relation_name, g.body, str(g.type_code), str(g.domain), int(g.order))
        for g in generated}

    again = service.export_to_session(snap, session, {"a1"})
    report["second_run"] = {k: again.get(k) for k in ("ok", "error", "counts")}
    final = table_hashes(db, mdb, all_tables)
    report["second_run_changed_tables"] = [t for t in all_tables if final[t] != after[t]]
    # Row-level: in every other changed table only com_RelObjID of the expected rows may differ.
    other = {}
    for t in changed:
        if t in REL_TABLES:
            continue
        pk = {"tCOMd_Property": "com_PropertyID", "tCOMd_PropValue": "com_ValueID",
              "tCOMd_Article": "com_ArticleID", "tCOMd_ArticleClass": "com_ArticleClassID"}.get(t)
        old = {str(r[pk]): r for r in before_other[t]}
        new = {str(r[pk]): r for r in _rows(db, mdb, t)}
        diffs = {k: sorted(c for c in new[k] if new[k][c] != old[k].get(c)) for k in new
                 if k in old and new[k] != old[k]}
        other[t] = {"rows_changed": len(diffs), "columns_changed": sorted({c for v in diffs.values() for c in v}),
                    "rows_added": len(set(new) - set(old)), "rows_removed": len(set(old) - set(new))}
    report["other_tables_row_diff"] = other
    report["only_relation_tables_changed"] = set(changed) <= set(REL_TABLES) | {"tCOMd_Property", "tCOMd_PropValue"}
    out = json.dumps(report, indent=2, default=str)
    if report_path:
        Path(report_path).write_text(out, encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main(*sys.argv[1:4])
