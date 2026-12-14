"""Manufacturer lookup for an OCD ``pcr_data_com_ocd.mdb`` package, for both real schema layouts.

Layout A  ``tCOMd_Package.com_ManufacturerID`` holds the manufacturer (older / fixture schema).
Layout B  ``tCOMd_Package`` has only ``com_ComGroupID``; the manufacturer is
          ``tCOMd_ComGroup.com_ManufacturerID`` (every real Seating / Tables / Knoll template).

The layout is detected from the columns the rows actually carry - never assumed - and a SQL
failure is reported as such instead of looking like an empty table (``MDBService.read_table``
returns ``[]`` for a failed query; ``read_tables`` raises).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services.mdb_service import MDBProviderUnavailableError

LAYOUT_PACKAGE = "A"
LAYOUT_COMGROUP = "B"


class ManufacturerLookupError(RuntimeError):
    """The package's manufacturer cannot be resolved from the template."""


@dataclass(frozen=True)
class PackageManufacturer:
    package: dict[str, Any]
    comgroup_id: Any
    manufacturer_db_id: Any        # com_ManufacturerID, None when the template leaves it NULL (layout A)
    manufacturer_code: str | None  # reg_ManufacturerCode, None -> caller applies its default
    layout: str


def read_package_manufacturer(mdb_svc, mdb: str | Path) -> PackageManufacturer:
    """Read ``tCOMd_Package`` / ``tCOMd_ComGroup`` from ``mdb`` and resolve the first package's manufacturer."""
    try:
        data = mdb_svc.read_tables(mdb, {
            "package": "SELECT * FROM tCOMd_Package",
            "group": "SELECT * FROM tCOMd_ComGroup",
        })
    except MDBProviderUnavailableError:
        raise  # a missing provider is not a schema problem
    except RuntimeError as exc:
        raise ManufacturerLookupError(f"Template schema is not usable: {exc}") from exc
    return resolve_package_manufacturer(mdb_svc, mdb, data["package"], data["group"])


def select_package(
    packages: list[dict[str, Any]], program_code: str | None = None,
    sole_package_fallback: bool = False,
) -> dict[str, Any]:
    """Pick one package by identity (``reg_ProgramCode``), never by position.

    * ``program_code`` given: exactly one package must carry it (case-insensitive);
      none or several is an error. With ``sole_package_fallback`` a database that
      holds exactly one package, whose code differs, still resolves to that package
      (legacy attach of a single-product workspace).
    * no ``program_code``: only a database with exactly one package is unambiguous.
    """
    if not packages:
        raise ManufacturerLookupError("Template tCOMd_Package is empty.")
    wanted = str(program_code or "").strip().lower()
    if wanted:
        matches = [p for p in packages if str(p.get("reg_ProgramCode") or "").strip().lower() == wanted]
        if len(matches) == 1:
            return dict(matches[0])
        if len(matches) > 1:
            raise ManufacturerLookupError(
                f"tCOMd_Package has {len(matches)} rows with program code {program_code!r}; "
                "the package is ambiguous.")
        if sole_package_fallback and len(packages) == 1:
            return dict(packages[0])
        raise ManufacturerLookupError(
            f"No package with program code {program_code!r} exists in this MDB.")
    if len(packages) == 1:
        return dict(packages[0])
    raise ManufacturerLookupError(
        f"The MDB holds {len(packages)} packages and no program code was given; "
        "the package cannot be chosen.")


def resolve_package_manufacturer(
    mdb_svc, mdb: str | Path, packages: list[dict[str, Any]], groups: list[dict[str, Any]],
    program_code: str | None = None, sole_package_fallback: bool = False,
) -> PackageManufacturer:
    """Resolve the manufacturer of the package identified by ``program_code`` from already-read rows."""
    package = select_package(packages, program_code, sole_package_fallback)
    if package.get("com_PackageID") is None:
        raise ManufacturerLookupError("Template package has no com_PackageID.")
    comgroup_id = package.get("com_ComGroupID")

    manufacturer_id: Any = None
    layout = LAYOUT_PACKAGE
    if "com_ManufacturerID" in package:
        manufacturer_id = package["com_ManufacturerID"]
    if manufacturer_id is None:
        group_has_column = any("com_ManufacturerID" in g for g in groups)
        if "com_ManufacturerID" not in package and not group_has_column:
            raise ManufacturerLookupError(
                "Template has no com_ManufacturerID in tCOMd_Package or tCOMd_ComGroup; "
                "the package's manufacturer cannot be determined."
            )
        if group_has_column:
            if comgroup_id is None:
                if "com_ManufacturerID" in package:
                    return PackageManufacturer(package, None, None, None, LAYOUT_PACKAGE)
                raise ManufacturerLookupError(
                    "Template package has no com_ComGroupID, so its ComGroup manufacturer cannot be found."
                )
            matches = [g for g in groups if g.get("com_ComGroupID") == comgroup_id]
            if not matches:
                raise ManufacturerLookupError(
                    f"Template package references ComGroup {comgroup_id}, which is not in tCOMd_ComGroup."
                )
            if len(matches) > 1:
                raise ManufacturerLookupError(
                    f"Template tCOMd_ComGroup has {len(matches)} rows for ComGroup {comgroup_id}; "
                    "the manufacturer is ambiguous."
                )
            manufacturer_id = matches[0].get("com_ManufacturerID")
            if "com_ManufacturerID" not in package:
                layout = LAYOUT_COMGROUP
                if manufacturer_id is None:
                    raise ManufacturerLookupError(
                        f"Template ComGroup {comgroup_id} has no com_ManufacturerID value."
                    )
    if manufacturer_id is None:
        return PackageManufacturer(package, comgroup_id, None, None, layout)

    manufacturer_query = (
        "SELECT reg_ManufacturerCode FROM tCOMd_Manufacturer "
        f"WHERE com_ManufacturerID = {int(manufacturer_id)}"
    )
    try:
        read_tables = getattr(mdb_svc, "read_tables", None)
        if callable(read_tables):
            rows = read_tables(mdb, {"manufacturer": manufacturer_query})["manufacturer"]
        else:
            # Compatibility for lightweight adapters; production uses read_tables
            # so provider/query failures remain distinguishable from empty results.
            rows = mdb_svc.read_table(mdb, manufacturer_query)
    except MDBProviderUnavailableError:
        raise  # a missing provider is not a manufacturer read problem
    except (RuntimeError, TypeError, ValueError) as exc:
        raise ManufacturerLookupError(f"Manufacturer {manufacturer_id!r} cannot be read: {exc}") from exc
    if len(rows) != 1 or not rows[0].get("reg_ManufacturerCode"):
        raise ManufacturerLookupError(
            f"Template manufacturer {manufacturer_id} is "
            f"{'missing from' if not rows else 'ambiguous in'} tCOMd_Manufacturer."
        )
    return PackageManufacturer(
        package, comgroup_id, manufacturer_id, str(rows[0]["reg_ManufacturerCode"]), layout)



def resolve_session_manufacturer(mdb_svc, mdb: str | Path, session) -> PackageManufacturer:
    """Resolve and validate the manufacturer bound to an existing product export session.

    The session's package ID is the stable selector; never choose the first package
    in a multi-product repository. The numeric manufacturer ID is always read from
    the destination MDB, while the session stores the portable manufacturer code.
    """
    package_id = getattr(session, "package_id", None)
    if package_id in (None, ""):
        raise ManufacturerLookupError("The active export session has no package ID.")
    try:
        data = mdb_svc.read_tables(mdb, {
            "package": "SELECT * FROM tCOMd_Package",
            "group": "SELECT * FROM tCOMd_ComGroup",
        })
    except MDBProviderUnavailableError:
        raise
    except (RuntimeError, TypeError, ValueError) as exc:
        raise ManufacturerLookupError(f"Could not read the session MDB identity: {exc}") from exc

    packages = [row for row in data["package"]
                if str(row.get("com_PackageID")) == str(package_id)]
    if len(packages) != 1:
        raise ManufacturerLookupError(
            f"Session package {package_id!r} is "
            f"{'missing' if not packages else 'ambiguous'} in the destination MDB."
        )
    expected_group = getattr(session, "comgroup_id", None)
    actual_group = packages[0].get("com_ComGroupID")
    if expected_group not in (None, "") and str(actual_group) != str(expected_group):
        raise ManufacturerLookupError(
            f"Session package {package_id!r} now references ComGroup {actual_group!r}, "
            f"not the session's {expected_group!r}."
        )
    found = resolve_package_manufacturer(mdb_svc, mdb, packages, data["group"])
    session_code = str(getattr(session, "manufacturer_id", "") or "").strip()
    if session_code and found.manufacturer_code and session_code.casefold() != found.manufacturer_code.casefold():
        raise ManufacturerLookupError(
            f"Session manufacturer {session_code!r} does not match destination MDB "
            f"manufacturer {found.manufacturer_code!r}."
        )
    return found


def manufacturer_id_for_code(mdb_svc, mdb: str | Path, code: str) -> Any:
    """Resolve an explicit manufacturer code to its MDB surrogate ID."""
    wanted = str(code or "").strip()
    if not wanted:
        return None
    escaped = wanted.replace("'", "''")
    try:
        rows = mdb_svc.read_tables(mdb, {
            "manufacturer": "SELECT com_ManufacturerID FROM tCOMd_Manufacturer "
                           f"WHERE reg_ManufacturerCode = '{escaped}'",
        })["manufacturer"]
    except (RuntimeError, TypeError, ValueError) as exc:
        raise ManufacturerLookupError(
            f"Manufacturer code {wanted!r} could not be resolved: {exc}"
        ) from exc
    if len(rows) != 1 or rows[0].get("com_ManufacturerID") is None:
        raise ManufacturerLookupError(
            f"Manufacturer code {wanted!r} is "
            f"{'not present' if not rows else 'ambiguous'} in tCOMd_Manufacturer."
        )
    return rows[0]["com_ManufacturerID"]
