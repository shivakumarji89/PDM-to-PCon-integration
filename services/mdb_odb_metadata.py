"""ODB identity (OFML type, ODB manufacturer / product line / name) per article code, read from an MDB.

The result is cached by MDB path and file identity (see :mod:`services.mdb_read_cache`), so a workflow
refresh never re-reads an unchanged MDB, a modified MDB is re-read, and one repository's metadata is
never served for another.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from services import mdb_read_cache

OdbValues = tuple[str, str, str, str]

#: Reserved key holding the package's own ``ODB`` OFML type (label, manufacturer, product label, "")
#: for Base Articles that have no stored row yet. Never a real article code.
PACKAGE_DEFAULT_KEY = "\x00package-odb-type"
#: Reserved key holding ``(tCOMd_Package.reg_ProgramCode, "", "", "")`` of the active package.
PACKAGE_PROGRAM_KEY = "\x00package-program-code"

#: The two queries behind the metadata, shared with the combined repository prefetch.
ODB_QUERIES: dict[str, str] = {
    "odb_articles": (
        "SELECT com_ArticleCode, com_PackageID, com_OfmlTypeID, "
        "com_ODBMF, com_ODBPK, com_ODBName FROM [tCOMd_Article]"
    ),
    "odb_ofml_types": (
        "SELECT com_OfmlTypeID, com_PackageID, com_OfmlTypeLabel, com_OfmlTypeMF, com_OfmlTypePK "
        "FROM [tCOMd_OfmlType]"
    ),
    "odb_packages": "SELECT com_PackageID, reg_ProgramCode FROM [tCOMd_Package]",
}

#: Only the lookup the structural read does not already hold (``tCOMd_Article`` is read in full there).
EXTRA_QUERIES: dict[str, str] = {
    "odb_ofml_types": ODB_QUERIES["odb_ofml_types"],
    "odb_packages": ODB_QUERIES["odb_packages"],
    # Engineering Context manufacturer code (see MdbReverseEngineeringService.import_snapshot).
    "mdb_manufacturers": "SELECT com_ManufacturerID, reg_ManufacturerCode FROM [tCOMd_Manufacturer]",
}


def _cache_key(package_id: Any) -> str:
    return f"odb:{_normalize_id(package_id)}"


def _normalize_id(value: Any) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    if value.endswith(".0"):
        try:
            return str(int(float(value)))
        except (TypeError, ValueError):
            pass
    return value


def build_metadata(tables: dict[str, list[dict[str, Any]]], package_id: Any) -> dict[str, OdbValues]:
    """Reduce the two raw tables to ``{article code: (type, ODB MF, ODB PK, ODB name)}``."""
    package_key = _normalize_id(package_id)
    type_labels = {
        _normalize_id(row.get("com_OfmlTypeID")): str(row.get("com_OfmlTypeLabel") or "").strip()
        for row in tables["odb_ofml_types"]
        if _normalize_id(row.get("com_PackageID")) == package_key
    }
    by_code: dict[str, OdbValues] = {}
    odb_types = [
        row for row in tables["odb_ofml_types"]
        if _normalize_id(row.get("com_PackageID")) == package_key
        and str(row.get("com_OfmlTypeLabel") or "").strip().casefold() == "odb"
    ]
    if odb_types:
        odb_type = min(odb_types, key=lambda row: str(_normalize_id(row.get("com_OfmlTypeID"))).zfill(12))
        by_code[PACKAGE_DEFAULT_KEY] = (
            str(odb_type.get("com_OfmlTypeLabel") or "").strip(),
            str(odb_type.get("com_OfmlTypeMF") or "").strip(),
            str(odb_type.get("com_OfmlTypePK") or "").strip(),
            "",
        )
    for row in tables.get("odb_packages", []):
        if _normalize_id(row.get("com_PackageID")) == package_key:
            program = str(row.get("reg_ProgramCode") or "").strip()
            if program:
                by_code[PACKAGE_PROGRAM_KEY] = (program, "", "", "")
            break
    for row in tables["odb_articles"]:
        if _normalize_id(row.get("com_PackageID")) != package_key:
            continue
        code = str(row.get("com_ArticleCode") or "").strip()
        if not code:
            continue
        by_code[code] = (
            type_labels.get(_normalize_id(row.get("com_OfmlTypeID")), ""),
            str(row.get("com_ODBMF") or "").strip(),
            str(row.get("com_ODBPK") or "").strip(),
            str(row.get("com_ODBName") or "").strip(),
        )
    return by_code


def cached(mdb_path: str | Path, package_id: Any):
    """The cached metadata for an unchanged MDB, or :data:`mdb_read_cache.MISS`. Never reads the MDB."""
    return mdb_read_cache.get(mdb_path, _cache_key(package_id))


def store(mdb_path: str | Path, package_id: Any, by_code: dict[str, OdbValues],
          signature: tuple[int, int] | None = None) -> None:
    mdb_read_cache.put(mdb_path, _cache_key(package_id), by_code, signature)


def read(mdb_service, mdb_path: str | Path, package_id: Any, *, refresh: bool = False) -> dict[str, OdbValues]:
    """Metadata for ``package_id`` in ``mdb_path``: cached when the file is unchanged, else read.

    Blocking (spawns the MDB bridge on a miss) - call from a worker thread, never the UI thread.
    ``refresh`` forgets the path's cached entries first. Failures raise and are never cached.
    """
    if refresh:
        mdb_read_cache.invalidate(mdb_path)
    hit = cached(mdb_path, package_id)
    if hit is not mdb_read_cache.MISS:
        return hit
    signature = mdb_read_cache.file_signature(mdb_path)
    tables = mdb_service.read_tables(mdb_path, dict(ODB_QUERIES))
    by_code = build_metadata(tables, package_id)
    store(mdb_path, package_id, by_code, signature)
    return by_code
