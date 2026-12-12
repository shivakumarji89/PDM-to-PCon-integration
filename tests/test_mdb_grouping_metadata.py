"""Reserved __MK_METADATA__ Article/Class: planning, prototypes, idempotency, read-back."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import ocd_export_service as ocd
from services.mdb_grouping_metadata_export_service import (
    METADATA_CODE, TRANSFER_FILTER, MdbGroupingMetadataExportService as Svc,
)
from services.xocd_export_service import XocdExportService

PROTOS = {
    "tCOMd_Article": {"com_Dummy": 0}, "tCOMd_Class": {"com_Dummy": 0},
    "tCOMd_ArticleClass": {"com_Dummy": 0}, "tCOMd_CodeScheme": {"com_Dummy": 0},
    "tCOMd_Property": {"com_Dummy": 0}, "tCOMd_PropValue": {"com_Dummy": 0},
}
TABLE_PK = {"tCOMd_Article": "com_ArticleID", "tCOMd_Class": "com_ClassID",
            "tCOMd_ArticleClass": "com_ArticleClassID", "tCOMd_CodeScheme": "com_CodeSchemeID",
            "tCOMd_Property": "com_PropertyID", "tCOMd_PropValue": "com_ValueID"}


class FakeDb:
    """Applies the insert/update operations the planner emits to in-memory tables."""
    def __init__(self, template_rows=None):
        self.tables = {t: [] for t in PROTOS}
        self.template_rows = template_rows or {}
        self.read_paths = []

    def data(self):
        t = self.tables
        return {"articles": t["tCOMd_Article"], "classes": t["tCOMd_Class"],
                "article_classes": t["tCOMd_ArticleClass"], "schemes": t["tCOMd_CodeScheme"],
                "properties": t["tCOMd_Property"], "values": t["tCOMd_PropValue"]}

    def apply(self, ops):
        for op in ops:
            rows = self.tables[op["table"]]
            if op["op"] == "insert":
                rows.extend(dict(r) for r in op["rows"])
            else:
                pk, val = next(iter(op["where"].items()))
                for r in rows:
                    if r[pk] == val:
                        r.update(op["set"])

    def read_tables(self, path, queries):
        self.read_paths.append(str(path))
        if str(path) == "template.mdb":
            return {k: list(self.template_rows.get(k, [])) for k in queries}
        by = {"articles": "tCOMd_Article", "classes": "tCOMd_Class", "article_classes": "tCOMd_ArticleClass",
              "schemes": "tCOMd_CodeScheme", "properties": "tCOMd_Property", "values": "tCOMd_PropValue"}
        return {k: [dict(r) for r in self.tables[by[k]]] if k in by else list(self.template_rows.get(k, []))
                for k in queries}


def _svc(db):
    ctx = SimpleNamespace(mdb_service=db,
                          xocd_export_service=SimpleNamespace(_prop_ident=XocdExportService._prop_ident))
    return Svc(ctx)


def _snapshot(basis="range"):
    arts = [SimpleNamespace(id="1", product_id="p1"), SimpleNamespace(id="2", product_id="p2"),
            SimpleNamespace(id="3", product_id="p2")]
    return SimpleNamespace(
        articles=arts, product_range={"p1": "Range One", "p2": "Range Two"},
        class_group_names={}, article_sets=[], class_grouping_basis=basis,
        product=SimpleNamespace(category="Cat", name="N", range_name="R"))


ENTRIES = [("1", "BASE_A"), ("2", "BASE_B"), ("3", "BASE_C")]


def _session(protos=None, kind="seating"):
    return SimpleNamespace(prototypes=dict(PROTOS if protos is None else protos),
                           comgroup_id=7, template_kind=kind)


def _plan(svc, db, snapshot=None, session=None):
    return svc.build_plan(snapshot or _snapshot(), ENTRIES, 1, session or _session(), db.data())


def test_first_export_creates_reserved_records_and_groups():
    db = FakeDb(); svc = _svc(db)
    plan = _plan(svc, db)
    assert plan["counts"]["metadata_article_created"] == 1 and plan["counts"]["groups"] == 2
    db.apply(plan["operations"])
    article = db.tables["tCOMd_Article"][0]
    assert article["com_ArticleCode"] == METADATA_CODE and article["com_TransferFilterString"] == TRANSFER_FILTER
    assert article["com_CodeSchemeID"] == db.tables["tCOMd_CodeScheme"][0]["com_CodeSchemeID"]
    labels = {r["com_PropInfoPicPrefix"] for r in db.tables["tCOMd_Property"]}
    assert labels == {"Range One", "Range Two"}
    assert {r["com_PropValueFrom"] for r in db.tables["tCOMd_PropValue"]} == {"BASE_A", "BASE_B", "BASE_C"}
    assert svc.verify_readback("x.mdb", plan, 1) == []


def test_repeated_export_is_idempotent_and_additive():
    db = FakeDb(); svc = _svc(db)
    db.apply(_plan(svc, db)["operations"])
    before = {k: [dict(r) for r in v] for k, v in db.tables.items()}
    again = _plan(svc, db)
    assert again["operations"] == [] and again["counts"]["metadata_article_created"] == 0
    # a new Base Article only adds one value; nothing existing is deleted or changed
    plan = svc.build_plan(_snapshot(), ENTRIES + [("3", "BASE_D")], 1, _session(), db.data())
    db.apply(plan["operations"])
    assert plan["counts"]["values_inserted"] == 1
    assert all(r in db.tables[t] for t, rows in before.items() for r in rows)


def test_metadata_ignores_base_article_grouping_mode():
    db = FakeDb(); svc = _svc(db)
    range_groups = Svc._groups(_snapshot("range"), ENTRIES)
    base_groups = Svc._groups(_snapshot("base_article"), ENTRIES)
    assert range_groups == base_groups == {"Range One": ["BASE_A"], "Range Two": ["BASE_B", "BASE_C"]}
    first, second = _plan(svc, db, _snapshot("range")), _plan(svc, db, _snapshot("base_article"))
    assert first["operations"] == second["operations"]


def test_duplicate_reserved_records_are_rejected():
    db = FakeDb(); svc = _svc(db)
    db.apply(_plan(svc, db)["operations"])
    db.tables["tCOMd_Article"].append(dict(db.tables["tCOMd_Article"][0], com_ArticleID=99))
    with pytest.raises(ValueError, match="duplicated"):
        _plan(svc, db)


def test_conflicting_group_names_are_rejected():
    snap = _snapshot(); snap.product_range = {"p1": "Range One", "p2": "RANGE ONE"}
    with pytest.raises(ValueError, match="differ only by case"):
        Svc._groups(snap, ENTRIES)


def test_normalized_property_name_keeps_original_label():
    snap = _snapshot(); snap.product_range = {"p1": "My Range-1", "p2": "My Range-1"}
    db = FakeDb(); plan = _plan(_svc(db), db, snap)
    db.apply(plan["operations"])
    prop = db.tables["tCOMd_Property"][0]
    assert prop["com_PropInfoPicPrefix"] == "My Range-1"


# -- prototypes ---------------------------------------------------------------
def test_missing_prototypes_recovered_from_template_without_pk_or_tmp_columns(monkeypatch, tmp_path):
    tpl = tmp_path / "t.mdb"; tpl.write_text("x")
    monkeypatch.setattr(ocd, "_template_for_kind", lambda kind: tpl if kind == "seating" else None)
    donor = {t: {pk: 5, "sys_tmpX": 1, "com_NotNull": "d"} for t, pk in TABLE_PK.items()}
    db = FakeDb(template_rows={t: [donor[t]] for t in PROTOS})
    svc = _svc(db)
    session = _session(protos={"tCOMd_Article": PROTOS["tCOMd_Article"]})
    plan = _plan(svc, db, session=session)
    assert str(tpl) in db.read_paths
    rec = plan["recovered_prototypes"]
    assert set(rec) == set(PROTOS) - {"tCOMd_Article"}
    assert all(r == {"com_NotNull": "d"} for r in rec.values())
    # planning (preview) must not mutate the session; persisting is explicit
    assert "tCOMd_Class" not in session.prototypes
    assert Svc.persist_recovered_prototypes(session, plan) and "tCOMd_Class" in session.prototypes


def test_missing_template_gives_actionable_error_and_no_changes(monkeypatch):
    monkeypatch.setattr(ocd, "_template_for_kind", lambda kind: None)
    db = FakeDb(); session = _session(protos={})
    with pytest.raises(ValueError, match="original category template"):
        _plan(_svc(db), db, session=session)
    assert session.prototypes == {} and not any(db.tables.values())


def test_missing_donor_row_is_all_or_nothing(monkeypatch, tmp_path):
    tpl = tmp_path / "t.mdb"; tpl.write_text("x")
    monkeypatch.setattr(ocd, "_template_for_kind", lambda kind: tpl)
    db = FakeDb(template_rows={"tCOMd_Article": [{"com_ArticleID": 1, "com_X": 1}]})
    session = _session(protos={})
    with pytest.raises(ValueError, match="no donor row"):
        _plan(_svc(db), db, session=session)
    assert session.prototypes == {}


def test_verify_readback_detects_product_article_linked_to_metadata_class():
    db = FakeDb(); svc = _svc(db)
    plan = _plan(svc, db); db.apply(plan["operations"])
    db.tables["tCOMd_ArticleClass"].append(
        {"com_ArticleClassID": 50, "com_ArticleID": 123, "com_ClassID": plan["expected"]["class_id"]})
    assert any("product Article references" in p for p in svc.verify_readback("x.mdb", plan, 1))


def test_old_snapshot_without_grouping_metadata_loads():
    from models.snapshot import Snapshot
    from services.snapshot_serialization import snapshot_from_dict, snapshot_to_dict
    from models.product import Product
    data = snapshot_to_dict(Snapshot(product=Product(id="p", code="c", name="n")))
    data.pop("grouping_metadata", None)
    assert snapshot_from_dict(data).grouping_metadata == {}


def test_legacy_session_with_empty_prototypes_recovers_from_its_own_repository_mdb(monkeypatch, tmp_path):
    """Regression: a session attached while the tables were empty (template_kind is a repository
    name such as 'Ratio', not a template) recovers from the repository MDB it points at."""
    monkeypatch.setattr(ocd, "_template_for_kind", lambda kind: None)   # 'Ratio' resolves to nothing
    repo = tmp_path / "pcr_data_com_ocd.mdb"; repo.write_text("x")
    donor = {t: {pk: 9, "sys_tmpZ": 1, "com_NotNull": "d"} for t, pk in TABLE_PK.items()}

    class RepoDb(FakeDb):
        def read_tables(self, path, queries):
            self.read_paths.append(str(path))
            if str(path) == str(repo) and all(k in PROTOS for k in queries):
                self.queries = dict(queries)
                return {k: [dict(donor[k])] for k in queries}
            return super().read_tables(path, queries)

    db = RepoDb(); svc = _svc(db)
    session = _session(protos={}, kind="Ratio"); session.mdb_path = str(repo)
    plan = _plan(svc, db, session=session)
    assert set(plan["recovered_prototypes"]) == set(PROTOS)
    assert all(r == {"com_NotNull": "d"} for r in plan["recovered_prototypes"].values())
    assert session.prototypes == {}                                   # preview never mutates the session
    # donor rows must never be the reserved metadata structures themselves
    assert all(METADATA_CODE in q for t, q in db.queries.items()
               if t in ("tCOMd_Article", "tCOMd_Class", "tCOMd_CodeScheme", "tCOMd_ArticleClass",
                        "tCOMd_Property", "tCOMd_PropValue"))
    assert Svc.persist_recovered_prototypes(session, plan) and set(session.prototypes) == set(PROTOS)


def test_recovery_is_all_or_nothing_when_repository_lacks_a_donor(monkeypatch, tmp_path):
    monkeypatch.setattr(ocd, "_template_for_kind", lambda kind: None)
    repo = tmp_path / "r.mdb"; repo.write_text("x")

    class PartialDb(FakeDb):
        def read_tables(self, path, queries):
            if str(path) == str(repo):
                return {k: ([{"com_X": 1}] if k != "tCOMd_PropValue" else []) for k in queries}
            return super().read_tables(path, queries)

    db = PartialDb(); session = _session(protos={}, kind="Ratio"); session.mdb_path = str(repo)
    with pytest.raises(ValueError, match="no donor row for tCOMd_PropValue"):
        _plan(_svc(db), db, session=session)
    assert session.prototypes == {} and not any(db.tables.values())
