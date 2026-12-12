"""Product Workflow export: identity resolution, insert-once, approval-gated overwrite."""
from __future__ import annotations

import copy
import re
from types import SimpleNamespace

import pytest

from services.mdb_manufacturer import ManufacturerLookupError, select_package
from services.product_mdb_export_service import (
    ProductIdentity, ProductMdbExportService, T_GRP, T_MF, T_OFML, T_PKG, T_REGION)


class FakeMdb:
    """Minimal in-memory stand-in for the bridge: SELECT * / insert / update."""

    def __init__(self, tables):
        self.tables = copy.deepcopy(tables)
        self.batches = 0

    def read_tables(self, _path, queries):
        out = {}
        for name, sql in queries.items():
            # Full-table reads use "[Table]"; keyed lookups (manufacturer resolution) are plain
            # "FROM Table WHERE column = value" statements.
            table = re.search(r"FROM\s+\[?(\w+)\]?", sql).group(1)
            rows = copy.deepcopy(self.tables[table])
            where = re.search(r"WHERE\s+(\w+)\s*=\s*('(?:[^']|'')*'|-?\d+)", sql)
            if where:
                column, raw = where.groups()
                wanted = raw[1:-1].replace("''", "'") if raw.startswith("'") else int(raw)
                rows = [row for row in rows if row.get(column) == wanted]
            out[name] = rows
        return out

    def execute_batch(self, _path, ops, transaction=True):
        self.batches += 1
        for op in ops:
            if op["op"] == "insert":
                self.tables[op["table"]].extend(copy.deepcopy(op["rows"]))
            elif op["op"] == "update":
                for row in self.tables[op["table"]]:
                    if all(row.get(k) == v for k, v in op["where"].items()):
                        row.update(op["set"])
        return SimpleNamespace(ok=True, first_error=lambda: None)


def _pkg(pid, code, gid, label="x"):
    return {"com_PackageID": pid, "com_DistributionRegionID": 5, "reg_ProgramCode": code,
            "com_ComGroupID": gid, "reg_ProgramLabel": label, "reg_VersionMajor": 1, "reg_VersionMinor": 31,
            "reg_VersionBuild": 1, "reg_ReleaseDate": "/Date(1717698600000)/", "reg_ReleaseDescription": None,
            "com_DataValidFrom": "/Date(1578249000000)/", "com_DataValidTo": "/Date(253402194600000)/",
            "com_RelLanguageCode": "OCD_4", "com_ExportOAMVersion": "1.0.0",
            "com_ExportOCDVersion": "4.2.0", "com_ExportProgInfo": True,
            "com_ExportEpdfProductdb": True, "com_PlaceHolderOn": False,
            "com_NeedsAddPrices": True, "com_NeedSumOrder": True, "com_ArtSpecMode": 1,
            "com_StatusInfoID": None, "com_MaterialMF": "hmx", "com_MaterialPK": "basics"}


def _tables():
    return {
        T_MF: [{"com_ManufacturerID": 1, "reg_ManufacturerCode": "hmx",
                "reg_SalesManufacturerCode": "HM", "reg_ManufacturerLabel": "Herman Miller"}],
        T_REGION: [{
            "com_DistributionRegionID": 5, "com_ManufacturerID": 1,
            "reg_DistributionRegionCode": "ANY", "reg_DistributionRegionLabel": "Master data",
            "com_TextCat1": "1", "com_TextUseCat2": False, "sys_ISOLanguageCode": "en",
        }],
        T_GRP: [{"com_ComGroupID": 56, "com_ManufacturerID": 1, "com_ComGroupCode": "RATIO_REBUILD",
                 "com_ComGroupLabel": "Ratio Rebuild 2023"},
                {"com_ComGroupID": 57, "com_ManufacturerID": 1, "com_ComGroupCode": "OTHER",
                 "com_ComGroupLabel": "Other"}],
        T_PKG: [_pkg(242, "ratio_rebuild", 56), _pkg(243, "other", 57)],
        T_OFML: [{"com_OfmlTypeID": 508, "com_PackageID": 242, "com_OfmlTypeLabel": "ANY",
                  "com_OfmlTypeMF": "ofml", "com_OfmlTypePK": "xoi", "com_OfmlTypeName": "xOiAnyArticle",
                  "com_StatusInfoID": None},
                 {"com_OfmlTypeID": 509, "com_PackageID": 242, "com_OfmlTypeLabel": "ODB",
                  "com_OfmlTypeMF": "ofml", "com_OfmlTypePK": "oi", "com_OfmlTypeName": "OiOdbPlElement",
                  "com_StatusInfoID": None}],
    }


IDENT = ProductIdentity("hmx", "RATIODESKS", "ratiodesks", "Ratio Desks", "Ratio Desks")


def _service(mdb):
    return ProductMdbExportService(SimpleNamespace(mdb_service=mdb))


@pytest.fixture(autouse=True)
def _file(monkeypatch, tmp_path):
    monkeypatch.setattr("services.product_mdb_export_service.Path.is_file", lambda self: True)


def test_adds_product_to_multi_product_mdb_once_and_preserves_everything_else():
    mdb = FakeMdb(_tables())
    before = copy.deepcopy(mdb.tables)
    svc = _service(mdb)
    first = svc.export("x.mdb", IDENT)
    assert first["ok"] and first["verified"] and first["inserted"] == 4   # group, package, 2 ofml
    assert [g["com_ComGroupCode"] for g in mdb.tables[T_GRP]][-1] == "RATIODESKS"
    new_pkg = mdb.tables[T_PKG][-1]
    assert (new_pkg["com_PackageID"], new_pkg["com_ComGroupID"]) == (244, 58)
    assert (new_pkg["reg_VersionMajor"], new_pkg["reg_VersionMinor"], new_pkg["reg_VersionBuild"]) == (1, 0, 0)
    assert new_pkg["com_DistributionRegionID"] == 5 and new_pkg["com_RelLanguageCode"] == "OCD_4"
    assert new_pkg["com_DataValidFrom"].startswith("#20") and new_pkg["com_DataValidTo"] == "#9999-12-31 00:00:00#"
    assert [o["com_OfmlTypeID"] for o in mdb.tables[T_OFML][-2:]] == [510, 511]
    assert all(o["com_PackageID"] == 244 for o in mdb.tables[T_OFML][-2:])
    # every pre-existing row, in every table, is untouched
    for table, rows in before.items():
        assert mdb.tables[table][:len(rows)] == rows
    snapshot = copy.deepcopy(mdb.tables)
    second = svc.export("x.mdb", IDENT)            # repeat: nothing is created twice
    assert second["ok"] and second["inserted"] == 0 and second["updated"] == 0
    assert mdb.tables == snapshot and mdb.batches == 1


def test_existing_product_with_different_label_needs_approval():
    tables = _tables()
    tables[T_GRP].append({"com_ComGroupID": 60, "com_ManufacturerID": 1, "com_ComGroupCode": "RATIODESKS",
                          "com_ComGroupLabel": "RATIODESKS"})
    tables[T_PKG].append(_pkg(246, "ratiodesks", 60, label="Old label"))
    mdb = FakeMdb(tables)
    svc = _service(mdb)
    plan = svc.preview("x.mdb", IDENT)
    assert not plan.inserts and plan.pending_overwrite == 2
    fields = {(d["table"], d["field"]): (d["existing"], d["incoming"]) for d in plan.differences}
    assert fields[(T_GRP, "com_ComGroupLabel")] == ("RATIODESKS", "Ratio Desks")
    assert fields[(T_PKG, "reg_ProgramLabel")] == ("Old label", "Ratio Desks")
    declined = svc.export("x.mdb", IDENT)
    assert declined["ok"] and declined["updated"] == 0 and declined["pending_overwrite"] == 2
    assert mdb.batches == 0 and mdb.tables[T_PKG][-1]["reg_ProgramLabel"] == "Old label"
    approved = svc.export("x.mdb", IDENT, approve_overwrite=True)
    assert approved["ok"] and approved["updated"] == 2
    row = mdb.tables[T_PKG][-1]
    assert (row["com_PackageID"], row["reg_ProgramLabel"]) == (246, "Ratio Desks")
    assert len(mdb.tables[T_PKG]) == 3


def test_template_initialised_single_package_is_unchanged():
    tables = _tables()
    tables[T_GRP] = [{"com_ComGroupID": 1, "com_ManufacturerID": 1, "com_ComGroupCode": "RATIODESKS",
                      "com_ComGroupLabel": "Ratio Desks"}]
    tables[T_PKG] = [_pkg(7, "ratiodesks", 1, label="Ratio Desks")]
    plan = _service(FakeMdb(tables)).preview("x.mdb", IDENT)
    assert not plan.errors and not plan.inserts and not plan.updates
    assert plan.status[T_PKG] == "unchanged" and plan.mdb_only[T_PKG] == 0


def test_missing_manufacturer_is_an_error_and_writes_nothing():
    tables = _tables()
    tables[T_MF] = []
    mdb = FakeMdb(tables)
    result = _service(mdb).export("x.mdb", IDENT)
    assert not result["ok"] and "no template supplies it" in result["error"] and mdb.batches == 0


def test_no_donor_package_is_an_error():
    tables = _tables()
    tables[T_PKG] = []
    result = _service(FakeMdb(tables)).export("x.mdb", IDENT)
    assert not result["ok"] and "Missing: package defaults" in result["error"]


def test_empty_identity_is_rejected():
    bad = ProductIdentity("hmx", "", "ratiodesks", "x", "x")
    assert "Product Line is empty." in _service(FakeMdb(_tables())).preview("x.mdb", bad).errors


def test_select_package_by_identity_never_by_position():
    pk = [{"com_PackageID": 242, "reg_ProgramCode": "ratio_rebuild"},
          {"com_PackageID": 246, "reg_ProgramCode": "ratiodesks"}]
    assert select_package(pk, "RATIODESKS")["com_PackageID"] == 246
    with pytest.raises(ManufacturerLookupError):
        select_package(pk, None)                      # several packages, no identity
    with pytest.raises(ManufacturerLookupError):
        select_package(pk, "ratiodesk")               # near miss is not a match
    with pytest.raises(ManufacturerLookupError):
        select_package(pk, "ratiodesk", sole_package_fallback=True)
    assert select_package(pk[:1], "anything", sole_package_fallback=True)["com_PackageID"] == 242
    with pytest.raises(ManufacturerLookupError):
        select_package(pk[:1], "anything")
    assert select_package(pk[:1])["com_PackageID"] == 242


class PathMdb(FakeMdb):
    """Target + read-only template MDB, dispatched by path; any write to the template fails the test."""

    def __init__(self, target, template):
        super().__init__(target)
        self.template = copy.deepcopy(template)

    def read_tables(self, path, queries):
        src = self.template if str(path).endswith("template.mdb") else self.tables
        out = {}
        for name, sql in queries.items():
            out[name] = copy.deepcopy(src[sql.split("[")[1].split("]")[0]])
        return out

    def execute_batch(self, path, ops, transaction=True):
        assert not str(path).endswith("template.mdb"), "the template must never be written"
        assert str(path).endswith("target.mdb")
        return super().execute_batch(path, ops, transaction)


def _empty_target():
    return {T_MF: [], T_REGION: [], T_GRP: [], T_PKG: [], T_OFML: []}


def _direct(tmp_path, monkeypatch, target=None):
    monkeypatch.setattr("services.product_mdb_export_service.Path.is_file", lambda self: True)
    mdb = PathMdb(target or _empty_target(), _tables())
    svc = _service(mdb)
    svc.template_path = "template.mdb"
    return mdb, svc


def test_empty_target_creates_product_directly_from_template_defaults(tmp_path, monkeypatch):
    mdb, svc = _direct(tmp_path, monkeypatch)
    template_before = copy.deepcopy(mdb.template)
    plan = svc.preview("target.mdb", IDENT)
    assert not plan.errors and plan.defaults_from == "template.mdb"
    assert [t for t, _ in plan.inserts] == [T_MF, T_GRP, T_REGION, T_PKG, T_OFML]
    out = svc.export("target.mdb", IDENT)
    assert out["ok"] and out["verified"] and mdb.batches == 1
    mf, grp, pkg = mdb.tables[T_MF][0], mdb.tables[T_GRP][0], mdb.tables[T_PKG][0]
    assert mf["reg_ManufacturerCode"] == "hmx" and grp["com_ManufacturerID"] == mf["com_ManufacturerID"]
    assert grp["com_ComGroupCode"] == "RATIODESKS" and pkg["com_ComGroupID"] == grp["com_ComGroupID"]
    assert pkg["reg_ProgramCode"] == "ratiodesks" and pkg["com_DistributionRegionID"] == 1
    assert mdb.tables[T_REGION][0]["com_DistributionRegionID"] == 1
    assert mdb.tables[T_REGION][0]["com_ManufacturerID"] == mf["com_ManufacturerID"]
    assert mdb.tables[T_REGION][0]["com_ManufacturerID"] == 1
    types = mdb.tables[T_OFML]
    assert sorted(o["com_OfmlTypeLabel"] for o in types) == ["ANY", "ODB"]
    assert all(o["com_PackageID"] == pkg["com_PackageID"] for o in types)
    assert mdb.template == template_before                      # reference/template untouched
    # repeat: nothing is created twice
    after = copy.deepcopy(mdb.tables)
    again = svc.export("target.mdb", IDENT)
    assert again["ok"] and again["inserted"] == 0 and mdb.tables == after and mdb.batches == 1


def test_target_with_manufacturer_but_no_package_uses_template_defaults_and_keeps_ids(tmp_path, monkeypatch):
    target = _empty_target()
    target[T_MF] = [{"com_ManufacturerID": 9, "reg_ManufacturerCode": "hmx",
                       "reg_SalesManufacturerCode": "HM", "reg_ManufacturerLabel": "Herman Miller"}]
    target[T_REGION] = [{
        "com_DistributionRegionID": 5, "com_ManufacturerID": 9,
        "reg_DistributionRegionCode": "ANY", "reg_DistributionRegionLabel": "Master data",
        "com_TextCat1": "1", "com_TextUseCat2": False, "sys_ISOLanguageCode": "en",
    }]
    mdb, svc = _direct(tmp_path, monkeypatch, target)
    out = svc.export("target.mdb", IDENT)
    assert out["ok"] and mdb.tables[T_MF] == target[T_MF]
    assert mdb.tables[T_GRP][0]["com_ManufacturerID"] == 9
    assert T_REGION not in [t for t, _ in svc.preview("target.mdb", IDENT).inserts]


def test_no_template_and_no_donor_lists_exactly_what_is_missing(tmp_path, monkeypatch):
    mdb, svc = _direct(tmp_path, monkeypatch, {**_empty_target(), T_MF: [{"com_ManufacturerID": 1,
                                                                          "reg_ManufacturerCode": "hmx",
                                                                          "reg_SalesManufacturerCode": "HM",
                                                                          "reg_ManufacturerLabel": "Herman Miller"}]})
    svc.template_path = None
    out = svc.export("target.mdb", IDENT)
    assert not out["ok"] and "Missing: package defaults" in out["error"] and mdb.batches == 0


def test_populated_target_never_consults_the_template(tmp_path, monkeypatch):
    monkeypatch.setattr("services.product_mdb_export_service.Path.is_file", lambda self: True)
    mdb = PathMdb(_tables(), {})            # an empty template would blow up if it were read
    svc = _service(mdb)
    svc.template_path = "template.mdb"
    plan = svc.preview("target.mdb", IDENT)
    assert not plan.errors and plan.defaults_from == ""
    assert [t for t, _ in plan.inserts] == [T_GRP, T_PKG, T_OFML]


# -- coordinator contract (WorkflowMdbExportService -> export_to_session) -------------

class _Sessions:
    def __init__(self):
        self.recorded, self.saved = [], 0

    def record_workflow(self, _session, workflow, counts):
        self.recorded.append((workflow, counts))

    def save(self, _session):
        self.saved += 1


def _bound_service(mdb, sessions):
    return ProductMdbExportService(SimpleNamespace(mdb_service=mdb, mdb_export_session_service=sessions))


def _snapshot(label="Ratio Rebuild", manufacturer=""):
    # Product Line and Program Code both derive from the one Program Label (7a948e08):
    # "Ratio Rebuild" -> program "ratiorebuild", product line "RATIOREBUILD".
    product = SimpleNamespace(range_name="Ratio Rebuild", name="Ratio Rebuild", code="X")
    return SimpleNamespace(
        product=product, generation_program_label=label,
        export_manufacturer_override=manufacturer, material_manufacturer_code="hmx",
        material_package_code="basics")


def _session(package_id=242, comgroup_id=56):
    return SimpleNamespace(mdb_path="x.mdb", package_id=package_id, comgroup_id=comgroup_id)


def test_coordinator_preview_is_read_only_and_matches_session_rows_by_id():
    mdb, sessions = FakeMdb(_tables()), _Sessions()
    out = _bound_service(mdb, sessions).export_to_session(_snapshot(), _session(), dry_run=True)
    assert out["ok"] and out["dry_run"] and mdb.batches == 0
    # The group label differs ("Ratio Rebuild 2023" vs the code): reported, not written.
    assert out["counts"][T_GRP] == {"insert": 0, "update": 1, "unchanged": 0}
    assert out["counts"][T_PKG]["insert"] == 0 and out["conflicts"] >= 1
    assert sessions.recorded == []


def test_coordinator_export_needs_overwrite_for_differences_and_never_inserts():
    mdb, sessions = FakeMdb(_tables()), _Sessions()
    svc = _bound_service(mdb, sessions)
    held = svc.export_to_session(_snapshot(), _session())
    assert held["ok"] and held["updated"] == 0 and held["pending_overwrite"] > 0
    assert mdb.batches == 0 and sessions.recorded == []          # nothing approved, nothing recorded
    done = svc.export_to_session(_snapshot(), _session(), overwrite_existing=True)
    assert done["ok"] and done["inserted"] == 0 and done["pending_overwrite"] == 0
    assert mdb.tables[T_GRP][0]["com_ComGroupLabel"] == "Ratio Rebuild"
    assert mdb.tables[T_GRP][1]["com_ComGroupLabel"] == "Other"      # other product line untouched
    assert len(mdb.tables[T_PKG]) == 2 and len(mdb.tables[T_GRP]) == 2
    assert sessions.recorded[0][0] == "product" and sessions.saved == 1
    again = svc.export_to_session(_snapshot(), _session(), overwrite_existing=True)
    assert again["ok"] and again["updated"] == 0 and mdb.batches == 1   # repeat writes nothing


def test_coordinator_renames_the_session_package_by_id_not_by_code():
    mdb, sessions = FakeMdb(_tables()), _Sessions()
    out = _bound_service(mdb, sessions).export_to_session(
        _snapshot(label="Renamed"), _session(), overwrite_existing=True)
    assert out["ok"] and out["inserted"] == 0
    assert mdb.tables[T_PKG][0]["reg_ProgramCode"] == "renamed" and mdb.tables[T_PKG][0]["com_PackageID"] == 242
    assert mdb.tables[T_GRP][0]["com_ComGroupCode"] == "RENAMED"
    assert len(mdb.tables[T_PKG]) == 2


def test_coordinator_reports_missing_session_rows_without_writing():
    mdb, sessions = FakeMdb(_tables()), _Sessions()
    out = _bound_service(mdb, sessions).export_to_session(_snapshot(), _session(package_id=999))
    assert not out["ok"] and "999" in out["error"] and mdb.batches == 0
    assert not _bound_service(mdb, sessions).export_to_session(None, _session())["ok"]


def test_workflow_coordinator_routes_product_to_this_exporter():
    from services.workflow_mdb_export_service import WorkflowMdbExportService
    assert isinstance(WorkflowMdbExportService(SimpleNamespace())._service("product"), ProductMdbExportService)


def test_external_donor_region_is_remapped_to_target_manufacturer_and_new_id(tmp_path, monkeypatch):
    target = _empty_target()
    target[T_MF] = [{"com_ManufacturerID": 9, "reg_ManufacturerCode": "hmx",
                     "reg_SalesManufacturerCode": "HM", "reg_ManufacturerLabel": "Herman Miller"}]
    target[T_REGION] = [{
        "com_DistributionRegionID": 5, "com_ManufacturerID": 9,
        "reg_DistributionRegionCode": "EURO", "reg_DistributionRegionLabel": "Europe",
        "com_TextCat1": "1", "com_TextUseCat2": False, "sys_ISOLanguageCode": "en",
    }]
    mdb, svc = _direct(tmp_path, monkeypatch, target)
    plan = svc.preview("target.mdb", IDENT)
    assert not plan.errors
    assert [table for table, _ in plan.inserts] == [T_GRP, T_REGION, T_PKG, T_OFML]
    region_row = next(rows[0] for table, rows in plan.inserts if table == T_REGION)
    package_row = next(rows[0] for table, rows in plan.inserts if table == T_PKG)
    assert region_row["com_DistributionRegionID"] == 6
    assert region_row["com_ManufacturerID"] == 9
    assert region_row["reg_DistributionRegionCode"] == "ANY"
    assert package_row["com_DistributionRegionID"] == 6


def test_material_defaults_are_copied_from_manufacturer_donor_when_not_explicit(tmp_path, monkeypatch):
    template = _tables()
    template[T_MF] = [{"com_ManufacturerID": 1, "reg_ManufacturerCode": "kno",
                       "reg_SalesManufacturerCode": "KNO",
                       "reg_ManufacturerLabel": "Knoll International Spa"}]
    template[T_GRP][0]["com_ManufacturerID"] = 1
    template[T_PKG][0]["com_MaterialMF"] = "kno"
    template[T_PKG][0]["com_MaterialPK"] = "os_basics"
    monkeypatch.setattr("services.product_mdb_export_service.Path.is_file", lambda self: True)
    mdb = PathMdb(_empty_target(), template)
    svc = _service(mdb)
    svc.template_path = "template.mdb"
    knoll_identity = ProductIdentity("kno", "RANGE", "os_range", "Range", "OS Range")
    plan = svc.preview("target.mdb", knoll_identity)
    assert not plan.errors
    package_row = next(rows[0] for table, rows in plan.inserts if table == T_PKG)
    assert package_row["com_MaterialMF"] == "kno"
    assert package_row["com_MaterialPK"] == "os_basics"


def test_snapshot_legacy_material_defaults_are_not_treated_as_user_overrides():
    identity = ProductIdentity.from_snapshot(_snapshot(manufacturer="kno"))
    assert identity.material_mf == "kno"
    assert identity.material_pk == "os_basics"
    assert identity.material_explicit is False


def test_snapshot_identity_uses_editable_labels_and_knoll_material_defaults():
    snapshot = _snapshot(manufacturer="kno")
    snapshot.generation_series_label = "Knoll Range"
    snapshot.generation_program_label = "Knoll Collection"
    identity = ProductIdentity.from_snapshot(snapshot)
    # Product Line and Program both derive from the single Program Label (7a948e08); a separate
    # series label no longer feeds the identity.
    assert identity.comgroup_label == "Knoll Collection"
    assert identity.program_label == "Knoll Collection"
    assert identity.material_mf == "kno"
    assert identity.material_pk == "os_basics"
