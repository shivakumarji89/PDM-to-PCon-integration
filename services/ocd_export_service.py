"""Direct OCD MDB (``tCOMd_*``) exporter.

A **parallel** export path to :class:`~services.xocd_export_service.XocdExportService`:
where the XOCD writer emits a name-keyed CSV package for the pCon.creator OCD
Import module, this writer produces a finished ``pcr_data_com_ocd.mdb`` directly
- the COM database creator uses internally.

It mirrors the manual authoring workflow: copy a category template, wipe the
example-product rows, and insert the snapshot's data into the ``tCOMd_*`` tables
(all writes delegated to the 32-bit ADODB bridge via :class:`MDBService`). Ids
are integer surrogate keys assigned here; foreign keys are computed up front.

This module is self-contained so it can be removed in one step if the XOCD path
is the only one adopted: delete this file, its ``application_context`` property,
and the ``Export MDB (Direct)`` menu action. Nothing else depends on it.
"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from models.snapshot import Snapshot
from services.base_service import BaseService
from services.class_creation_preflight import (
    PROPERTY_DEFAULTS, VALUE_DEFAULTS, check_class_names, explicit_defaults, required_digits,
)
from services.engineering.exported_value_codes import collect_value_bindings, scoped_value_resolver
from services.engineering.engineering_reduction_service import collapse_duplicate_values
from services.engineering.engineering_text_service import text_block_name
from services.price_update_service import _mdb_date_literal
from services.export_foundation import (
    class_links_by_base, classes_for_base, price_base_error, relation_binding_error,
    value_text_names,
)
from core.export_readiness import relation_object_key, resolve_entity_bindings
from models.relation_object import default_relation_name
from services.mdb_manufacturer import (
    ManufacturerLookupError, read_package_manufacturer, resolve_package_manufacturer, manufacturer_id_for_code)
from services.xocd_export_service import XocdExportService

#: Broad "always valid" fallback window (YYYYMMDD) when neither the price list
#: nor the record carries dates.
_DATE_MIN = "20200101"
_DATE_MAX = "99991231"

_MATERIAL_MANUFACTURER = "hmx"
_MATERIAL_PACKAGE = "basics"

#: Templates are bundled as complete directory trees under resources/templates.
#: The application reads only pcr_data_com_ocd.mdb for export; every sibling file
#: and subfolder remains packaged unchanged for future setup-copy workflows.
_TEMPLATE_ROOT = Path(__file__).resolve().parents[1] / "resources" / "templates"
_MDB_NAMES = ("ocd.mdb", "pcr_data_com_ocd.mdb")
_TEMPLATE_DIRS = {
    "hm_seating": ("Seating_Template",),
    "hm_tables": ("Tables_Template",),
    "knoll": ("_TEMPLATE_KNOLL", "TEMPLATE_KNOLL", "KNOLL_Template", "Knoll_Template"),
}
_TEMPLATE_ALIASES = {
    "seating": "hm_seating",
    "tables": "hm_tables",
    "hm": "hm_seating",
    "hmx": "hm_seating",
    "hm_seating": "hm_seating",
    "hm_tables": "hm_tables",
    "knoll": "knoll",
    "_template_knoll": "knoll",
    "template_knoll": "knoll",
}

def _template_for_kind(kind: str) -> Path | None:
    """Resolve a bundled MDB while allowing the complete source folder tree to be preserved.

    Supported layouts include resources/templates/<folder>, resources/templates/
    1_WS_Templates/<folder>, and the earlier resources/templates/mdb layout.
    For KNOLL, the folder is identified by its original _TEMPLATE_KNOLL name
    (with common casing/prefix variants accepted).
    """
    key = _TEMPLATE_ALIASES.get(str(kind or "").strip().lower(), str(kind or "").strip().lower())
    folder_names = _TEMPLATE_DIRS.get(key)
    if not folder_names:
        return None
    for folder_name in folder_names:
        candidates = (
            *(
                base / folder_name / mdb_name
                for base in (_TEMPLATE_ROOT, _TEMPLATE_ROOT / "1_WS_Templates", _TEMPLATE_ROOT / "mdb")
                for mdb_name in _MDB_NAMES
            ),
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    # Fall back to recursive discovery so an extra wrapper directory can be
    # preserved exactly as received instead of requiring a flattened layout.
    if _TEMPLATE_ROOT.is_dir():
        wanted = {name.casefold() for name in folder_names}
        for mdb_name in _MDB_NAMES:
            for candidate in _TEMPLATE_ROOT.rglob(mdb_name):
                # Accept the MDB at any depth inside the matching template
                # folder. Some vendor bundles contain nested setup directories.
                try:
                    relative_parts = {
                        part.casefold() for part in candidate.relative_to(_TEMPLATE_ROOT).parts[:-1]
                    }
                except ValueError:
                    continue
                if wanted.intersection(relative_parts):
                    return candidate
    return None
#: Keywords in a product's category/range/name that select the Tables template.
_TABLES_KEYWORDS = ("desk", "table", "bench", "worksurface", "credenza", "storage")

#: Languages carried on ``tCOMd_Text`` (one column each).
_TEXT_LANGS = ("de", "en", "fr", "nl")

#: OCD unifies options into properties, so option text is stored under the
#: property text types (golden has no ``option``/``optionvalue`` type codes).
_TEXT_TYPE_OCD = {"option": "property", "optionvalue": "propvalue"}

#: The example-product tables to wipe, ordered children-first so referential
#: integrity holds during the delete.
_PRODUCT_TABLES = [
    "tCOMd_Price", "tCOMd_GlobalPrice",
    "tCOMd_TableLine", "tCOMd_TableColumn", "tCOMd_Table",
    "tCOMd_RelObjRel", "tCOMd_ArtBase", "tCOMd_ArticleClass",
    "tCOMd_Article2Mat", "tCOMd_Package2Mat",
    "tCOMd_PropValue", "tCOMd_Property", "tCOMd_Article", "tCOMd_Class",
    "tCOMd_Relation", "tCOMd_RelObj", "tCOMd_CodeScheme", "tCOMd_Text",
]

#: Autonumber primary key per table (dropped from a prototype row, set explicitly).
_PK = {
    "tCOMd_Text": "com_TextID", "tCOMd_Class": "com_ClassID",
    "tCOMd_Property": "com_PropertyID", "tCOMd_PropValue": "com_ValueID",
    "tCOMd_Article": "com_ArticleID", "tCOMd_ArticleClass": "com_ArticleClassID",
    "tCOMd_ArtBase": "com_ArtBaseID", "tCOMd_RelObj": "com_RelObjID",
    "tCOMd_Relation": "com_RelationID", "tCOMd_RelObjRel": "com_RelObjRelID",
    "tCOMd_Article2Mat": "com_Article2MatID", "tCOMd_Package2Mat": "com_Package2MatID",
    "tCOMd_CodeScheme": "com_CodeSchemeID", "tCOMd_Table": "com_TableID",
    "tCOMd_TableColumn": "com_TableColumnID", "tCOMd_TableLine": "com_TableLineID",
    "tCOMd_Price": "com_PriceID", "tCOMd_GlobalPrice": "com_GlobalPriceID",
}


@dataclass
class OcdExportResult:
    """Outcome of a direct MDB export."""

    ok: bool = False
    mdb_path: str = ""
    template: str = ""
    table_counts: dict[str, int] = field(default_factory=dict)
    logs: list[str] = field(default_factory=list)
    error: str | None = None
    # Read-only rows prepared by the same pipeline used by Export MDB.
    preview_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    retained_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    program_code: str = ""
    series_id: str = ""
    package_id: Any = None
    comgroup_id: Any = None
    manufacturer_id: str = ""
    registry_overrides: dict[str, int] = field(default_factory=dict)
    registry_path: str = ""
    permutation_count: int | None = None
    #: The destination MDB already exists and ``overwrite`` was not granted; nothing was touched.
    destination_exists: bool = False


class OcdExportService(BaseService):
    """Writes a snapshot straight into a template ``pcr_data_com_ocd.mdb``."""

    # -- Public entry point ---------------------------------------------

    def export(
        self, snapshot: Snapshot, dest: str | Path, template_kind: str | None = None,
        selected_article_ids: set[str] | None = None, overwrite: bool = False,
    ) -> OcdExportResult:
        """Export ``snapshot`` into a copied template MDB at ``dest``.

        The MDB is built in a temporary file next to ``dest`` and moved into place only after
        the transactional write and a row-count check succeeded, so a failed export never
        damages a previous file. An existing destination is replaced only with ``overwrite=True``.

        ``dest`` may be the target ``.mdb`` file or a folder (the standard
        ``pcr_data_com_ocd.mdb`` is then written inside it). ``template_kind`` is
        ``'hm_seating'``, ``'hm_tables'`` or ``'knoll'`` (legacy ``'seating'`` and
        ``'tables'`` are accepted); when omitted it is inferred from the product.
        """
        result = OcdExportResult()
        if snapshot.product is None:
            result.error = "No product loaded."
            return result
        # Fail before copying the template: never guess which relation
        # object an Article/ArticleClass should carry.
        conflict = relation_binding_error(snapshot)
        if conflict:
            result.error = conflict
            return result

        # Class names are OFML identifiers (same rule as the incremental Class Creation export).
        name_check = check_class_names([c.name for c in self._mdb_export_classes(snapshot)])
        if not name_check.ok:
            result.error = name_check.error_text()
            return result

        # Prices are keyed by base article; never attach them to another base (or drop them).
        base_error = price_base_error(getattr(self.context, "xocd_export_service", None), snapshot)
        if base_error:
            result.error = base_error
            return result

        mdb_svc = self.context.mdb_service
        if not mdb_svc.is_available():
            result.error = "32-bit PowerShell / ACE OLEDB bridge unavailable."
            return result

        kind = self._template_kind(snapshot, template_kind)
        template = _template_for_kind(kind)
        if template is None or not template.is_file():
            result.error = (
                f"Bundled '{kind}' MDB template is missing under {_TEMPLATE_ROOT}. "
                "Restore the original template folder tree under resources/templates; "
                f"the required MDB is one of {_MDB_NAMES}."
            )
            return result
        result.template = kind

        mdb = Path(dest)
        if mdb.suffix.lower() != ".mdb":
            mdb = mdb / "pcr_data_com_ocd.mdb"
        result.mdb_path = str(mdb)

        # This legacy path copies a fresh template and wipes every product table.
        # Never let it run over a product's active incremental export MDB.
        sessions = getattr(self.context, "mdb_export_session_service", None)
        if sessions is not None and sessions.session_for_mdb_path(mdb) is not None:
            result.error = (
                f"{mdb} is the active ProductStudio export MDB for a product. "
                "The full re-export would erase its incrementally exported data; "
                "choose a different folder."
            )
            return result

        if mdb.exists() and not overwrite:
            result.destination_exists = True
            result.error = (
                f"{mdb} already exists. The export creates a new full MDB and will not "
                "overwrite it without explicit confirmation."
            )
            return result

        work = mdb.with_name(f"{mdb.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            try:
                mdb_svc.copy_template(template, work)
            except OSError as exc:
                result.error = f"Copy template failed: {exc}"
                return result
            self._populate(snapshot, work, result, selected_article_ids)
            if result.error or not result.ok:
                result.ok = False
                return result
            problem = self._verify_counts(mdb_svc, work, result)
            if problem:
                result.ok, result.error = False, problem
                return result
            try:
                os.replace(work, mdb)
            except OSError as exc:
                result.ok = False
                result.error = f"Could not replace {mdb}: {exc}. The existing file was left unchanged."
                return result
            return result
        finally:
            try:
                work.unlink()
            except OSError:
                pass

    @staticmethod
    def _verify_counts(mdb_svc, mdb: Path, result: OcdExportResult) -> str | None:
        """Read the written file back: every planned table must hold exactly its planned rows."""
        # One bridge session for all tables (each separate read starts a ~1.8 s PowerShell/ADODB process).
        # Any problem with the batch falls back to the per-table reads below, which word the failures.
        batched: dict[str, list] = {}
        if len(result.table_counts) > 1:
            try:
                batched = mdb_svc.read_tables(
                    mdb, {t: f"SELECT COUNT(*) AS n FROM [{t}]" for t in result.table_counts})
            except Exception:
                batched = {}
        for table, expected in result.table_counts.items():
            rows = (batched[table] if table in batched
                    else mdb_svc.read_table(mdb, f"SELECT COUNT(*) AS n FROM [{table}]"))
            actual = next(iter(rows[0].values()), None) if rows else None
            try:
                actual = int(actual)
            except (TypeError, ValueError):
                return f"Could not verify {table} after writing; the export was discarded."
            if actual != expected:
                return (f"Verification failed: {table} holds {actual} row(s), expected {expected}; "
                        "the export was discarded.")
        return None

    def _populate(
        self, snapshot: Snapshot, mdb: Path, result: OcdExportResult,
        selected_article_ids: set[str] | None,
    ) -> None:
        """Fill the freshly copied template ``mdb`` (the temporary file) with the snapshot."""
        mdb_svc = self.context.mdb_service
        # Package/ComGroup ids to rename; prototype rows for NOT-NULL boilerplate.
        try:
            found = read_package_manufacturer(mdb_svc, mdb)
        except ManufacturerLookupError as exc:
            result.error = str(exc)
            return
        package_id = found.package["com_PackageID"]
        comgroup_id = found.comgroup_id
        result.manufacturer_id = (snapshot.export_manufacturer_override.strip()
                                  or found.manufacturer_code or _MATERIAL_MANUFACTURER)
        manufacturer_override_db_id = None
        if snapshot.export_manufacturer_override.strip():
            try:
                manufacturer_override_db_id = manufacturer_id_for_code(
                    mdb_svc, mdb, snapshot.export_manufacturer_override
                )
            except ManufacturerLookupError as exc:
                result.error = str(exc)
                return
        protos = {t: self._prototype(mdb, t) for t in _PRODUCT_TABLES}
        price_list_rows = self._price_list_rows(snapshot, mdb)

        self.context.material_picking_service.ensure_package_defaults(snapshot)
        product = snapshot.product
        material_mf = snapshot.material_manufacturer_code or _MATERIAL_MANUFACTURER
        material_pk = snapshot.material_package_code or _MATERIAL_PACKAGE
        derived_program = XocdExportService.program_key(product)
        derived_series = XocdExportService.series_id(product)
        program_code = (snapshot.generation_program or derived_program).strip()
        series_id = (snapshot.generation_series or derived_series).strip()
        result.program_code = program_code
        result.series_id = series_id
        result.package_id = package_id
        result.comgroup_id = comgroup_id
        label = product.range_name or product.name or program_code

        material_map_id = self._material_map_id(
            mdb, package_id, self.context.material_picking_service.DEFAULT_MAP
        )
        price_lists = self._price_lists_by_currency(mdb, snapshot)
        inserts = self._build(
            snapshot, package_id, comgroup_id, series_id, protos, price_lists,
            material_map_id, result, selected_article_ids
        )
        if result.error:
            return

        ops: list[dict[str, Any]] = [{"op": "delete", "table": t} for t in _PRODUCT_TABLES]
        package_set = {
            "reg_ProgramCode": program_code,
            "reg_ProgramLabel": label,
            "com_MaterialMF": material_mf,
            "com_MaterialPK": material_pk,
        }
        group_set = {"com_ComGroupCode": series_id, "com_ComGroupLabel": label}
        if manufacturer_override_db_id is not None and found.layout == "A":
            package_set["com_ManufacturerID"] = manufacturer_override_db_id
        if manufacturer_override_db_id is not None and found.layout == "B":
            group_set["com_ManufacturerID"] = manufacturer_override_db_id
        ops.append({"op": "update", "table": "tCOMd_Package",
                    "set": package_set, "where": {"com_PackageID": package_id}})
        ops.append({"op": "update", "table": "tCOMd_ComGroup",
                    "set": group_set, "where": {"com_ComGroupID": comgroup_id}})
        if price_list_rows:
            ops.append({"op": "insert", "table": "tCOMd_PriceList2", "rows": price_list_rows})
        for table, rows in inserts:
            if rows:
                ops.append({"op": "insert", "table": table, "rows": rows})

        batch = mdb_svc.execute_batch(mdb, ops, transaction=True)
        result.ok = batch.ok
        result.error = batch.first_error()
        result.logs.append(
            f"Wrote {sum(result.table_counts.values())} rows across "
            f"{len(result.table_counts)} table(s) into {result.mdb_path}"
        )

    # -- Read-only generation preview -----------------------------------

    def preview(
        self, snapshot: Snapshot, template_kind: str | None = None
    ) -> OcdExportResult:
        """Build the final MDB data used by Export MDB without writing a file.

        The real Export MDB flow first applies the central CAD base-length
        registry, then copies a category template, retains its manufacturer /
        lookup / price-list infrastructure, updates Package + ComGroup metadata,
        and replaces the product tables. Review must therefore inspect all of
        those inputs/results, not only the generated product rows.
        """
        import copy

        result = OcdExportResult()
        if snapshot.product is None:
            result.error = "No product loaded."
            return result

        kind = self._template_kind(snapshot, template_kind)
        template = _template_for_kind(kind)
        if template is None or not template.is_file():
            result.error = (
                f"Bundled '{kind}' MDB template is missing under {_TEMPLATE_ROOT}. "
                "Keep the original template folder tree under resources/templates; "
                f"the required MDB is one of {_MDB_NAMES}."
            )
            return result

        # Match the actual Export MDB pre-processing without mutating the live
        # Review snapshot. The preview pipeline is read-only, so a shallow
        # snapshot copy is sufficient; deep-copying the complete repository
        # graph was unnecessarily expensive for large products.
        preview_snapshot = copy.copy(snapshot)
        registry_path = self.context.price_update_service.registry_path()
        result.registry_path = str(registry_path)
        result.registry_overrides = (
            self.context.price_update_service.snapshot_base_length_overrides(
                preview_snapshot, registry_path
            )
        )
        # The CAD registry supplies the normal export defaults, but an explicit
        # user override from the Article workflow must survive into Review/export.
        # Do not replace the snapshot override map with the registry map: that
        # would make Review display the old base even though Development already
        # materialized the user's manual boundary.
        manual_overrides = dict(getattr(snapshot, "base_length_overrides", {}) or {})
        effective_overrides = dict(result.registry_overrides)
        effective_overrides.update(manual_overrides)
        preview_snapshot.base_length_overrides = effective_overrides

        try:
            tables = self.context.mdb_service.read_tables(template, {
                "package": "SELECT * FROM tCOMd_Package",
                "group": "SELECT * FROM tCOMd_ComGroup",
            })
        except RuntimeError as exc:
            result.error = f"Template schema is not usable: {exc}"
            return result
        pkg, groups = tables["package"], tables["group"]
        if not pkg:
            result.error = "Template tCOMd_Package is empty."
            return result

        package_id = pkg[0].get("com_PackageID")
        comgroup_id = pkg[0].get("com_ComGroupID")
        derived_program = XocdExportService.program_key(preview_snapshot.product)
        derived_series = XocdExportService.series_id(preview_snapshot.product)
        program_code = (preview_snapshot.generation_program or derived_program).strip()
        series_id = (preview_snapshot.generation_series or derived_series).strip()
        self.context.material_picking_service.ensure_package_defaults(preview_snapshot)
        material_mf = preview_snapshot.material_manufacturer_code or _MATERIAL_MANUFACTURER
        material_pk = preview_snapshot.material_package_code or _MATERIAL_PACKAGE
        label = (
            preview_snapshot.product.range_name
            or preview_snapshot.product.name
            or program_code
        )
        result.program_code = program_code
        result.series_id = series_id
        result.package_id = package_id
        result.comgroup_id = comgroup_id

        # These are retained by Export MDB and updated rather than regenerated.
        final_pkg = dict(pkg[0])
        final_pkg.update({
            "reg_ProgramCode": program_code,
            "reg_ProgramLabel": label,
            "com_MaterialMF": material_mf,
            "com_MaterialPK": material_pk,
        })
        final_group = dict(groups[0]) if groups else {}
        final_group.update({
            "com_ComGroupCode": series_id,
            "com_ComGroupLabel": label,
        })

        # Manufacturer information is retained from the template. Keep both
        # the table row and any package/group/article manufacturer reference
        # visible in Review.
        try:
            found = resolve_package_manufacturer(self.context.mdb_service, template, pkg, groups)
        except ManufacturerLookupError as exc:
            result.error = str(exc)
            return result
        result.manufacturer_id = (preview_snapshot.export_manufacturer_override.strip()
                                  or found.manufacturer_code or _MATERIAL_MANUFACTURER)
        if preview_snapshot.export_manufacturer_override.strip():
            try:
                override_db_id = manufacturer_id_for_code(
                    self.context.mdb_service, template, preview_snapshot.export_manufacturer_override
                )
            except ManufacturerLookupError as exc:
                result.error = str(exc)
                return result
            if found.layout == "A":
                final_pkg["com_ManufacturerID"] = override_db_id
            elif found.layout == "B":
                final_group["com_ManufacturerID"] = override_db_id

        # Export MDB copies the whole template, so every user table not in
        # _PRODUCT_TABLES survives into the final database. Discover those tables
        # instead of maintaining a hand-written allow-list that can silently miss
        # manufacturer, lookup, or future template infrastructure.
        retained: dict[str, list[dict[str, Any]]] = {}
        for table in self._template_table_names(template):
            if table in _PRODUCT_TABLES:
                continue
            if table == "tCOMd_ComGroup":
                rows = [final_group] if final_group else []
            elif table == "tCOMd_Package":
                rows = [final_pkg]
            else:
                rows = self._safe_template_table(template, table)
            if rows:
                retained[table] = rows

        generated_price_lists = self._price_list_rows(preview_snapshot, template)
        if generated_price_lists:
            retained.setdefault("tCOMd_PriceList2", []).extend(generated_price_lists)

        retained["Generation CAD Base-Length Registry"] = [
            {
                "Program": program_code,
                "Item": item,
                "AppliedBaseLength": length,
                "Registry": str(registry_path),
            }
            for item, length in sorted(result.registry_overrides.items())
        ]
        result.retained_rows = retained

        # Review only needs the engineering/export mapping. Text, relations,
        # value tables and pricing have dedicated workflow pages and are therefore
        # deliberately not rebuilt here. Avoiding those generators removes a large
        # amount of Access/MDB work from every Review refresh.
        review_tables = (
            "tCOMd_CodeScheme", "tCOMd_Class", "tCOMd_Property",
            "tCOMd_PropValue", "tCOMd_Article", "tCOMd_ArticleClass",
            "tCOMd_ArtBase",
        )
        protos = {t: self._prototype(template, t) for t in review_tables}
        sequence = self._build_review(
            preview_snapshot, package_id, comgroup_id, series_id, protos, result
        )
        result.template = kind
        result.mdb_path = str(template)
        result.preview_rows = {table: rows for table, rows in sequence if rows}
        result.ok = result.error is None
        return result

    def _material_map_id(
        self, mdb: Path, package_id: Any, map_name: str,
        rows: list[dict[str, Any]] | None = None,
    ) -> Any:
        """Resolve an existing package material map; do not invent material definitions.

        ``rows`` may supply an already-read ``tCOMd_Val2MatMap``."""
        if rows is not None:
            return next((
                r.get("com_Val2MatMapID") for r in rows
                if str(r.get("com_PackageID")) == str(package_id)
                and str(r.get("com_Val2MatMapName") or "").casefold() == str(map_name or "").casefold()), None)
        safe_name = str(map_name or "").replace("'", "''")
        rows = self.context.mdb_service.read_table(
            mdb,
            "SELECT TOP 1 com_Val2MatMapID FROM tCOMd_Val2MatMap "
            f"WHERE com_PackageID = {package_id} AND com_Val2MatMapName = '{safe_name}'",
        )
        return rows[0].get("com_Val2MatMapID") if rows else None

    def _template_table_names(self, mdb: Path) -> list[str]:
        """Return the retained template tables needed by Review.

        Review is a generation checkpoint, not a full Access database browser.
        Discovering every user table through MSysObjects and reading every
        retained row made each preview pay the cost of the entire template.
        Keep the initial preview bounded to the package/manufacturer
        infrastructure exposed by the technical dialog.
        """
        return [
            "tCOMd_ComGroup",
            "tCOMd_Package",
            "tCOMd_Manufacturer",
            "tCOMd_DistributionRegion",
            "tCOMd_OfmlType",
            "tCOMd_PriceList2",
            "tCOMd_DistributionRegionPriceList",
        ]
    def _safe_template_table(
        self, mdb: Path, table: str
    ) -> list[dict[str, Any]]:
        """Read retained template infrastructure for Review; a missing optional
        table must not prevent MDB generation or Review."""
        try:
            return self.context.mdb_service.read_table(mdb, f"SELECT * FROM [{table}]")
        except Exception:
            return []

    # -- Template selection ---------------------------------------------

    def _template_kind(self, snapshot: Snapshot, template_kind: str | None) -> str:
        """The requested or stored template family, else one inferred from the product.

        A Knoll manufacturer always selects the Knoll template: Herman Miller
        template data is never substituted for it.
        """
        kind = template_kind or snapshot.generation_template
        if not kind:
            manufacturer = str(getattr(snapshot, "export_manufacturer_override", "") or "")
            kind = ("knoll" if manufacturer.strip().casefold() in {"kno", "knoll"}
                    else self._infer_template(snapshot.product))
        kind = kind.strip().lower()
        return _TEMPLATE_ALIASES.get(kind, kind)

    @staticmethod
    def _infer_template(product) -> str:
        """Pick 'tables' when the product reads as desking/tables, else 'seating'."""
        text = f"{product.category} {product.range_name} {product.name}".lower()
        return "tables" if any(k in text for k in _TABLES_KEYWORDS) else "seating"

    # -- Prototype rows -------------------------------------------------

    def _prototype(self, mdb: Path, table: str) -> dict[str, Any]:
        """Read one existing row as a boilerplate template: drop the autonumber
        PK and any ``sys_tmp*`` scratch columns so the remaining NOT-NULL
        manufacturer defaults can seed each new row. Empty when the table has no
        rows (then the builder supplies every required column itself)."""
        rows = self.context.mdb_service.read_table(mdb, f"SELECT TOP 1 * FROM [{table}]")
        if not rows:
            return {}
        return self._as_prototype(rows[0], table)

    @staticmethod
    def _as_prototype(row: dict[str, Any], table: str) -> dict[str, Any]:
        proto = dict(row)
        proto.pop(_PK.get(table, ""), None)
        for col in [c for c in proto if c.startswith("sys_tmp")]:
            proto.pop(col, None)
        return proto

    @staticmethod
    def _row(proto: dict[str, Any], computed: dict[str, Any]) -> dict[str, Any]:
        """A new row: manufacturer boilerplate (prototype) overlaid with the
        computed columns (which always win, so no stale foreign keys survive)."""
        return {**proto, **computed}

    # -- Row assembly ---------------------------------------------------

    def _build_review(
        self,
        snapshot: Snapshot,
        package_id: Any,
        comgroup_id: Any,
        series_id: str,
        protos: dict[str, dict[str, Any]],
        result: OcdExportResult, selected_article_ids: set[str] | None = None,
    ) -> list[tuple[str, list[dict[str, Any]]]]:
        """Build only the data Review owns.

        Review is the final engineering/export-mapping checkpoint. Text,
        relation, value-table and pricing data are validated in their own
        workflows, so rebuilding them here only adds MDB/Access work without
        adding useful Review information.
        """
        xocd = self.context.xocd_export_service
        classes = self._mdb_export_classes(snapshot)
        codes = xocd._value_code_map(snapshot)
        digits = xocd._value_lengths(snapshot)
        base_codes = xocd._base_codes(snapshot, selected_article_ids)
        token_by_base = xocd._group_token_by_base(snapshot, classes)

        scheme_rows, scheme_index, scheme_by_code = self._code_schemes(
            snapshot, package_id, base_codes, classes, codes,
            protos["tCOMd_CodeScheme"],
        )
        class_rows, class_index = self._classes(
            classes, package_id, protos["tCOMd_Class"]
        )
        # No text generation is needed for Review. The property text reference
        # is intentionally empty; Text workflow owns tCOMd_Text validation.
        property_rows, prop_index = self._properties(
            snapshot, classes, class_index, {}, digits, {},
            protos["tCOMd_Property"],
        )
        # No relation-object generation is needed for Review. Relation workflow
        # owns those records; PropValue still exposes the current value mapping.
        propvalue_rows = self._property_values(
            snapshot, classes, prop_index, {}, {}, codes,
            protos["tCOMd_PropValue"],
        )
        article_rows, article_index = self._articles(
            base_codes, comgroup_id, package_id, {}, scheme_index,
            scheme_by_code, protos["tCOMd_Article"],
        )
        articleclass_rows = self._article_classes(
            base_codes, token_by_base, classes, article_index, class_index,
            protos["tCOMd_ArticleClass"], snapshot=snapshot,
            class_links=(class_links_by_base(snapshot, xocd.base_code_entries(snapshot))
                         if getattr(snapshot, "article_class_ids", None) else {}),
        )
        artbase_rows = self._artbase(
            snapshot, article_index, classes, codes, protos["tCOMd_ArtBase"]
        )

        sequence = [
            ("tCOMd_CodeScheme", scheme_rows),
            ("tCOMd_Class", class_rows),
            ("tCOMd_Property", property_rows),
            ("tCOMd_PropValue", propvalue_rows),
            ("tCOMd_Article", article_rows),
            ("tCOMd_ArticleClass", articleclass_rows),
            ("tCOMd_ArtBase", artbase_rows),
        ]
        for table, rows in sequence:
            if rows:
                result.table_counts[table] = len(rows)
        return sequence

    def _build(
        self, snapshot: Snapshot, package_id: Any, comgroup_id: Any,
        series_id: str, protos: dict[str, dict[str, Any]],
        price_lists: dict[str, dict[str, Any]], material_map_id: Any,
        result: OcdExportResult, selected_article_ids: set[str] | None = None,
    ) -> list[tuple[str, list[dict[str, Any]]]]:
        """Assemble every ``tCOMd_`` insert batch, parent tables first.

        ``selected_article_ids`` limits the base articles (``None`` = all)."""
        xocd = self.context.xocd_export_service
        # Export-only class copies: properties unticked in Class Creation ("Export MDB")
        # are left out. With no overrides this is the live class list, as before.
        classes = self._mdb_export_classes(snapshot)
        codes = xocd._value_code_map(snapshot)
        digits = xocd._value_lengths(snapshot)
        base_codes = xocd._base_codes(snapshot, selected_article_ids)
        token_by_base = xocd._group_token_by_base(snapshot, classes)

        text_rows, text_index = self._text(snapshot, package_id, protos["tCOMd_Text"])
        entity_bindings: dict[str, Any] = {}
        (
            relobj_rows,
            relation_rows,
            relobjrel_rows,
            property_relobj,
            value_relobj,
        ) = self._relations(snapshot, package_id, protos, entity_bindings)
        if entity_bindings.get("conflicts"):
            # Never guess which object an Article/ArticleClass should carry.
            result.error = "Relation binding conflict: " + "; ".join(
                message for _, message in entity_bindings["conflicts"]
            )
        scheme_rows, scheme_index, scheme_by_code = self._code_schemes(
            snapshot, package_id, base_codes, classes, codes, protos["tCOMd_CodeScheme"]
        )
        class_rows, class_index = self._classes(classes, package_id, protos["tCOMd_Class"])
        property_rows, prop_index = self._properties(
            snapshot, classes, class_index, text_index, digits,
            property_relobj, protos["tCOMd_Property"]
        )
        scoped_conflicts: list = list(entity_bindings.get("value_conflicts") or [])
        base_of = {str(a): str(b) for a, b in xocd.base_code_entries(snapshot) if str(b or "").strip()}
        scoped_value_relobj = scoped_value_resolver(
            snapshot, token_by_base, base_of, entity_bindings.get("unscoped_value") or {},
            entity_bindings.get("scoped_value") or {}, scoped_conflicts)
        propvalue_rows = self._property_values(
            snapshot, classes, prop_index, text_index, value_relobj, codes,
            protos["tCOMd_PropValue"], scoped_value_relobj
        )
        if scoped_conflicts and not result.error:
            result.error = "Relation binding conflict: " + "; ".join(m for _, m in scoped_conflicts)
        article_rows, article_index = self._articles(
            base_codes, comgroup_id, package_id, text_index, scheme_index,
            scheme_by_code, protos["tCOMd_Article"], entity_bindings.get("article"),
            self._article_text_keys(snapshot, base_codes, text_index),
        )
        articleclass_rows = self._article_classes(
            base_codes, token_by_base, classes, article_index, class_index,
            protos["tCOMd_ArticleClass"], entity_bindings.get("article_class"),
            snapshot=snapshot,
            class_links=class_links_by_base(snapshot, xocd.base_code_entries(snapshot)),
        )
        artbase_rows = self._artbase(snapshot, article_index, classes, codes, protos["tCOMd_ArtBase"])
        package2mat_rows, article2mat_rows = self._material_mappings(
            snapshot, classes, base_codes, article_index, package_id,
            material_map_id, protos["tCOMd_Package2Mat"], protos["tCOMd_Article2Mat"]
        )
        table_rows, column_rows, line_rows = self._value_tables(snapshot, package_id)
        price_rows, global_rows = self._prices(
            snapshot, article_index, price_lists, package_id, text_index,
            protos["tCOMd_Price"], protos["tCOMd_GlobalPrice"]
        )

        sequence: list[tuple[str, list[dict[str, Any]]]] = [
            ("tCOMd_Text", text_rows),
            ("tCOMd_RelObj", relobj_rows),
            ("tCOMd_Relation", relation_rows),
            ("tCOMd_CodeScheme", scheme_rows),
            ("tCOMd_Class", class_rows),
            ("tCOMd_Property", property_rows),
            ("tCOMd_PropValue", propvalue_rows),
            ("tCOMd_Article", article_rows),
            ("tCOMd_ArticleClass", articleclass_rows),
            ("tCOMd_ArtBase", artbase_rows),
            ("tCOMd_Package2Mat", package2mat_rows),
            ("tCOMd_Article2Mat", article2mat_rows),
            ("tCOMd_RelObjRel", relobjrel_rows),
            ("tCOMd_Table", table_rows),
            ("tCOMd_TableColumn", column_rows),
            ("tCOMd_TableLine", line_rows),
            ("tCOMd_Price", price_rows),
            ("tCOMd_GlobalPrice", global_rows),
        ]
        for table, rows in sequence:
            if rows:
                result.table_counts[table] = len(rows)
        return sequence

    # -- Text -----------------------------------------------------------

    def _text(
        self, snapshot: Snapshot, package_id: Any, proto: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[tuple[str, str], int]]:
        """tCOMd_Text rows + ``{(type_code, name): id}`` index. Includes ``price``
        text blocks (one per option a surcharge price references, named by the
        option id) so upcharge price rows can carry their surcharge label - the
        golden pattern (base rows carry no text)."""
        blocks = self.context.engineering_text_service.ensure_text_blocks(snapshot)
        rows: list[dict[str, Any]] = []
        index: dict[tuple[str, str], int] = {}
        tid = 0
        # Only write language columns that actually exist in the destination
        # MDB template. This preserves every imported language without inventing
        # Access columns that the target schema does not contain.
        language_columns = {
            str(column)[len("com_Text_1_"):].strip().lower(): column
            for column in proto
            if str(column).lower().startswith("com_text_1_")
            and str(column)[len("com_Text_1_"):].strip()
        }
        languages = self.context.engineering_text_service.languages_for_blocks(blocks)
        for block in blocks:
            tid += 1
            index[(block.type_code, block.name)] = tid
            values = {
                "com_TextID": tid,
                "com_TextName": block.name,
                "com_TextTypeCode": _TEXT_TYPE_OCD.get(block.type_code, block.type_code),
                "com_PackageID": package_id,
            }
            for language, column in language_columns.items():
                values[column] = block.get_language(language) or None
            rows.append(self._row(proto, values))
        # ensure_text_blocks already derives one ``price`` block per surcharge
        # option (same label); only add one for an option it did not cover, so a
        # name never gets two rows and the link points at the single row.
        for option_id, en in self._price_text_map(snapshot).items():
            if ("price", option_id) in index:
                continue
            tid += 1
            index[("price", option_id)] = tid
            price_values = {
                "com_TextID": tid, "com_TextName": option_id,
                "com_TextTypeCode": "price", "com_PackageID": package_id,
            }
            for language, column in language_columns.items():
                price_values[column] = en or None if language == "en" else None
            rows.append(self._row(proto, price_values))
        return rows, index

    def _price_text_map(self, snapshot: Snapshot) -> dict[str, str]:
        """``{option_id: label}`` for every option referenced by a surcharge
        (``=``) price record - the source of the ``price`` text blocks that
        upcharge rows link to. The label is the option's own name (the closest
        snapshot source for the golden "Surcharge <option>" text). Option names
        come from the PDM-loaded snapshot; amounts stay in the price records."""
        from services.price_text_blocks import snapshot_option_names, surcharge_label

        opt_name = snapshot_option_names(snapshot, self.context)
        out: dict[str, str] = {}
        for rec in snapshot.price_records:
            vc = rec.variant_condition or ""
            if "=" not in vc:
                continue
            _, option_id, _ = self.context.price_update_service._lookup_key(
                bool(getattr(rec, "is_global", False)), rec.article_code or "", vc)
            if option_id and option_id not in out:
                out[option_id] = surcharge_label(opt_name.get(option_id, ""), option_id)
        return out

    @staticmethod
    def _property_text_id(index: dict[tuple[str, str], int], name: str) -> int | None:
        """Text id for a property/option text block, trying both type codes."""
        return index.get(("property", name)) or index.get(("option", name))

    # -- Relations ------------------------------------------------------

    @staticmethod
    def _relation_name(name: str) -> str:
        """MDB relation name: insert an ``A`` after the domain letter
        (``A_Code_Type`` -> ``AA_Code_Type``, ``B_X`` -> ``BA_X``)."""
        return default_relation_name(name)

    def _relations(
        self, snapshot: Snapshot, package_id: Any, protos: dict[str, dict[str, Any]],
        entity_bindings: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, int], dict[str, int]]:
        """tCOMd_RelObj + tCOMd_Relation + tCOMd_RelObjRel rows and the
        ``{value_id: relobj_id}`` back-reference for value preconditions.

        When ``entity_bindings`` is given it is filled with the Article /
        ArticleClass ``com_RelObjID`` maps (``article``: code -> id,
        ``article_class``: (code, class) -> id) and any binding ``conflicts``."""
        # Preserve relation objects already imported or edited in the active
        # snapshot. Derive canonical relations only when the snapshot has none.
        relation_objects = self.context.engineering_relation_service.ensure_relation_objects(snapshot)
        obj_rows: list[dict[str, Any]] = []
        rel_rows: list[dict[str, Any]] = []
        relrel_rows: list[dict[str, Any]] = []
        property_relobj: dict[str, int] = {}
        value_relobj: dict[str, int] = {}

        # Imported MDB identities are authoritative. RelObjID and RelationID
        # are independent keys; one relation object may also have multiple
        # tCOMd_RelObjRel links.
        def _numeric_id(value: Any) -> int | None:
            text = str(value or "").strip()
            if not text:
                return None
            try:
                number = int(float(text))
            except (TypeError, ValueError):
                return None
            return number if number > 0 else None

        used_obj_ids: set[int] = set()
        used_relation_ids: set[int] = set()
        obj_ids: dict[str, int] = {}
        relation_ids: dict[str, int] = {}
        reserved_obj_ids = {
            value
            for value in (_numeric_id(getattr(rel, "rel_obj_id", "")) for rel in relation_objects)
            if value is not None
        }
        reserved_relation_ids = {
            value
            for value in (_numeric_id(getattr(rel, "relation_id", "")) for rel in relation_objects)
            if value is not None
        }
        next_obj_id = 1
        next_relation_id = 1

        def _bindings(rel, singular: str, plural: str) -> list[str]:
            values = [str(value) for value in (getattr(rel, plural, []) or []) if str(value)]
            scalar = str(getattr(rel, singular, "") or "")
            if scalar and scalar not in values:
                values.insert(0, scalar)
            return values

        for rel in relation_objects:
            raw_obj_id = str(getattr(rel, "rel_obj_id", "") or "").strip()
            obj_key = relation_object_key(rel)  # imported id, else the object name
            obj_id = obj_ids.get(obj_key)
            if obj_id is None:
                obj_id = _numeric_id(raw_obj_id)
                if obj_id is None or obj_id in used_obj_ids:
                    while next_obj_id in used_obj_ids or next_obj_id in reserved_obj_ids:
                        next_obj_id += 1
                    obj_id = next_obj_id
                    next_obj_id += 1
                used_obj_ids.add(obj_id)
                obj_ids[obj_key] = obj_id
                obj_rows.append(self._row(protos["tCOMd_RelObj"], {
                    "com_RelObjID": obj_id,
                    "com_RelObjName": rel.name,
                    "com_PackageID": package_id,
                }))

            raw_relation_id = str(getattr(rel, "relation_id", "") or "").strip()
            relation_key = raw_relation_id or f"generated:{id(rel)}"
            relation_id = relation_ids.get(relation_key)
            if relation_id is None:
                relation_id = _numeric_id(raw_relation_id)
                if relation_id is None or relation_id in used_relation_ids:
                    while next_relation_id in used_relation_ids or next_relation_id in reserved_relation_ids:
                        next_relation_id += 1
                    relation_id = next_relation_id
                    next_relation_id += 1
                used_relation_ids.add(relation_id)
                relation_ids[relation_key] = relation_id
                rel_rows.append(self._row(protos["tCOMd_Relation"], {
                    "com_RelationID": relation_id,
                    "com_RelationName": rel.relation_name or self._relation_name(rel.name),
                    "com_RelationBody": rel.body or "",
                    "com_PackageID": package_id,
                }))

            relrel_rows.append(self._row(protos["tCOMd_RelObjRel"], {
                "com_RelObjRelID": len(relrel_rows) + 1,
                "com_RelObjID": obj_id,
                "com_RelationID": relation_id,
                "com_RelObjTypeCode": rel.type_code,
                "com_RelObjDomainCode": rel.domain,
                "com_RelationOrder": rel.order,
            }))

            property_bindings = _bindings(rel, "", "property_ids")
            if not _bindings(rel, "value_id", "value_ids"):
                property_id = str(getattr(rel, "property_id", "") or "")
                if property_id and property_id not in property_bindings:
                    property_bindings.append(property_id)
            for property_id in property_bindings:
                property_relobj.setdefault(property_id, obj_id)
            for value_id in _bindings(rel, "value_id", "value_ids"):
                value_relobj.setdefault(value_id, obj_id)

        if entity_bindings is not None:
            # Class-scoped value bindings + conflicting value bindings (never last-writer-wins).
            scoped_map: dict = {}
            value_conflicts: list = []
            unscoped_map: dict = {}
            collect_value_bindings(
                relation_objects, lambda r: obj_ids.get(relation_object_key(r)),
                unscoped_map, scoped_map, value_conflicts)
            entity_bindings["scoped_value"] = scoped_map
            entity_bindings["value_conflicts"] = value_conflicts
            entity_bindings["unscoped_value"] = unscoped_map
            # Same object identity as the grouping above (relation_object_key).
            articles, article_classes, conflicts = resolve_entity_bindings(relation_objects)
            entity_bindings["article"] = {
                code: obj_ids[key] for code, key in articles.items() if key in obj_ids
            }
            entity_bindings["article_class"] = {
                pair: obj_ids[key] for pair, key in article_classes.items() if key in obj_ids
            }
            entity_bindings["conflicts"] = conflicts

        return obj_rows, rel_rows, relrel_rows, property_relobj, value_relobj


    # -- Code schemes ---------------------------------------------------

    def _code_schemes(
        self, snapshot: Snapshot, package_id: Any, base_codes: list[str],
        classes: list, codes: dict[str, str], proto: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, str]]:
        """tCOMd_CodeScheme rows, ``{scheme_name: id}`` and ``{article_code:
        scheme_name}``. The body is ``@`` per base-code character plus a
        ``<Class>:<Property>`` token per coded config/option property, space
        tokens between them - the manufacturer's code-scheme grammar."""
        pv_by: dict[str, list] = {}
        for pv in snapshot.property_values:
            pv_by.setdefault(str(pv.property_id), []).append(pv)
        ov_by: dict[str, list] = {}
        for ov in snapshot.option_values:
            ov_by.setdefault(str(ov.option_id), []).append(ov)

        prop_tokens: list[str] = []
        for cls in classes:
            if cls.name.lower().endswith("visual"):
                continue
            for a in cls.properties:
                values = pv_by.get(a.property_id) or ov_by.get(a.property_id) or []
                if any(codes.get(str(v.id)) for v in values):
                    prop_tokens.append(f"{cls.name}:{XocdExportService._prop_ident(a.property_name)}")
        tokens: list[str] = []
        for i, tok in enumerate(prop_tokens):
            if i:
                tokens.append(" ")
            tokens.append(tok)

        rows: list[dict[str, Any]] = []
        index: dict[str, int] = {}
        scheme_by_code: dict[str, str] = {}
        for code in base_codes:
            scheme_by_code[code] = code
            if code in index:
                continue
            scheme_id = len(index) + 1
            index[code] = scheme_id
            body = ",".join(["@"] * len(code) + tokens)
            rows.append(self._row(proto, {
                "com_CodeSchemeID": scheme_id, "com_CodeSchemeName": code,
                "com_CodeSchemeBody": body, "com_PackageID": package_id,
            }))
        return rows, index, scheme_by_code

    # -- Classes / properties / values ----------------------------------

    @staticmethod
    def _mdb_export_classes(snapshot: Snapshot) -> list:
        """Return export-only class copies with unchecked properties removed.

        The live Engineering classes are never mutated. Missing overrides default
        to True so existing projects export exactly as before.
        """
        from services.class_export_selection import export_enabled_classes

        return export_enabled_classes(snapshot, snapshot.engineering.classes)

    def _classes(
        self, classes: list, package_id: Any, proto: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        """tCOMd_Class rows + ``{class.id: com_ClassID}`` index."""
        rows: list[dict[str, Any]] = []
        index: dict[str, int] = {}
        for cid, cls in enumerate(classes, start=1):
            index[str(cls.id)] = cid
            rows.append(self._row(proto, {
                "com_ClassID": cid, "com_ClassName": cls.name, "com_PackageID": package_id,
            }))
        return rows, index

    def _properties(
        self, snapshot: Snapshot, classes: list, class_index: dict[str, int],
        text_index: dict[tuple[str, str], int], digits: dict[str, int],
        property_relobj: dict[str, int], proto: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], dict[tuple[str, str], int]]:
        """tCOMd_Property rows + ``{(class_id, property_id): com_PropertyID}`` index.

        A source property may sit in several classes (one per base article), and each class owns
        its own exported property row, so the index is keyed by the class as well.

        ``com_PropName`` is the normalized identifier so relations and the code
        scheme reference the same token; ``com_PropDigits`` is the max value-code
        length so the property accepts its values."""
        rows: list[dict[str, Any]] = []
        index: dict[tuple[str, str], int] = {}
        pid = 0
        for cls in classes:
            class_pk = class_index[str(cls.id)]
            for position, a in enumerate(cls.properties):
                pid += 1
                index[(str(cls.id), str(a.property_id))] = pid
                prop_key = XocdExportService._prop_ident(a.property_name)
                source_prop = next(
                    (p for p in snapshot.properties if str(p.id) == str(a.property_id)),
                    None,
                )
                prop_info_prefix = self.context.material_picking_service.prop_info_pic_prefix(
                    snapshot,
                    a.property_name,
                    str(getattr(source_prop, "code", "") or ""),
                )
                scope = "RG" if (a.usage or "").lower().startswith("g") else "C"
                text_id = self._property_text_id(
                    text_index, a.text_block or text_block_name(a.property_name)
                )
                width = required_digits(declared=digits.get(a.property_id, 0), width=getattr(a, "width", 0))
                rows.append(self._row(proto, {
                    **explicit_defaults(proto, PROPERTY_DEFAULTS),
                    "com_PropertyID": pid, "com_ClassID": class_pk,
                    "com_PropName": prop_key, "com_PropTypeCode": (a.type or "C")[:1] or "C",
                    "com_PropScopeCode": scope, "com_PropPosition": 100 + position * 10,
                    "com_TextID": text_id, "com_RelObjID": property_relobj.get(str(a.property_id)), "com_HintTextID": None,
                    "com_PropDigits": width, "com_PropDecDigits": 0,
                    "com_PropInfoPicPrefix": prop_info_prefix,
                }))
        return rows, index

    def _material_mappings(
        self,
        snapshot: Snapshot,
        classes: list,
        base_codes: list[str],
        article_index: dict[str, int],
        package_id: Any,
        material_map_id: Any,
        package_proto: dict[str, Any],
        article_proto: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Build package/article material-selection links from ProgInfo rules."""
        if material_map_id in (None, ""):
            return [], []

        prop_ids = {
            str(a.property_id)
            for cls in classes
            for a in cls.properties
        }
        source_props = [p for p in snapshot.properties if str(p.id) in prop_ids]
        mapped = self.context.material_picking_service.mapped_properties(
            snapshot, source_props
        )
        if not mapped:
            return [], []

        package_rows: list[dict[str, Any]] = []
        article_rows: list[dict[str, Any]] = []
        for pos, (prop, _prefix, _map_name) in enumerate(mapped, start=1):
            prop_name = XocdExportService._prop_ident(
                str(getattr(prop, "name", "") or "")
            )
            package_rows.append(self._row(package_proto, {
                "com_Package2MatID": pos,
                "com_PackageID": package_id,
                "com_Pos": 100 + (pos - 1) * 10,
                "com_PropName": prop_name,
                "geo_MaterialCategory": None,
                "com_Val2MatMapID": material_map_id,
                "com_StatusInfoID": 1,
            }))

        row_id = 0
        for code in base_codes:
            article_id = article_index.get(code)
            if article_id is None:
                continue
            for pos, (prop, _prefix, _map_name) in enumerate(mapped, start=1):
                row_id += 1
                prop_name = XocdExportService._prop_ident(
                    str(getattr(prop, "name", "") or "")
                )
                article_rows.append(self._row(article_proto, {
                    "com_Article2MatID": row_id,
                    "com_ArticleID": article_id,
                    "com_Pos": 100 + (pos - 1) * 10,
                    "com_PropName": prop_name,
                    "geo_MaterialCategory": None,
                    "com_Val2MatMapID": material_map_id,
                    "com_StatusInfoID": 1,
                }))
        return package_rows, article_rows

    def _property_values(
        self, snapshot: Snapshot, classes: list, prop_index: dict[tuple[str, str], int],
        text_index: dict[tuple[str, str], int], value_relobj: dict[str, int],
        codes: dict[str, str], proto: dict[str, Any], resolve_relobj=None,
    ) -> list[dict[str, Any]]:
        """tCOMd_PropValue rows (one per unique value code per property).

        ``resolve_relobj(class, value id)`` (class-scoped aware) replaces the flat
        ``value_relobj`` lookup when given."""
        # Values live flat on the snapshot, grouped by their parent id.
        values_by: dict[str, list] = {}
        for pv in snapshot.property_values:
            values_by.setdefault(str(pv.property_id), []).append(pv)
        for ov in snapshot.option_values:
            values_by.setdefault(str(ov.option_id), []).append(ov)

        rows: list[dict[str, Any]] = []
        vid = 0
        for cls in classes:
            for a in cls.properties:
                # Free-text (T) properties take no enumerated values.
                if (a.type or "").strip().upper().startswith("T"):
                    continue
                prop_pk = prop_index.get((str(cls.id), str(a.property_id)))
                if prop_pk is None:
                    continue
                values = values_by.get(str(a.property_id), [])
                values = collapse_duplicate_values(values, lambda v: codes.get(str(v.id), ""))
                seen_codes: set[str] = set()
                position = 0
                for value in values:
                    code = codes.get(str(value.id), "")
                    if not code or code in seen_codes:
                        continue
                    seen_codes.add(code)
                    vid += 1
                    text_id = next((
                        text_index[(kind, name)]
                        for name in [f"{text_block_name(a.property_name)}_{code}",
                                     *value_text_names(a, str(value.id), code)]
                        for kind in ("propvalue", "optionvalue") if (kind, name) in text_index), None)
                    rows.append(self._row(proto, {
                        **explicit_defaults(proto, VALUE_DEFAULTS),
                        "com_ValueID": vid, "com_PropertyID": prop_pk,
                        "com_PropValPosition": 100 + position * 10,
                        "com_PropValOpCodeFrom": "EQ", "com_PropValueFrom": code,
                        "com_TextID": text_id,
                        "com_RelObjID": (resolve_relobj(cls, str(value.id)) if resolve_relobj
                                         else value_relobj.get(str(value.id))),
                        "com_PropValIsDefault": False,
                    }))
                    position += 1
        return rows

    # -- Articles / bindings / artbase ----------------------------------

    def _articles(
        self, base_codes: list[str], comgroup_id: Any, package_id: Any,
        text_index: dict[tuple[str, str], int], scheme_index: dict[str, int],
        scheme_by_code: dict[str, str], proto: dict[str, Any],
        article_relobj: dict[str, int] | None = None,
        text_keys: dict[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        """tCOMd_Article rows (one per base article) + ``{code: com_ArticleID}``.

        ``text_keys`` maps a base code to the key its article text block is stored under
        when that differs from the base code (see :meth:`_article_text_keys`)."""
        rows: list[dict[str, Any]] = []
        index: dict[str, int] = {}
        article_relobj = article_relobj or {}
        text_keys = text_keys or {}
        for aid, code in enumerate(base_codes, start=1):
            index[code] = aid
            scheme_pk = scheme_index.get(scheme_by_code.get(code, ""))
            rows.append(self._row(proto, {
                "com_ArticleID": aid, "com_ArticleCode": code, "com_ArticleTypeCode": "C",
                "com_ComGroupID": comgroup_id, "com_PackageID": package_id,
                "com_CodeSchemeID": scheme_pk, "com_RelObjID": article_relobj.get(code),
                "com_ShortTextID": text_index.get(("artshort", text_keys.get(code, code))),
                "com_LongTextID": text_index.get(("artlong", text_keys.get(code, code))),
                "com_Discountable": True, "com_OrderUnitCode": "C62",
            }))
        return rows, index

    def _article_text_keys(
        self, snapshot: Snapshot, base_codes: list[str],
        text_index: dict[tuple[str, str], int],
    ) -> dict[str, str]:
        """``{base: text key}`` for bases whose article text is not stored under the base.

        Text blocks are keyed by ``member.reduced_article or article.code``; the article
        row's base is resolved price-base first (``base_code_entries``). When the two
        differ the base has no block of its own, so its text is found through the
        member's key. A block stored under the base code always wins."""
        entries = self.context.xocd_export_service.base_code_entries(snapshot)
        code_by_id = {str(a.id): a.code for a in snapshot.articles if a.code}
        members = [m for family in snapshot.engineering.families for m in family.members]
        wanted = set(base_codes)

        def has_text(key: str) -> bool:
            return ("artshort", key) in text_index or ("artlong", key) in text_index

        keys: dict[str, str] = {}
        for (_article_id, base), member in zip(entries, members):
            if base not in wanted or base in keys or has_text(base):
                continue
            legacy = (getattr(member, "reduced_article", "") or "").strip() or code_by_id.get(
                str(getattr(member, "article_id", "")), "")
            if legacy and has_text(legacy):
                keys[base] = legacy
        return keys

    def _article_classes(
        self, base_codes: list[str], token_by_base: dict[str, str], classes: list,
        article_index: dict[str, int], class_index: dict[str, int], proto: dict[str, Any],
        articleclass_relobj: dict[tuple[str, str], int] | None = None,
        *, snapshot: Snapshot | None = None,
        class_links: dict[str, list[str]] | None = None,
    ) -> list[dict[str, Any]]:
        """tCOMd_ArticleClass rows: bind each base article to its classes
        (see ``export_foundation.classes_for_base``)."""
        rows: list[dict[str, Any]] = []
        articleclass_relobj = articleclass_relobj or {}
        acid = 0
        for code in base_codes:
            article_pk = article_index.get(code)
            if article_pk is None:
                continue
            order = 100
            for cls in classes_for_base(snapshot, code, classes, token_by_base, class_links):
                acid += 1
                rows.append(self._row(proto, {
                    "com_ArticleClassID": acid, "com_ArticleID": article_pk,
                    "com_ClassID": class_index[str(cls.id)], "com_ArticleClassOrder": order,
                    "com_RelObjID": articleclass_relobj.get((code, cls.name)),
                    "com_TextID": None,
                }))
                order += 10
        return rows

    def _artbase(
        self, snapshot: Snapshot, article_index: dict[str, int], classes: list,
        codes: dict[str, str], proto: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """tCOMd_ArtBase rows: per-article allowed value restrictions."""
        art_base = self.context.engineering_artbase_service.build_art_base(snapshot)
        if not art_base:
            return []
        # Property id -> (class name, normalized property name) for the restriction.
        prop_meta: dict[str, tuple[str, str]] = {}
        for cls in classes:
            for a in cls.properties:
                prop_meta[str(a.property_id)] = (cls.name, XocdExportService._prop_ident(a.property_name))
        rows: list[dict[str, Any]] = []
        abid = 0
        seen: set[tuple] = set()
        for base_code, prop_values in art_base.items():
            article_pk = article_index.get(base_code)
            if article_pk is None:
                continue
            for prop_id, value_ids in prop_values.items():
                meta = prop_meta.get(str(prop_id))
                if meta is None:
                    continue
                class_name, prop_name = meta
                for value_id in value_ids:
                    code = codes.get(str(value_id), "")
                    key = (article_pk, class_name, prop_name, code)
                    if not code or key in seen:
                        continue
                    seen.add(key)
                    abid += 1
                    rows.append(self._row(proto, {
                        "com_ArtBaseID": abid, "com_ArticleID": article_pk,
                        "com_ClassName": class_name, "com_PropName": prop_name,
                        "com_PropValue": code,
                    }))
        return rows

    # -- Value combination tables ---------------------------------------

    def _value_tables(
        self, snapshot: Snapshot, package_id: Any
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """tCOMd_Table / tCOMd_TableColumn / tCOMd_TableLine rows. These tables
        are empty in the template, so every required column is set explicitly."""
        svc = self.context.engineering_value_table_service
        table_rows: list[dict[str, Any]] = []
        column_rows: list[dict[str, Any]] = []
        line_rows: list[dict[str, Any]] = []
        tid = cid = lid = 0
        for table in svc.ensure_value_tables(snapshot):
            tid += 1
            table_rows.append({
                "com_TableID": tid, "com_TableName": table.name,
                "com_PackageID": package_id, "com_StatusInfoID": 1,
            })
            col_id_of: dict[str, int] = {}
            for position, name in enumerate(table.property_names):
                cid += 1
                col_id_of[name] = cid
                column_rows.append({
                    "com_TableColumnID": cid, "com_TableID": tid,
                    "com_ColumnName": name, "com_ColumnPosition": 100 + position * 10,
                })
            for line_nr, line in enumerate(table.lines, start=1):
                for name in table.property_names:
                    cell = line.get(name)
                    if cell is None:
                        continue
                    values = cell if isinstance(cell, list) else [cell]
                    for value in values:
                        lid += 1
                        line_rows.append({
                            "com_TableLineID": lid, "com_TableColumnID": col_id_of[name],
                            "com_TableLineNr": line_nr, "com_TableLineValue": str(value),
                        })
        return table_rows, column_rows, line_rows

    # -- Prices ---------------------------------------------------------

    def _price_lists_by_currency(
        self, mdb: Path, snapshot: Snapshot | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Resolve the price list driving each currency price rows."""
        bridge_ymd = self.context.price_update_service._bridge_ymd
        out: dict[str, dict[str, Any]] = {}
        if rows is None:
            rows = self.context.mdb_service.read_table(
                mdb, "SELECT com_PriceListID, com_PriceListLabel, sys_ISOCurrencyCode, "
                     "com_PriceValidFrom, com_PriceValidTo FROM tCOMd_PriceList2")
        for r in rows:
            label = str(r.get("com_PriceListLabel") or "")
            ccy = str(r.get("sys_ISOCurrencyCode") or "").upper()
            if not ccy or "NOPRICE" in label.upper() or ccy in out:
                continue
            date_to = bridge_ymd(r.get("com_PriceValidTo")) or _DATE_MAX
            out[ccy] = {
                "id": r["com_PriceListID"],
                "date_from": bridge_ymd(r.get("com_PriceValidFrom")) or _DATE_MIN,
                "date_to": _DATE_MAX if date_to.startswith("9999") else date_to,
            }
        for price_list in (getattr(snapshot, "price_lists", None) or []):
            ccy = (price_list.currency or "").upper()
            if not ccy or "NOPRICE" in (price_list.label or "").upper():
                continue
            out[ccy] = {
                "id": price_list.id,
                "date_from": price_list.date_from or _DATE_MIN,
                "date_to": price_list.date_to or _DATE_MAX,
            }
        return out

    def _price_list_rows(self, snapshot: Snapshot, mdb: Path) -> list[dict[str, Any]]:
        """Create MDB rows for snapshot price lists not already in the template."""
        defined = getattr(snapshot, "price_lists", None) or []
        if not defined:
            return []
        existing = self.context.mdb_service.read_table(
            mdb, "SELECT com_PriceListID FROM tCOMd_PriceList2"
        )
        existing_ids = {str(row.get("com_PriceListID") or "").upper() for row in existing}
        numeric_ids = []
        for row in existing:
            try:
                numeric_ids.append(int(row.get("com_PriceListID")))
            except (TypeError, ValueError):
                continue
        next_id = max(numeric_ids, default=0) + 1
        proto = self._prototype(mdb, "tCOMd_PriceList2")
        rows: list[dict[str, Any]] = []
        for price_list in defined:
            list_id = (price_list.id or "").strip().upper()
            if not list_id or list_id in existing_ids:
                continue
            new_id = next_id
            if list_id.isdigit() and list_id not in existing_ids:
                new_id = int(list_id)
            rows.append(self._row(proto, {
                "com_PriceListID": new_id,
                "com_PriceListLabel": (price_list.label or list_id).strip().upper(),
                "sys_ISOCurrencyCode": (price_list.currency or "").strip().upper(),
                "com_PriceValidFrom": _mdb_date_literal(price_list.date_from or _DATE_MIN),
                "com_PriceValidTo": _mdb_date_literal(price_list.date_to or _DATE_MAX),
            }))
            existing_ids.update((list_id, str(new_id)))
            next_id = max(next_id, new_id + 1)
        return rows
    def _prices(
        self, snapshot: Snapshot, article_index: dict[str, int],
        price_lists: dict[str, dict[str, Any]], package_id: Any,
        text_index: dict[tuple[str, str], int],
        price_proto: dict[str, Any], global_proto: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """tCOMd_Price + tCOMd_GlobalPrice rows from ``snapshot.price_records``.

        Each record attaches to its currency's kept price list, stamped with that
        list's validity window (or the record's own dates). Base/article records
        go to ``tCOMd_Price`` (keyed by article id); global records to
        ``tCOMd_GlobalPrice`` (keyed by package). A surcharge (``=``) row links
        ``com_TextID`` to its option's ``price`` text block (base rows carry no
        text - the golden pattern)."""
        ocd_date = XocdExportService._ocd_date
        lookup_key = self.context.price_update_service._lookup_key
        price_rows: list[dict[str, Any]] = []
        global_rows: list[dict[str, Any]] = []
        next_price = next_global = 1
        own_lists = {
            str(item.id): {"id": int(item.id) if str(item.id).isdigit() else item.id,
                           "date_from": item.date_from or _DATE_MIN, "date_to": item.date_to or _DATE_MAX}
            for item in (getattr(snapshot, "price_lists", None) or [])
        }
        for rec in snapshot.price_records:
            # An imported record stays on its own list; a computed one takes its currency's list.
            pl = (own_lists.get(str(getattr(rec, "price_list_id", "") or ""))
                  or price_lists.get((rec.currency or "").upper()))
            if pl is None:
                continue  # no template price list for this currency
            is_global = bool(getattr(rec, "is_global", False))
            _, option_id, _ = lookup_key(is_global, rec.article_code or "", rec.variant_condition or "")
            text_id = text_index.get(("price", option_id)) if option_id else None
            # A global row's own text is named after its variant condition.
            if text_id is None and is_global and not rec.text_id:
                from services.price_text_blocks import price_text_labels

                product_code = str(getattr(snapshot.product, "code", "") or "")
                name, _english = price_text_labels(rec.variant_condition or "", product_code)
                text_id = text_index.get(("price", name))
            # A working-copy row carries the MDB text id it was resolved to.
            if text_id is None and rec.price_list_id and rec.text_id.isdigit():
                text_id = int(rec.text_id)
            common = {
                "com_PriceListID": pl["id"],
                "com_VariantCondition": rec.variant_condition or "",
                "com_PriceTypeCode": "S", "com_PriceLevelCode": (rec.level or "B").strip() or "B",
                "com_PriceRuleCode": None, "com_TextID": text_id, "com_PriceValue": rec.value,
                "sys_ISOCurrencyCode": rec.currency or "", "com_PriceIndex": "",
                "com_PriceValidFrom": _mdb_date_literal(ocd_date(rec.valid_from, pl["date_from"])),
                "com_PriceValidTo": _mdb_date_literal(ocd_date(rec.valid_to, pl["date_to"])),
                "com_RoundingID": None, "com_StatusInfoID": None,
            }
            if is_global:
                global_rows.append(self._row(global_proto, {
                    "com_GlobalPriceID": next_global, "com_PackageID": package_id, **common}))
                next_global += 1
            else:
                article_id = article_index.get(rec.article_code or "")
                if article_id is None:
                    continue  # price for an article outside the export
                price_rows.append(self._row(price_proto, {
                    "com_PriceID": next_price, "com_ArticleID": article_id, **common}))
                next_price += 1
        return price_rows, global_rows
