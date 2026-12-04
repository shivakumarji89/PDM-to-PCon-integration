"""ODB Manufacturer / Package identity export (Product workflow)."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from services.odb_product_export_service import (
    FosMappingError, ODB_FILE, OdbProductExportService, T_ODB_MF, T_ODB_PKG, fos_he_for, fos_se_for,
    odb_path_for)
from services.product_mdb_export_service import ProductIdentity
from services.workflow_mdb_export_service import WorkflowMdbExportService

IDENT = ProductIdentity("hmx", "RATIODESKS", "ratiodesks", "Ratio Desks", "Ratio Desks")


class FakeOdb:
    def __init__(self, tables, ok=True):
        self.tables, self.ok, self.batches = copy.deepcopy(tables), ok, []

    def read_tables(self, _p, queries):
        return {n: copy.deepcopy(self.tables[q.split("[")[1].split("]")[0]]) for n, q in queries.items()}

    def execute_batch(self, _p, ops, transaction=False):
        self.batches.append((ops, transaction))
        if not self.ok:
            return SimpleNamespace(ok=False, first_error=lambda: "locked")
        for op in ops:
            self.tables[op["table"]].extend(copy.deepcopy(op["rows"]))
        return SimpleNamespace(ok=True, first_error=lambda: None)


def _pkg(pid, code, mf=7, label="X", he="HM", se="AL"):
    return {"geo_PackageID": pid, "geo_ManufacturerID": mf, "reg_ProgramCode": code,
            "reg_ProgramLabel": label, "geo_FOS_HE": he, "geo_FOS_SE": se}


def _tables(mfs=True, pkgs=None):
    return {T_ODB_MF: [{"geo_ManufacturerID": 7, "reg_ManufacturerCode": "hmx",
                        "reg_ManufacturerLabel": "Herman Miller"}] if mfs else [],
            T_ODB_PKG: pkgs if pkgs is not None else [_pkg(34, "atlas")]}


def _folder(tmp_path, with_odb=True):
    ocd = tmp_path / "pcr_data_com_ocd.mdb"
    ocd.write_bytes(b"")
    if with_odb:
        (tmp_path / ODB_FILE).write_bytes(b"")
    return ocd


def _run(tmp_path, fake, **kw):
    svc = OdbProductExportService(SimpleNamespace(mdb_service=fake))
    kw.setdefault("manufacturer_label", "Herman Miller")
    return svc.export(_folder(tmp_path), IDENT, **kw)


def test_odb_path_is_beside_ocd():
    assert odb_path_for(r"C:\r\Atlas\pcr_data_com_ocd.mdb").name == ODB_FILE


def test_missing_odb_file_reports_expected_path(tmp_path):
    fake = FakeOdb(_tables())
    svc = OdbProductExportService(SimpleNamespace(mdb_service=fake))
    out = svc.export(_folder(tmp_path, with_odb=False), IDENT, manufacturer_label="Herman Miller")
    assert not out["ok"] and str(tmp_path / ODB_FILE) in out["error"] and not fake.batches


def test_creates_package_with_own_ids_and_reuses_manufacturer(tmp_path):
    fake = FakeOdb(_tables())
    out = _run(tmp_path, fake)
    assert out["ok"] and out["verified"]
    assert (out["manufacturer"], out["package"]) == ("reused", "created")
    assert (out["manufacturer_id"], out["package_id"]) == (7, 35)       # ODB's own sequence
    row = fake.tables[T_ODB_PKG][-1]
    assert row["geo_ManufacturerID"] == 7 and row["geo_FOS_HE"] == "HM" and row["geo_FOS_SE"] == "RA"
    assert (row["reg_VersionMajor"], row["reg_VersionMinor"], row["reg_VersionBuild"]) == (1, 0, 0)
    assert fake.batches[0][1] is True and len(fake.tables[T_ODB_MF]) == 1


def test_creates_manufacturer_when_missing(tmp_path):
    fake = FakeOdb(_tables(mfs=False, pkgs=[]))
    out = _run(tmp_path, fake)
    assert out["ok"] and (out["manufacturer"], out["package"]) == ("created", "created")
    assert fake.tables[T_ODB_MF][0]["geo_ManufacturerID"] == 1
    assert fake.tables[T_ODB_PKG][0]["geo_ManufacturerID"] == 1


def test_repeat_export_writes_nothing_and_keeps_existing_fields(tmp_path):
    fake = FakeOdb(_tables(pkgs=[_pkg(9, "ratiodesks", label="Old label", se="ZZ")]))
    out = _run(tmp_path, fake)
    assert out["ok"] and (out["manufacturer"], out["package"]) == ("reused", "reused")
    assert out["package_id"] == 9 and not fake.batches
    assert fake.tables[T_ODB_PKG][0]["reg_ProgramLabel"] == "Old label"
    assert any("Old label" in w for w in out["warnings"])


def test_fos_he_mapping():
    assert fos_he_for("hmx") == "HM" and fos_he_for(" KNO ") == "KN" and fos_he_for("Hmx") == "HM"


@pytest.mark.parametrize("code", ["", None, "   ", "acme", "knoll"])
def test_fos_he_missing_or_unsupported_manufacturer(code):
    with pytest.raises(FosMappingError):
        fos_he_for(code)


@pytest.mark.parametrize("name,expected", [
    ("Aeron", "AE"), ("Atlas", "AT"), ("Embody", "EM"), ("Caper", "CA"), ("Ratio Desks", "RA"),
    ("aeron", "AE"), ("aTLAS", "AT"), ("  _3Dalby", "DA"), ("Oe1 Tables", "OE")])
def test_fos_se_is_first_two_letters_uppercased(name, expected):
    assert fos_se_for(name) == expected


@pytest.mark.parametrize("name", ["", None, "  ", "A", "1_2", "-- 9 -- a"])
def test_fos_se_invalid_series_name(name):
    with pytest.raises(FosMappingError):
        fos_se_for(name)


def test_knoll_package_gets_kn_and_unsupported_manufacturer_writes_nothing(tmp_path):
    kno = ProductIdentity("kno", "ATLAS", "atlas2", "Atlas Two", "Atlas Two")
    fake = FakeOdb({T_ODB_MF: [{"geo_ManufacturerID": 3, "reg_ManufacturerCode": "kno",
                                "reg_ManufacturerLabel": "Knoll"}], T_ODB_PKG: []})
    svc = OdbProductExportService(SimpleNamespace(mdb_service=fake))
    out = svc.export(_folder(tmp_path), kno, manufacturer_label="Knoll")
    assert out["ok"] and fake.tables[T_ODB_PKG][0]["geo_FOS_HE"] == "KN"
    assert fake.tables[T_ODB_PKG][0]["geo_FOS_SE"] == "AT"

    acme = ProductIdentity("acme", "X", "xprog", "Xprog", "Xprog")
    fake = FakeOdb({T_ODB_MF: [], T_ODB_PKG: []})
    out = OdbProductExportService(SimpleNamespace(mdb_service=fake)).export(
        _folder(tmp_path), acme, manufacturer_label="Acme")
    assert not out["ok"] and "no geo_FOS_HE mapping" in out["error"] and not fake.batches


def test_invalid_series_name_writes_nothing_even_when_manufacturer_is_missing(tmp_path):
    bad = ProductIdentity("hmx", "X", "x1", "7", "7")
    fake = FakeOdb(_tables(mfs=False, pkgs=[]))
    out = OdbProductExportService(SimpleNamespace(mdb_service=fake)).export(
        _folder(tmp_path), bad, manufacturer_label="Herman Miller")
    assert not out["ok"] and "geo_FOS_SE" in out["error"] and not fake.batches
    assert fake.tables[T_ODB_MF] == []


def test_fos_values_are_not_inherited_from_existing_packages(tmp_path):
    fake = FakeOdb(_tables(pkgs=[_pkg(34, "atlas", he="ZZ", se="ZZ")]))
    out = _run(tmp_path, fake)
    row = fake.tables[T_ODB_PKG][-1]
    assert out["ok"] and (row["geo_FOS_HE"], row["geo_FOS_SE"]) == ("HM", "RA")


def test_second_export_after_creation_is_idempotent(tmp_path):
    fake = FakeOdb(_tables())
    assert _run(tmp_path, fake)["package"] == "created"
    again = _run(tmp_path, fake)
    assert again["ok"] and (again["manufacturer"], again["package"]) == ("reused", "reused")
    assert len(fake.batches) == 1 and len(fake.tables[T_ODB_PKG]) == 2


def test_package_owned_by_another_manufacturer_is_an_error(tmp_path):
    fake = FakeOdb(_tables(pkgs=[_pkg(9, "ratiodesks", mf=99)]))
    out = _run(tmp_path, fake)
    assert not out["ok"] and "belongs to manufacturer ID 99" in out["error"] and not fake.batches


def test_transaction_failure_is_reported(tmp_path):
    out = _run(tmp_path, FakeOdb(_tables(), ok=False))
    assert not out["ok"] and out["error"] == "locked"


def test_ocd_success_is_not_undone_when_odb_fails(tmp_path, monkeypatch):
    ocd = _folder(tmp_path, with_odb=False)
    exporter = SimpleNamespace(export=lambda *a, **k: {"ok": True, "inserted": 1},
                               bind_session=lambda *a, **k: "SESSION")
    state = {"state": {"exporter": exporter, "identity": IDENT},
             "prepared": {"mdb_path": str(ocd)},
             "plan": SimpleNamespace(manufacturer={"reg_ManufacturerLabel": "Herman Miller"})}
    # the ``plan`` sits beside ``state`` in prepare_product_export's result
    res = WorkflowMdbExportService(SimpleNamespace(mdb_service=FakeOdb(_tables()))).execute_product_export(
        SimpleNamespace(), None, state)
    assert res["outcome"]["ok"] and res["session"] == "SESSION"
    assert res["odb"]["ok"] is False and str(tmp_path / ODB_FILE) in res["odb"]["error"]
