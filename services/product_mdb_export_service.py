"""Incremental Product workflow export for package and ComGroup metadata.

This workflow owns only the product-level package/group identity fields. It
never rebuilds the MDB or changes product rows owned by later workflows.
"""
from __future__ import annotations

from typing import Any

from models.mdb_export_session import MdbExportSession
from models.snapshot import Snapshot
from services.base_service import BaseService
from services.mdb_export_foundation_service import MdbTableExportSpec


class ProductMdbExportService(BaseService):
    WORKFLOW = "product"

    def build_plan(self, snapshot: Snapshot, session: MdbExportSession):
        from services import ocd_export_service as ocd
        from services.mdb_manufacturer import (
            ManufacturerLookupError,
            manufacturer_id_for_code,
            resolve_package_manufacturer,
        )
        from services.mdb_export_foundation_service import MdbExportPlan

        plan = MdbExportPlan(self.WORKFLOW, session.mdb_path, [])
        if snapshot is None or snapshot.product is None:
            plan.errors.append("Load a product before exporting Product metadata.")
            return plan
        if not session.package_id:
            plan.errors.append("The MDB export session has no Package ID.")
            return plan

        queries = {
            "package": "SELECT * FROM tCOMd_Package",
            "group": "SELECT * FROM tCOMd_ComGroup",
        }
        try:
            rows = self.context.mdb_service.read_tables(session.mdb_path, queries)
        except Exception as exc:
            plan.errors.append(f"Could not read Product metadata tables: {exc}")
            return plan
        packages = [row for row in rows.get("package", [])
                    if str(row.get("com_PackageID")) == str(session.package_id)]
        if len(packages) != 1:
            plan.errors.append(
                f"Expected one Package row for ID {session.package_id}; found {len(packages)}."
            )
            return plan

        package = dict(packages[0])
        product = snapshot.product
        program_code = str(
            snapshot.generation_program or
            self.context.xocd_export_service.program_key(product)
        ).strip()
        series_id = str(
            snapshot.generation_series or
            self.context.xocd_export_service.series_id(product)
        ).strip()
        label = str(product.range_name or product.name or program_code)
        package_set = {
            "reg_ProgramCode": program_code,
            "reg_ProgramLabel": label,
            "com_MaterialMF": snapshot.material_manufacturer_code or ocd._MATERIAL_MANUFACTURER,
            "com_MaterialPK": snapshot.material_package_code or ocd._MATERIAL_PACKAGE,
        }
        try:
            found = resolve_package_manufacturer(
                self.context.mdb_service, session.mdb_path, [package], rows.get("group", [])
            )
            if snapshot.export_manufacturer_override.strip():
                override_id = manufacturer_id_for_code(
                    self.context.mdb_service, session.mdb_path,
                    snapshot.export_manufacturer_override,
                )
                if override_id is not None and found.layout == "A":
                    package_set["com_ManufacturerID"] = override_id
                elif override_id is not None and found.layout == "B":
                    group = next(
                        (dict(row) for row in rows.get("group", [])
                         if str(row.get("com_ComGroupID")) == str(session.comgroup_id)),
                        None,
                    )
                    if group is None:
                        plan.errors.append(
                            f"ComGroup row {session.comgroup_id} was not found."
                        )
                        return plan
                    group["com_ManufacturerID"] = override_id
                    rows["group"] = [
                        group if str(row.get("com_ComGroupID")) == str(session.comgroup_id) else row
                        for row in rows.get("group", [])
                    ]
        except ManufacturerLookupError as exc:
            plan.errors.append(str(exc))
            return plan

        package.update(package_set)
        plan.tables.append(MdbTableExportSpec(
            "tCOMd_Package", ("com_PackageID",), (package,), ("com_PackageID",)
        ))

        if session.comgroup_id is not None:
            groups = [
                dict(row) for row in rows.get("group", [])
                if str(row.get("com_ComGroupID")) == str(session.comgroup_id)
            ]
            if len(groups) != 1:
                plan.errors.append(
                    f"Expected one ComGroup row for ID {session.comgroup_id}; found {len(groups)}."
                )
                return plan
            group = groups[0]
            group.update({
                "com_ComGroupCode": series_id,
                "com_ComGroupLabel": label,
            })
            plan.tables.append(MdbTableExportSpec(
                "tCOMd_ComGroup", ("com_ComGroupID",), (group,), ("com_ComGroupID",)
            ))

        return self.context.mdb_export_foundation_service.build_plan(
            self.WORKFLOW, session, plan.tables
        )

    def export_to_session(
        self, snapshot: Snapshot, session: MdbExportSession,
        selected_article_ids: set[str] | None = None,
        dry_run: bool = False, overwrite_existing: bool = False,
    ) -> dict[str, Any]:
        plan = self.build_plan(snapshot, session)
        if plan.errors:
            return {"ok": False, "error": "; ".join(plan.errors), "counts": {}}
        counts = {
            table: comparison.summary()
            for table, comparison in zip(plan.tables, plan.comparisons)
        }
        if dry_run:
            return {
                "ok": True, "dry_run": True, "counts": counts,
                "conflicts": sum(len(item.updates) for item in plan.comparisons),
                "plan": plan,
            }
        result = self.context.mdb_export_foundation_service.execute_plan(
            session, plan, overwrite_existing=overwrite_existing
        )
        if result.get("ok") and not result.get("pending_overwrite"):
            sessions = self.context.mdb_export_session_service
            sessions.record_workflow(session, self.WORKFLOW, {
                "inserted": result.get("inserted", 0),
                "updated": result.get("updated", 0),
                "unchanged": result.get("unchanged", 0),
            })
            sessions.save(session)
        return {**result, "counts": counts}
