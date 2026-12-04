"""Product Workflow: ODB (``pcr_data_geo_odb.mdb``) Manufacturer and Package identity export.

Companion of :class:`services.product_mdb_export_service.ProductMdbExportService`: the same
:class:`ProductIdentity` is written to the geometry database that lives next to the OCD MDB.

* ``tGEOd_Manufacturer``  matched by ``reg_ManufacturerCode`` (unique index ``Plausi``); created when absent.
* ``tGEOd_Package``       matched by ``reg_ProgramCode`` (unique index ``Plausi``); created when absent.

Rules (verified against the real Atlas / Civic Tables / Seating ODB MDBs):

* IDs are this database's own (``geo_ManufacturerID`` / ``geo_PackageID``); they are never copied
  from the OCD and new ones are MAX+1. A repeated export finds the rows by key and writes nothing.
* Existing rows are reused untouched; a differing label / manufacturer is only reported as a warning.
* New Package: version and label come from the Product identity, ``reg_ReleaseDate`` is today, every
  other column keeps its Access default. ``geo_FOS_HE`` / ``geo_FOS_SE`` are NOT NULL without default and
  are derived from the identity (agreed rules, see :func:`fos_he_for` / :func:`fos_se_for`):

  * ``geo_FOS_HE`` from the manufacturer code via :data:`FOS_HE_BY_MANUFACTURER` (hmx -> HM, kno -> KN);
  * ``geo_FOS_SE`` = the first two letters of the series (program) name, upper case.

  They are only needed - and only validated - when a Package has to be created. An unsupported
  manufacturer or an unusable series name stops the export before anything is written.
* No geometry table (``tGEOd_Object`` ...) is read or written.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from services.base_service import BaseService

ODB_FILE = "pcr_data_geo_odb.mdb"
T_ODB_MF, T_ODB_PKG = "tGEOd_Manufacturer", "tGEOd_Package"

#: ``geo_FOS_HE`` per OCD manufacturer code (lower case). Extend here to support another manufacturer.
FOS_HE_BY_MANUFACTURER: dict[str, str] = {"hmx": "HM", "kno": "KN"}


class FosMappingError(ValueError):
    """The FOS values of a new ODB Package cannot be derived from the Product identity."""


def fos_he_for(manufacturer_code: str) -> str:
    code = str(manufacturer_code or "").strip().casefold()
    if not code:
        raise FosMappingError("Manufacturer code is missing; geo_FOS_HE cannot be derived.")
    try:
        return FOS_HE_BY_MANUFACTURER[code]
    except KeyError:
        raise FosMappingError(
            f"Manufacturer code {manufacturer_code!r} has no geo_FOS_HE mapping "
            f"(supported: {', '.join(sorted(FOS_HE_BY_MANUFACTURER))}).") from None


def fos_se_for(series_name: str) -> str:
    letters = [ch for ch in str(series_name or "") if ch.isalpha()]
    if len(letters) < 2:
        raise FosMappingError(
            f"Series name {series_name!r} has fewer than two letters; geo_FOS_SE cannot be derived.")
    return "".join(letters[:2]).upper()


def _norm(value: Any) -> str:
    return str(value if value is not None else "").strip().casefold()


def odb_path_for(ocd_mdb_path: str | Path) -> Path:
    """The ODB MDB expected beside the OCD MDB of the selected repository folder."""
    return Path(ocd_mdb_path).parent / ODB_FILE


class OdbProductExportService(BaseService):
    """Create-or-reuse the ODB Manufacturer and Package rows of a Product identity."""

    def export(self, ocd_mdb_path: str | Path, identity, *, manufacturer_label: str = "",
               version: tuple[int, int, int] = (1, 0, 0)) -> dict[str, Any]:
        path = odb_path_for(ocd_mdb_path)
        result: dict[str, Any] = {
            "ok": False, "attempted": True, "odb_path": str(path), "warnings": [],
            "manufacturer": "", "package": "", "manufacturer_id": None, "package_id": None,
        }
        if not path.is_file():
            result["error"] = f"The ODB MDB was not found. Expected: {path}"
            return result
        problems = identity.problems()
        label = (manufacturer_label or "").strip()
        if not label:
            problems.append("Manufacturer label is unknown (it is read from the OCD manufacturer row).")
        if problems:
            result["error"] = "; ".join(problems)
            return result

        plan = self._plan(path, identity, label, version)
        result["warnings"].extend(plan["warnings"])
        if plan.get("error"):
            result["error"] = plan["error"]
            return result
        result.update(manufacturer=plan["manufacturer"], package=plan["package"],
                      manufacturer_id=plan["manufacturer_id"], package_id=plan["package_id"])
        if plan["ops"]:
            batch = self.context.mdb_service.execute_batch(path, plan["ops"], transaction=True)
            if not batch.ok:
                result["error"] = batch.first_error() or "ODB MDB transaction failed."
                return result
            check = self._plan(path, identity, label, version)
            if check.get("error") or check["ops"] or (
                    check["manufacturer"], check["package"]) != ("reused", "reused"):
                result["error"] = ("ODB write completed but read-back verification failed: "
                                   + (check.get("error") or "rows are missing"))
                result["verification_failed"] = True
                return result
            result["verified"] = True
        else:
            result["verified"] = True
        result["ok"] = True
        return result

    def _plan(self, path: Path, identity, label: str, version) -> dict[str, Any]:
        warnings: list[str] = []
        try:
            data = self.context.mdb_service.read_tables(path, {
                "mf": f"SELECT * FROM [{T_ODB_MF}]", "pkg": f"SELECT * FROM [{T_ODB_PKG}]"})
        except Exception as exc:  # never read a failure as "empty"
            return {"error": f"Could not read the ODB MDB: {exc}", "ops": [], "warnings": warnings}
        ops: list[dict[str, Any]] = []

        mfs = [m for m in data["mf"] if _norm(m.get("reg_ManufacturerCode")) == _norm(identity.manufacturer_code)]
        if len(mfs) > 1:
            return {"error": f"Manufacturer {identity.manufacturer_code!r} is ambiguous in {T_ODB_MF}.",
                    "ops": [], "warnings": warnings}
        if mfs:
            mf_id, mf_state = mfs[0]["geo_ManufacturerID"], "reused"
            if _norm(mfs[0].get("reg_ManufacturerLabel")) != _norm(label):
                warnings.append(f"ODB manufacturer label {mfs[0].get('reg_ManufacturerLabel')!r} differs from "
                                f"{label!r}; left unchanged.")
        else:
            mf_id = max((m.get("geo_ManufacturerID") or 0 for m in data["mf"]), default=0) + 1
            mf_state = "created"
            ops.append({"op": "insert", "table": T_ODB_MF, "rows": [{
                "geo_ManufacturerID": mf_id, "reg_ManufacturerCode": identity.manufacturer_code,
                "reg_ManufacturerLabel": label}]})

        pkgs = [p for p in data["pkg"] if _norm(p.get("reg_ProgramCode")) == _norm(identity.program_code)]
        if len(pkgs) > 1:
            return {"error": f"Package {identity.program_code!r} is ambiguous in {T_ODB_PKG}.",
                    "ops": [], "warnings": warnings}
        if pkgs:
            pkg = pkgs[0]
            if str(pkg.get("geo_ManufacturerID")) != str(mf_id):
                return {"error": f"ODB package {identity.program_code!r} belongs to manufacturer ID "
                                 f"{pkg.get('geo_ManufacturerID')}, not {identity.manufacturer_code!r} "
                                 f"(ID {mf_id}); not changed.", "ops": [], "warnings": warnings}
            pkg_id, pkg_state = pkg["geo_PackageID"], "reused"
            if _norm(pkg.get("reg_ProgramLabel")) != _norm(identity.program_label):
                warnings.append(f"ODB package label {pkg.get('reg_ProgramLabel')!r} differs from "
                                f"{identity.program_label!r}; left unchanged.")
        else:
            try:
                he = fos_he_for(identity.manufacturer_code)
                se = fos_se_for(identity.program_label)
            except FosMappingError as exc:
                return {"error": f"Package {identity.program_code!r} is missing from {T_ODB_PKG} and cannot be "
                                 f"created: {exc}", "ops": [], "warnings": warnings}
            pkg_id, pkg_state = max((p.get("geo_PackageID") or 0 for p in data["pkg"]), default=0) + 1, "created"
            ops.append({"op": "insert", "table": T_ODB_PKG, "rows": [{
                "geo_PackageID": pkg_id, "geo_ManufacturerID": mf_id,
                "reg_ProgramCode": identity.program_code, "reg_ProgramLabel": identity.program_label,
                "reg_VersionMajor": version[0], "reg_VersionMinor": version[1], "reg_VersionBuild": version[2],
                "reg_ReleaseDate": f"#{datetime.now():%Y-%m-%d} 00:00:00#",
                "geo_FOS_HE": he, "geo_FOS_SE": se}]})
        return {"ops": ops, "warnings": warnings, "manufacturer": mf_state, "package": pkg_state,
                "manufacturer_id": mf_id, "package_id": pkg_id}
