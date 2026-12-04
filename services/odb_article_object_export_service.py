"""Ensure Article ODB-name references exist as root objects in the sibling ODB MDB.

The Article table supplies the exact ODB manufacturer, package code and object name.
Existing geometry objects are reused; missing root objects are inserted without
writing or modifying geometry nodes. Access generates geo_ObjectID when the
column is an AutoNumber identity.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from services.base_service import BaseService

ODB_FILE = "pcr_data_geo_odb.mdb"
T_MANUFACTURER = "tGEOd_Manufacturer"
T_PACKAGE = "tGEOd_Package"
T_OBJECT = "tGEOd_Object"


class OdbArticleObjectExportService(BaseService):
    """Create/reuse ODB root objects for the names supplied by the Articles grid."""

    @staticmethod
    def _key(value: Any) -> str:
        return str(value or "").strip().casefold()

    @staticmethod
    def _is_true(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        return str(value or "").strip().casefold() in {"1", "true", "yes", "-1"}

    def export(self, ocd_mdb_path: str | Path, article_odb_values: list[dict[str, Any]],
               *, dry_run: bool = False) -> dict[str, Any]:
        names = []
        for item in article_odb_values:
            name = str(item.get("odb_name") or "").strip()
            if not name:
                continue
            manufacturer = str(item.get("odb_mf") or "").strip()
            program = str(item.get("odb_pk") or "").strip()
            code = str(item.get("article_code") or "").strip()
            if not manufacturer or not program:
                return {"ok": False, "error": (
                    f"Article '{code}' has ODB Name '{name}' but its ODB Manufacturer or "
                    "ODB Product Line cell is blank. Cannot resolve the ODB package safely."
                )}
            names.append({**item, "odb_name": name, "odb_mf": manufacturer, "odb_pk": program})
        if not names:
            return {"ok": True, "attempted": False, "created": 0, "reused": 0, "warnings": []}

        odb_path = Path(ocd_mdb_path).parent / ODB_FILE
        if not odb_path.is_file():
            return {"ok": False, "attempted": True, "created": 0, "reused": 0,
                    "error": f"ODB MDB was not found. Expected: {odb_path}"}
        db = self.context.mdb_service
        try:
            data = db.read_tables(odb_path, {
                "manufacturers": f"SELECT geo_ManufacturerID, reg_ManufacturerCode FROM [{T_MANUFACTURER}]",
                "packages": f"SELECT geo_PackageID, geo_ManufacturerID, reg_ProgramCode FROM [{T_PACKAGE}]",
                "objects": f"SELECT geo_ObjectID, geo_PackageID, geo_ObjectRoot, geo_ObjectName FROM [{T_OBJECT}]",
            })
        except Exception as exc:
            return {"ok": False, "attempted": True, "created": 0, "reused": 0,
                    "error": f"Could not inspect ODB manufacturer, package and object tables: {exc}"}

        manufacturers: dict[str, list[dict[str, Any]]] = {}
        for row in data["manufacturers"]:
            manufacturers.setdefault(self._key(row.get("reg_ManufacturerCode")), []).append(row)
        packages: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in data["packages"]:
            packages.setdefault((
                self._key(row.get("reg_ProgramCode")),
                str(row.get("geo_ManufacturerID") or ""),
            ), []).append(row)

        package_for: dict[tuple[str, str], Any] = {}
        for item in names:
            mf_key = self._key(item["odb_mf"])
            mf_rows = manufacturers.get(mf_key, [])
            if len(mf_rows) != 1:
                return {"ok": False, "attempted": True, "created": 0, "reused": 0,
                        "error": f"ODB manufacturer '{item['odb_mf']}' has {len(mf_rows)} matches; "
                                 "expected exactly one. No ODB objects were written."}
            mf_id = mf_rows[0].get("geo_ManufacturerID")
            pair = (self._key(item["odb_pk"]), str(mf_id))
            pkg_rows = packages.get(pair, [])
            if len(pkg_rows) != 1:
                same_code = [
                    row for row in data["packages"]
                    if self._key(row.get("reg_ProgramCode")) == self._key(item["odb_pk"])
                ]
                detail = ("the package belongs to a different manufacturer"
                          if same_code else "the package does not exist")
                return {"ok": False, "attempted": True, "created": 0, "reused": 0,
                        "error": f"ODB package '{item['odb_pk']}' for manufacturer "
                                 f"'{item['odb_mf']}' {detail}; expected exactly one matching row. "
                                 "No ODB objects were written."}
            package_for[(mf_key, self._key(item["odb_pk"]))] = pkg_rows[0]["geo_PackageID"]

        existing: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in data["objects"]:
            existing.setdefault((
                str(row.get("geo_PackageID") or ""),
                self._key(row.get("geo_ObjectName")),
            ), []).append(row)

        inserts = []
        reused = 0
        seen: set[tuple[str, str]] = set()
        for item in names:
            package_id = package_for[(self._key(item["odb_mf"]), self._key(item["odb_pk"]))]
            key = (str(package_id), self._key(item["odb_name"]))
            if key in seen:
                continue
            seen.add(key)
            matches = existing.get(key, [])
            if len(matches) > 1:
                return {"ok": False, "attempted": True, "created": 0, "reused": reused,
                        "error": f"ODB object '{item['odb_name']}' has multiple rows in package "
                                 f"'{item['odb_pk']}'; cannot choose a geometry object safely."}
            if matches:
                if not self._is_true(matches[0].get("geo_ObjectRoot")):
                    return {"ok": False, "attempted": True, "created": 0, "reused": reused,
                            "error": f"ODB object '{item['odb_name']}' exists in package "
                                     f"'{item['odb_pk']}' but is not marked as a root object. "
                                     "No geometry data was changed."}
                reused += 1
                continue
            token = f"article_odb_object_{len(inserts)}"
            inserts.append({
                "geo_ObjectID": token,
                "geo_PackageID": package_id,
                "geo_ObjectRoot": True,
                "geo_ObjectName": item["odb_name"],
            })

        if dry_run:
            return {"ok": True, "attempted": True, "created": len(inserts),
                    "reused": reused, "warnings": []}
        if not inserts:
            return {"ok": True, "attempted": True, "created": 0,
                    "reused": reused, "warnings": [], "verified": True}

        batch = db.execute_batch(odb_path, [{
            "op": "insert", "table": T_OBJECT, "identity": "geo_ObjectID", "rows": inserts,
        }], transaction=True)
        if not batch.ok:
            return {"ok": False, "attempted": True, "created": 0, "reused": reused,
                    "error": batch.first_error() or "ODB root-object insert failed."}
        generated = {
            token: value
            for result in (getattr(batch, "results", None) or [])
            for token, value in (getattr(result, "generated_ids", None) or {}).items()
        }
        missing = {
            str(row["geo_ObjectID"]) for row in inserts
        } - generated.keys()
        if missing:
            return {"ok": False, "attempted": True, "created": len(inserts),
                    "reused": reused, "error": "ODB insert did not return generated ObjectID(s): "
                    + ", ".join(sorted(missing))}

        try:
            check = db.read_tables(odb_path, {
                "objects": f"SELECT geo_ObjectID, geo_PackageID, geo_ObjectRoot, geo_ObjectName FROM [{T_OBJECT}]"
            })["objects"]
        except Exception as exc:
            return {"ok": False, "attempted": True, "created": len(inserts),
                    "reused": reused, "error": f"ODB objects were inserted but read-back failed: {exc}"}
        by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in check:
            by_key.setdefault((
                str(row.get("geo_PackageID") or ""), self._key(row.get("geo_ObjectName"))
            ), []).append(row)
        failures = []
        for item in names:
            package_id = package_for[(self._key(item["odb_mf"]), self._key(item["odb_pk"]))]
            matches = by_key.get((str(package_id), self._key(item["odb_name"])), [])
            if len(matches) != 1 or not self._is_true(matches[0].get("geo_ObjectRoot")):
                failures.append(f"{item['odb_pk']}/{item['odb_name']}")
        if failures:
            return {"ok": False, "attempted": True, "created": len(inserts),
                    "reused": reused, "error": "ODB root-object read-back verification failed for: "
                    + ", ".join(sorted(set(failures))[:10])}
        return {"ok": True, "attempted": True, "created": len(inserts),
                "reused": reused, "warnings": [], "verified": True}
