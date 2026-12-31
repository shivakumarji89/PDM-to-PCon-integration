"""Product Workflow: per-field approval, supporting OfmlType rows, labels and session binding."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.mdb_export_session_service import ExportSessionError
from services.product_mdb_export_service import (
    ProductIdentity, ProductMdbExportService, ProductTargetError, T_GRP, T_OFML, T_PKG)
from tests.test_product_mdb_export_service import FakeMdb, IDENT, _pkg, _service, _tables


@pytest.fixture(autouse=True)
def _file(monkeypatch):
    monkeypatch.setattr("services.product_mdb_export_service.Path.is_file", lambda self: True)


def _existing_product_tables(with_ofml=False):
    tables = _tables()
    tables[T_GRP].append({"com_ComGroupID": 60, "com_ManufacturerID": 1, "com_ComGroupCode": "RATIODESKS",
                          "com_ComGroupLabel": "RATIODESKS"})
    tables[T_PKG].append(_pkg(246, "ratiodesks", 60, label="Old label"))
    if with_ofml:
        tables[T_OFML] += [
            {"com_OfmlTypeID": 516, "com_PackageID": 246, "com_OfmlTypeLabel": "ANY", "com_OfmlTypeMF": "ofml",
             "com_OfmlTypePK": "xoi", "com_OfmlTypeName": "xOiAnyArticle", "com_StatusInfoID": None},
            {"com_OfmlTypeID": 517, "com_PackageID": 246, "com_OfmlTypeLabel": "ODB", "com_OfmlTypeMF": "ofml",
             "com_OfmlTypePK": "oi", "com_OfmlTypeName": "OiOdbPlElement", "com_StatusInfoID": None}]
    return tables


def test_labels_follow_the_reference_convention():
    snap = SimpleNamespace(
        product=SimpleNamespace(range_name="Ratio Desks", name="n", code="RD"), generation_program="",
        generation_series="", export_manufacturer_override="", material_manufacturer_code="",
        material_package_code="")
    ident = ProductIdentity.from_snapshot(snap)
    assert (ident.manufacturer_code, ident.comgroup_code, ident.comgroup_label) == ("hmx", "RATIODESKS", "Ratio Desks")
    assert (ident.program_code, ident.program_label) == ("ratiodesks", "Ratio Desks")



def test_program_label_override_drives_program_code_and_name():
    snap = SimpleNamespace(
        product=SimpleNamespace(range_name="60-day Ratio", name="Desk", code="RD"),
        generation_program_label="Ratio Desk",
        generation_program="",
        generation_series="",
        export_manufacturer_override="",
        material_manufacturer_code="",
        material_package_code="",
    )
    identity = ProductIdentity.from_snapshot(snap)

    assert identity.program_label == "Ratio Desk"
    assert identity.program_code == "ratiodesk"
    assert identity.comgroup_label == "Ratio Desk"
    assert identity.comgroup_code == "RATIODESK"


def test_each_difference_is_approved_individually():
    mdb = FakeMdb(_existing_product_tables(with_ofml=True))
    svc = _service(mdb)
    out = svc.export("x.mdb", IDENT, approved_differences={(T_GRP, "RATIODESKS", "com_ComGroupLabel")})
    assert out["ok"] and out["fields_updated"] == 1 and out["pending_overwrite"] == 1
    assert mdb.tables[T_GRP][-1]["com_ComGroupLabel"] == "Ratio Desks"
    assert mdb.tables[T_PKG][-1]["reg_ProgramLabel"] == "Old label"          # not approved -> untouched
    out = svc.export("x.mdb", IDENT, approved_differences={(T_PKG, "other", "reg_ProgramLabel")})
    assert out["fields_updated"] == 0 and mdb.tables[T_PKG][-1]["reg_ProgramLabel"] == "Old label"


def test_missing_ofml_types_on_existing_package_need_confirmation_and_are_not_duplicated():
    mdb = FakeMdb(_existing_product_tables(with_ofml=False))
    svc = _service(mdb)
    plan = svc.preview("x.mdb", IDENT)
    assert plan.status[T_OFML] == "missing" and plan.summary()["supporting_missing"] == 2
    assert [r["com_OfmlTypeLabel"] for r in plan.supporting[0]["rows"]] == ["ANY", "ODB"]
    declined = svc.export("x.mdb", IDENT)
    assert declined["ok"] and declined["supporting_pending"] == 2 and mdb.batches == 0
    before_ids = [o["com_OfmlTypeID"] for o in mdb.tables[T_OFML]]
    ok = svc.export("x.mdb", IDENT, approve_supporting=True)
    assert ok["ok"] and ok["inserted"] == 2
    assert sorted(o["com_OfmlTypeLabel"] for o in mdb.tables[T_OFML] if o["com_PackageID"] == 246) == ["ANY", "ODB"]
    assert [o["com_OfmlTypeID"] for o in mdb.tables[T_OFML]][:len(before_ids)] == before_ids
    again = svc.export("x.mdb", IDENT, approve_supporting=True)
    assert again["ok"] and again["inserted"] == 0
    assert len([o for o in mdb.tables[T_OFML] if o["com_PackageID"] == 246]) == 2


def test_partial_ofml_package_gets_only_the_missing_label():
    tables = _existing_product_tables(with_ofml=True)
    tables[T_OFML] = [o for o in tables[T_OFML] if not (o["com_PackageID"] == 246 and o["com_OfmlTypeLabel"] == "ODB")]
    plan = _service(FakeMdb(tables)).preview("x.mdb", IDENT)
    assert [r["com_OfmlTypeLabel"] for r in plan.supporting[0]["rows"]] == ["ODB"]


class FakeSessions:
    def __init__(self, session=None):
        self.session, self.attached, self.saved, self.initialized = session, [], 0, []

    def get_active(self, _snapshot):
        return self.session

    def load(self, _snapshot):
        return self.session

    def discard(self, _snapshot):
        self.session = None

    def attach_existing(self, snapshot, mdb, template_kind="", sole_package_fallback=True):
        self.attached.append((str(mdb), sole_package_fallback))
        self.session = SimpleNamespace(mdb_path=str(mdb), package_id=246, comgroup_id=60, workflow_status={},
                                       program_code="ratiodesks", series_id="RATIODESKS", manufacturer_id="hmx")
        return self.session

    def initialize(self, snapshot, folder, template_path=None):
        self.initialized.append((str(folder), str(template_path)))
        self.session = SimpleNamespace(mdb_path=str(folder) + "/p.mdb", package_id=1, comgroup_id=1,
                                       workflow_status={}, program_code="", series_id="", manufacturer_id="hmx")
        return self.session

    def record_workflow(self, session, workflow, counts=None, status="exported"):
        session.workflow_status[workflow] = {"status": status, "counts": counts}

    def save(self, _session):
        self.saved += 1


def test_bind_session_attaches_by_program_code_and_comgroup_without_fallback():
    svc = _service(FakeMdb(_existing_product_tables()))
    sessions = FakeSessions()
    session = svc.bind_session(sessions, object(), "x.mdb", IDENT)
    assert sessions.attached == [("x.mdb", False)] and session.package_id == 246


def test_bind_session_rejects_near_miss_wrong_comgroup_and_unknown_manufacturer():
    svc = _service(FakeMdb(_existing_product_tables()))
    near = ProductIdentity("hmx", "RATIODESKS", "ratiodesk", "RATIODESKS", "Ratio Desks")
    with pytest.raises(ProductTargetError):
        svc.bind_session(FakeSessions(), object(), "x.mdb", near)
    wrong_line = ProductIdentity("hmx", "OTHER", "ratiodesks", "OTHER", "Ratio Desks")
    with pytest.raises(ProductTargetError, match="linked to product line"):
        svc.bind_session(FakeSessions(), object(), "x.mdb", wrong_line)
    wrong_mf = ProductIdentity("zzz", "RATIODESKS", "ratiodesks", "RATIODESKS", "Ratio Desks")
    with pytest.raises(ProductTargetError, match="manufacturer"):
        svc.bind_session(FakeSessions(), object(), "x.mdb", wrong_mf)


def test_bind_session_refreshes_existing_session_and_guards_rebinding():
    svc = _service(FakeMdb(_existing_product_tables()))
    stale = SimpleNamespace(mdb_path="x.mdb", package_id=1, comgroup_id=1, workflow_status={},
                            program_code="", series_id="", manufacturer_id="")
    sessions = FakeSessions(stale)
    out = svc.bind_session(sessions, object(), "x.mdb", IDENT)
    assert (out.package_id, out.comgroup_id, out.program_code, out.series_id) == (246, 60, "ratiodesks", "RATIODESKS")
    assert "product" in out.workflow_status and sessions.saved == 1
    busy = SimpleNamespace(mdb_path="x.mdb", package_id=1, comgroup_id=1, program_code="", series_id="",
                           manufacturer_id="", workflow_status={"articles": {}})
    with pytest.raises(ExportSessionError, match="cannot be rebound"):
        svc.bind_session(FakeSessions(busy), object(), "x.mdb", IDENT)
    other_file = SimpleNamespace(mdb_path="y.mdb", package_id=246, comgroup_id=60, workflow_status={})
    with pytest.raises(ExportSessionError, match="different MDB"):
        svc.bind_session(FakeSessions(other_file), object(), "x.mdb", IDENT)


def test_describe_and_prepare_target_sequence(tmp_path):
    svc = _service(FakeMdb(_tables()))
    mdb_file = tmp_path / "t.mdb"
    mdb_file.write_bytes(b"x")
    with pytest.raises(ProductTargetError, match="Open Repository"):
        svc.describe_target(object(), FakeSessions(), None)
    existing = svc.describe_target(object(), FakeSessions(), {"ocd_path": str(mdb_file)})
    assert existing["kind"] == "existing"
    assert svc.prepare_target(object(), FakeSessions(), existing)["created"] is False
    template = svc.describe_target(object(), FakeSessions(), {"ocd_path": str(mdb_file), "is_template": True})
    assert template["kind"] == "template"
    with pytest.raises(ProductTargetError, match="output folder"):
        svc.prepare_target(object(), FakeSessions(), template)
    sessions = FakeSessions()
    made = svc.prepare_target(object(), sessions, template, tmp_path / "out")
    assert made["kind"] == "session" and made["created"] and sessions.initialized
    # a stored session for the product's own file is reused
    live = FakeSessions(SimpleNamespace(mdb_path=str(mdb_file)))
    assert svc.describe_target(object(), live, {"ocd_path": str(mdb_file)})["kind"] == "session"


def test_selected_workspace_beats_a_stale_session_bound_to_another_mdb(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr("services.product_mdb_export_service.Path.is_file", lambda self: os.path.isfile(str(self)))
    """Ratio selected, but the product's stored session points at Ratio_Rebuild: Ratio must win."""
    svc = _service(FakeMdb(_existing_product_tables()))
    ratio = tmp_path / "Ratio" / "pcr_data_com_ocd.mdb"
    rebuild = tmp_path / "Ratio_Rebuild" / "pcr_data_com_ocd.mdb"
    for f in (ratio, rebuild):
        f.parent.mkdir()
        f.write_bytes(b"x")
    stale = SimpleNamespace(mdb_path=str(rebuild), package_id=1, comgroup_id=1, workflow_status={},
                            program_code="", series_id="", manufacturer_id="")
    sessions = FakeSessions(stale)
    target = svc.describe_target(object(), sessions, {"ocd_path": str(ratio), "name": "Ratio"})
    assert target["mdb_path"] == str(ratio) and target["kind"] == "existing" and target["rebind"]
    prepared = svc.prepare_target(object(), sessions, target)
    assert prepared["mdb_path"] == str(ratio)
    bound = svc.bind_session(sessions, object(), prepared["mdb_path"], IDENT, rebind=True)
    assert bound.mdb_path == str(ratio) and sessions.attached == [(str(ratio), False)]
    # another workspace resolves to its own MDB dynamically
    other = tmp_path / "Other" / "pcr_data_com_ocd.mdb"
    other.parent.mkdir()
    other.write_bytes(b"x")
    assert svc.describe_target(object(), sessions, {"ocd_path": str(other)})["mdb_path"] == str(other)
    # an unresolvable selection stops with an error rather than falling back to the session
    sessions.session = stale
    with pytest.raises(ProductTargetError, match="selected workspace MDB was not found"):
        svc.describe_target(object(), sessions, {"ocd_path": str(tmp_path / "Gone" / "x.mdb")})

def _usable_template_tables():
    return {
        "mf": [{"com_ManufacturerID": 7, "reg_ManufacturerCode": "hmx"}],
        "grp": [{"com_ComGroupID": 70, "com_ManufacturerID": 7, "com_ComGroupCode": "BASE"}],
        "pkg": [{
            "com_PackageID": 700, "com_ComGroupID": 70, "com_DistributionRegionID": 5,
            "reg_ProgramCode": "donor", "reg_ProgramLabel": "Donor",
            "com_DataValidFrom": "2020-01-01", "com_DataValidTo": "2099-12-31",
            "com_RelLanguageCode": "en", "com_ExportOAMVersion": "1",
            "com_ExportOCDVersion": "1", "com_ExportProgInfo": "1",
            "com_ExportEpdfProductdb": "1", "com_PlaceHolderOn": True,
            "com_NeedsAddPrices": False, "com_NeedSumOrder": False,
            "com_ArtSpecMode": "1", "com_MaterialMF": "hmx", "com_MaterialPK": "basics",
        }],
        "region": [{
            "com_DistributionRegionID": 5, "com_ManufacturerID": 7,
            "reg_DistributionRegionCode": "EURO", "reg_DistributionRegionLabel": "Europe",
            "com_TextCat1": "cat1", "com_TextUseCat2": "cat2",
            "sys_ISOLanguageCode": "en",
        }],
        "ofml": [{
            "com_OfmlTypeID": 900, "com_PackageID": 700, "com_OfmlTypeLabel": "ANY",
            "com_OfmlTypeMF": "ofml", "com_OfmlTypePK": "common",
            "com_OfmlTypeName": "xOiAnyArticle",
        }],
    }


def test_default_template_resolves_configured_manufacturer_template(tmp_path):
    from services.product_mdb_export_service import ProductMdbExportService

    root = tmp_path / "Herman Miller Templates"
    template_dir = root / "HMX_Default"
    template_dir.mkdir(parents=True)
    template = template_dir / "pcr_data_com_ocd.mdb"
    template.write_bytes(b"read-only template")

    class Mdb:
        def read_tables(self, path, _queries):
            assert str(path) == str(template)
            return _usable_template_tables()

    context = SimpleNamespace(
        config=SimpleNamespace(template_browser_roots={"Herman Miller": str(root)}),
        mdb_service=Mdb(),
    )
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Tables", range_name="Ratio Desks", name="Desk", code="RD"),
        generation_program="", generation_series="", export_manufacturer_override="",
        material_manufacturer_code="hmx", material_package_code="basics",
        generation_template="",
    )
    service = ProductMdbExportService(context)
    assert service.default_template(snapshot, None) == str(template)


def test_default_template_preserves_explicitly_selected_category_template_even_when_incomplete(tmp_path):
    from services.product_mdb_export_service import ProductMdbExportService

    root = tmp_path / "Herman Miller Templates"
    bad_dir = root / "Tables_Template"
    good_dir = root / "HMX_Default"
    bad_dir.mkdir(parents=True)
    good_dir.mkdir(parents=True)
    bad = bad_dir / "pcr_data_com_ocd.mdb"
    good = good_dir / "pcr_data_com_ocd.mdb"
    bad.write_bytes(b"category template")
    good.write_bytes(b"manufacturer template")

    class Mdb:
        def read_tables(self, path, _queries):
            tables = _usable_template_tables()
            if str(path) == str(bad):
                tables["pkg"] = []
                tables["ofml"] = []
            return tables

    context = SimpleNamespace(
        config=SimpleNamespace(template_browser_roots={"Herman Miller": str(root)}),
        mdb_service=Mdb(),
    )
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Tables", range_name="Ratio Desks", name="Desk", code="RD"),
        generation_program="", generation_series="", export_manufacturer_override="",
        material_manufacturer_code="hmx", material_package_code="basics",
        generation_template="",
    )
    service = ProductMdbExportService(context)
    assert service.default_template(snapshot, {"ocd_path": str(bad), "is_template": True}) == str(bad)
    assert service.donor_resolution.source == "selected Open Repository template"
    assert service.donor_resolution.package_id is None  # incomplete defaults are reported, not silently substituted


def test_default_template_does_not_choose_an_arbitrary_manufacturer_mdb(tmp_path):
    from services.product_mdb_export_service import ProductMdbExportService

    root = tmp_path / "Herman Miller Templates"
    for name in ("Template A", "Template B"):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "pcr_data_com_ocd.mdb").write_bytes(b"template")

    class Mdb:
        def read_tables(self, _path, _queries):
            return _usable_template_tables()

    context = SimpleNamespace(
        config=SimpleNamespace(template_browser_roots={"Herman Miller": str(root)}),
        mdb_service=Mdb(),
    )
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Tables", range_name="Ratio Desks", name="Desk", code="RD"),
        generation_program="", generation_series="", export_manufacturer_override="",
        material_manufacturer_code="hmx", material_package_code="basics",
        generation_template="",
    )
    service = ProductMdbExportService(context)
    selected = service.default_template(snapshot, None)
    assert selected not in {
        str(root / "Template A" / "pcr_data_com_ocd.mdb"),
        str(root / "Template B" / "pcr_data_com_ocd.mdb"),
    }



def test_product_insert_plan_uses_foreign_key_parent_before_child_order():
    inserts = [
        (T_OFML, [{"com_PackageID": 8}]),
        (T_PKG, [{"com_ComGroupID": 7}]),
        (T_GRP, [{"com_ManufacturerID": 6}]),
        ("tCOMd_Manufacturer", [{"com_ManufacturerID": 6}]),
    ]
    foreign_keys = [
        {"FK_TABLE_NAME": T_OFML, "PK_TABLE_NAME": T_PKG},
        {"FK_TABLE_NAME": T_PKG, "PK_TABLE_NAME": T_GRP},
        {"FK_TABLE_NAME": T_GRP, "PK_TABLE_NAME": "tCOMd_Manufacturer"},
    ]
    ordered = ProductMdbExportService._dependency_ordered_inserts(inserts, foreign_keys)
    assert [table for table, _ in ordered] == [
        "tCOMd_Manufacturer", T_GRP, T_PKG, T_OFML,
    ]


def test_product_insert_plan_rejects_foreign_key_cycles():
    inserts = [(T_GRP, [{}]), (T_PKG, [{}])]
    foreign_keys = [
        {"FK_TABLE_NAME": T_GRP, "PK_TABLE_NAME": T_PKG},
        {"FK_TABLE_NAME": T_PKG, "PK_TABLE_NAME": T_GRP},
    ]
    with pytest.raises(ValueError, match="dependency cycle"):
        ProductMdbExportService._dependency_ordered_inserts(inserts, foreign_keys)


def test_selected_generic_category_template_can_supply_package_defaults(tmp_path):
    from services.product_mdb_export_service import ProductMdbExportService

    template_dir = tmp_path / "Tables_Template"
    template_dir.mkdir()
    template = template_dir / "pcr_data_com_ocd.mdb"
    template.write_bytes(b"generic category template")
    tables = _usable_template_tables()
    tables["mf"][0]["reg_ManufacturerCode"] = "generic"

    class Mdb:
        def read_tables(self, path, _queries):
            return tables

        def read_table(self, _path, _sql):
            return []

    context = SimpleNamespace(
        config=SimpleNamespace(template_browser_roots={}),
        mdb_service=Mdb(),
    )
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Tables", range_name="Ratio Desks", name="Desk", code="RD"),
        generation_program="", generation_series="", export_manufacturer_override="",
        material_manufacturer_code="hmx", material_package_code="basics",
        generation_template="",
    )
    service = ProductMdbExportService(context)
    assert service.default_template(snapshot, {
        "ocd_path": str(template), "is_template": True,
    }) == str(template)


def test_selected_template_is_not_discarded_when_package_defaults_are_incomplete(tmp_path):
    from services.product_mdb_export_service import ProductMdbExportService

    root = tmp_path / "templates"
    selected_dir = root / "Tables_Template" / "nested"
    selected_dir.mkdir(parents=True)
    mdb = selected_dir / "pcr_data_com_ocd.mdb"
    mdb.write_bytes(b"partially populated template")
    context = SimpleNamespace(
        config=SimpleNamespace(template_browser_roots={"Herman Miller": str(root)}),
        mdb_service=SimpleNamespace(read_table=lambda *_args: []),
    )
    snapshot = SimpleNamespace(
        product=SimpleNamespace(category="Tables", range_name="Ratio Desks", name="Desk", code="RD"),
        generation_program="", generation_series="", export_manufacturer_override="",
        material_manufacturer_code="hmx", material_package_code="basics",
        generation_template="",
    )
    service = ProductMdbExportService(context)
    service._template_has_package_defaults = lambda *_args: False
    assert service.default_template(snapshot, {
        "ocd_path": str(mdb), "is_template": True,
    }) == str(mdb)
