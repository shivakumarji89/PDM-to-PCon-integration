"""Workflow-scoped entry point for incremental ProductStudio MDB exports.

The coordinator deliberately does not implement generic row matching. Each workflow
owns its natural keys, conflict rules, related-table scope and ID mapping in its
specialist exporter. This service provides one validated API for preview/export,
routes to the correct owner, and keeps the legacy full-template rebuild separate.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from models.mdb_export_session import MdbExportSession
from models.snapshot import Snapshot
from services.base_service import BaseService


class WorkflowMdbExportService(BaseService):
    """Dispatch workflow exports into one active product MDB session."""

    WORKFLOWS = {
        "product",
        "articles",
        "class_creation",
        "properties_values",
        "text",
        "relations",
        "pricing_relation",
        "pricing",
    }

    def _validate(
        self, snapshot: Snapshot, session: MdbExportSession, workflow: str
    ) -> str | None:
        if workflow not in self.WORKFLOWS:
            return (
                f"Unknown MDB export workflow '{workflow}'. "
                f"Supported workflows: {', '.join(sorted(self.WORKFLOWS))}."
            )
        if snapshot is None or snapshot.product is None:
            return "Load a product before exporting to MDB."
        try:
            sessions = self.context.mdb_export_session_service
            if sessions.product_key(snapshot) != session.product_key:
                return "The export session belongs to a different product."
        except Exception as exc:
            return str(exc)
        mdb = Path(session.mdb_path)
        if not mdb.is_file():
            return f"The session MDB does not exist: {mdb}"
        if session.package_id in (None, ""):
            return "The export session has no package ID."
        return None

    def _service(self, workflow: str):
        """Create the specialist exporter lazily so unrelated workflows stay unloaded."""
        if workflow == "product":
            from services.product_mdb_export_service import ProductMdbExportService
            return ProductMdbExportService(self.context)
        if workflow == "articles":
            from services.article_mdb_export_service import ArticleMdbExportService
            return ArticleMdbExportService(self.context)
        if workflow == "class_creation":
            from services.class_creation_mdb_export_service import ClassCreationMdbExportService
            return ClassCreationMdbExportService(self.context)
        if workflow == "properties_values":
            from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService
            return PropertiesValuesMdbExportService(self.context)
        if workflow == "text":
            from services.text_mdb_export_service import TextMdbExportService
            return TextMdbExportService(self.context)
        if workflow in ("relations", "pricing_relation"):
            from services.relation_mdb_export_service import RelationMdbExportService
            return RelationMdbExportService(self.context)
        if workflow == "pricing":
            from services.price_mdb_export_service import PriceMdbExportService
            return PriceMdbExportService(self.context)
        raise ValueError(f"Unsupported MDB export workflow: {workflow}")

    def begin_product_export(self, snapshot, sessions, repository_info: dict | None):
        """Resolve Product identity and target through the common export coordinator."""
        from services.product_mdb_export_service import ProductIdentity, ProductMdbExportService

        identity = ProductIdentity.from_snapshot(snapshot)
        exporter = ProductMdbExportService(self.context)
        target = exporter.describe_target(snapshot, sessions, repository_info)
        # The target MDB is never a discovered donor of its own defaults.
        exporter.template_path = exporter.default_template(
            snapshot, repository_info, exclude=target.get("mdb_path"))
        return {"exporter": exporter, "identity": identity, "target": target}

    def prepare_product_export(self, snapshot, sessions, state: dict[str, Any],
                               output_folder: str | Path | None = None):
        """Prepare the Product destination and build its read-only comparison plan."""
        exporter = state["exporter"]
        prepared = exporter.prepare_target(snapshot, sessions, state["target"], output_folder)
        plan = exporter.preview(prepared["mdb_path"], state["identity"])
        return {"state": state, "prepared": prepared, "plan": plan}

    def execute_product_export(self, snapshot, sessions, prepared_state: dict[str, Any],
                               approved_differences=None, approve_supporting: bool = False):
        """Write approved Product changes and bind the resulting package to its session."""
        state = prepared_state["state"]
        prepared = prepared_state["prepared"]
        exporter = state["exporter"]
        identity = state["identity"]
        outcome = exporter.export(
            prepared["mdb_path"], identity,
            approved_differences=approved_differences,
            approve_supporting=approve_supporting,
        )
        if not outcome.get("ok"):
            return {"outcome": outcome, "session": None, "bind_error": None,
                    "odb": {"ok": False, "attempted": False,
                            "error": "Not attempted because the OCD export failed."}}
        # The OCD export is committed; the ODB export is a separate database and is never allowed to
        # undo it. Its outcome (including failure) is reported alongside, and a retry is safe.
        odb = self.export_product_odb(prepared["mdb_path"], identity, prepared_state.get("plan"))
        try:
            session = exporter.bind_session(
                sessions, snapshot, prepared["mdb_path"], identity,
                template_kind=str(prepared.get("template_kind") or ""),
                rebind=bool(prepared.get("rebind")),
            )
        except Exception as exc:
            return {"outcome": outcome, "session": None, "bind_error": str(exc), "odb": odb}
        return {"outcome": outcome, "session": session, "bind_error": None, "odb": odb}

    def export_product_odb(self, ocd_mdb_path, identity, ocd_plan=None) -> dict[str, Any]:
        """Export the Product's Manufacturer / Package identity to the ODB MDB beside the OCD MDB."""
        from services.odb_product_export_service import OdbProductExportService
        manufacturer = getattr(ocd_plan, "manufacturer", None) or {}
        try:
            return OdbProductExportService(self.context).export(
                ocd_mdb_path, identity,
                manufacturer_label=str(manufacturer.get("reg_ManufacturerLabel") or ""))
        except Exception as exc:  # reported, never raised: the OCD export already succeeded
            return {"ok": False, "attempted": True, "error": str(exc), "warnings": []}

    def prepare_articles_session(self, snapshot, sessions, repository_info: dict | None,
                                 output_folder: str | Path | None = None):
        """Create or attach the Articles destination through the central coordinator."""
        # The UI calls this only after confirming there is no active session.
        repository = repository_info or {}
        source = str(repository.get("ocd_path") or "")
        if not source:
            raise ValueError("Open Repository and select a manufacturer template or series first.")
        if not Path(source).is_file():
            raise ValueError(f"The selected repository MDB was not found: {source}")
        if repository.get("is_template"):
            if not output_folder:
                raise ValueError("Choose an output folder for the copied MDB.")
            session = sessions.initialize(snapshot, output_folder, template_path=source)
            return {"session": session, "created": True}
        session = sessions.attach_existing(
            snapshot, source, template_kind=str(repository.get("name") or ""))
        return {"session": session, "created": False}

    def export_to_path(self, snapshot: Snapshot, mdb_path: str | Path, workflow: str,
                       dry_run: bool = False, **options: Any) -> dict[str, Any]:
        """Route path-based workflows through the same specialist dispatch point."""
        if workflow not in self.WORKFLOWS:
            return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                    "mdb_path": str(mdb_path), "error": f"Unknown MDB export workflow '{workflow}'."}
        # Pricing is a path-scoped operation: it updates only price-list and
        # price rows in the explicitly selected existing MDB. An imported MDB
        # snapshot may intentionally have no PDM Product object, because its
        # article inventory is the destination's source of truth. Keep the
        # Product identity requirement for all other workflows.
        if workflow != "pricing" and (snapshot is None or snapshot.product is None):
            return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                    "mdb_path": str(mdb_path), "error": "Load a product before exporting to MDB."}
        if snapshot is None:
            return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                    "mdb_path": str(mdb_path), "error": "Load a pricing snapshot before exporting to MDB."}
        if not Path(mdb_path).is_file():
            return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                    "mdb_path": str(mdb_path), "error": f"The MDB does not exist: {mdb_path}"}
        try:
            exporter = self._service(workflow)
            if workflow == "pricing":
                result = exporter.export(snapshot, mdb_path, dry_run=dry_run, **options)
            elif workflow == "articles":
                result = exporter.export(snapshot, mdb_path, dry_run=dry_run, **options)
            else:
                return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                        "mdb_path": str(mdb_path),
                        "error": f"Workflow '{workflow}' requires an active export session."}
        except Exception as exc:
            return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                    "mdb_path": str(mdb_path), "error": str(exc)}
        if not isinstance(result, dict):
            return {"ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                    "mdb_path": str(mdb_path), "error": "The workflow exporter returned an invalid result."}
        return {**result, "workflow": workflow, "dry_run": bool(dry_run), "mdb_path": str(mdb_path)}

    def read_price_lists(self, mdb_path: str | Path) -> dict[str, Any]:
        """Read price-list metadata through the central workflow dispatcher."""
        try:
            return self._service("pricing").read_price_lists(mdb_path)
        except Exception as exc:
            return {"error": str(exc)}

    def build_plan(self, snapshot: Snapshot, session: MdbExportSession, workflow: str, tables):
        """Build a common comparison plan for an explicitly scoped workflow table set."""
        error = self._validate(snapshot, session, workflow)
        if error:
            from services.mdb_export_foundation_service import MdbExportPlan
            return MdbExportPlan(workflow=workflow, mdb_path=session.mdb_path, tables=list(tables),
                                 errors=[error])
        return self.context.mdb_export_foundation_service.build_plan(
            workflow, session, tables
        )

    def execute_plan(
        self, snapshot: Snapshot, session: MdbExportSession, plan,
        overwrite_existing: bool = False,
    ) -> dict[str, Any]:
        """Execute a previously reviewed plan after explicit overwrite approval."""
        error = self._validate(snapshot, session, plan.workflow)
        if error:
            return {"ok": False, "workflow": plan.workflow, "error": error}
        if plan.mdb_path != session.mdb_path:
            return {"ok": False, "workflow": plan.workflow,
                    "error": "Export plan belongs to a different MDB session."}
        result = self.context.mdb_export_foundation_service.execute_plan(
            session, plan, overwrite_existing=overwrite_existing
        )
        if result.get("ok") and not result.get("pending_overwrite"):
            sessions = self.context.mdb_export_session_service
            sessions.record_workflow(session, plan.workflow, {
                "inserted": result.get("inserted", 0),
                "updated": result.get("updated", 0),
                "unchanged": result.get("unchanged", 0),
            })
            sessions.save(session)
        return result

    def preview(
        self,
        snapshot: Snapshot,
        session: MdbExportSession,
        workflow: str,
        selected_article_ids: set[str] | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        """Run the owning workflow's comparison/planning path without writing."""
        return self.export(
            snapshot, session, workflow,
            selected_article_ids=selected_article_ids,
            dry_run=True, **options,
        )

    def export(
        self,
        snapshot: Snapshot,
        session: MdbExportSession,
        workflow: str,
        selected_article_ids: set[str] | None = None,
        dry_run: bool = False,
        **options: Any,
    ) -> dict[str, Any]:
        """Preview or execute exactly one workflow's owned export.

        The specialist exporter remains the authority for comparison and conflict
        policy. The coordinator never falls back to OcdExportService.export(), which
        rebuilds the complete MDB from a template.
        """
        error = self._validate(snapshot, session, workflow)
        if error:
            return {
                "ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                "mdb_path": str(getattr(session, "mdb_path", "") or ""),
                "error": error,
            }

        exporter = self._service(workflow)
        try:
            if workflow == "pricing":
                # Pricing's established writer accepts the MDB path rather than a session.
                result = exporter.export(
                    snapshot, session.mdb_path, dry_run=dry_run, **options
                )
            else:
                call_options = dict(options)
                if workflow in ("relations", "pricing_relation"):
                    call_options["workflow"] = (
                        "pricing_relations" if workflow == "pricing_relation" else "relations"
                    )
                result = exporter.export_to_session(
                    snapshot,
                    session,
                    selected_article_ids=selected_article_ids,
                    dry_run=dry_run,
                    **call_options,
                )
        except Exception as exc:
            return {
                "ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                "mdb_path": session.mdb_path,
                "error": str(exc),
            }

        if not isinstance(result, dict):
            return {
                "ok": False, "workflow": workflow, "dry_run": bool(dry_run),
                "mdb_path": session.mdb_path,
                "error": "The workflow exporter returned an invalid result.",
            }
        return {
            **result,
            "workflow": workflow,
            "dry_run": bool(dry_run),
            "mdb_path": session.mdb_path,
        }

    def prepare_full_build_class_creation(self, snapshot: Snapshot, session=None) -> dict[str, Any]:
        """Materialise the class identity model required by the target MDB.

        Attached production MDBs already contain per-base-article classes. Their
        engineering counterpart must therefore use the canonical base-article
        basis (e.g. RY3XB_ATTRIBUTE), not the generic Product Range basis
        (e.g. RatioDesks_ATTRIBUTE). Template-initialized MDBs retain the normal
        Product Range default.
        """
        if snapshot is None or snapshot.product is None:
            return {"ok": False, "error": "Load a product before preparing Class Creation."}
        if snapshot.engineering is None:
            return {"ok": False, "error": "The loaded product has no engineering snapshot."}

        product = snapshot.product
        category = str(
            getattr(product, "category", "") or getattr(product, "range_name", "") or ""
        ).strip()
        if not category and snapshot.metadata is not None:
            category = str(getattr(snapshot.metadata, "product_code", "") or "").strip()
        category = category or "Class"

        service = getattr(self.context, "engineering_class_service", None)
        ensure = getattr(service, "ensure_classes_for_basis", None)
        if not callable(ensure):
            return {"ok": False, "error": "Engineering Class Creation service is unavailable."}

        # An attached production package's existing ArticleClass links are the
        # authoritative class identity. Match them through canonical base codes;
        # never guess aliases from similar names or silently add a parallel set.
        attached = bool(getattr(session, "attached_existing", False))
        desired_basis = "base_article" if attached else "range"
        changed = False
        if str(getattr(snapshot, "class_group_basis", "") or "").lower() != desired_basis:
            snapshot.class_group_basis = desired_basis
            changed = True
        if not getattr(snapshot, "split_classes_by_group", False):
            snapshot.split_classes_by_group = True
            changed = True

        if attached:
            base_error = getattr(service, "base_basis_error", None)
            if callable(base_error):
                reason = str(base_error(snapshot) or "").strip()
                if reason:
                    return {
                        "ok": False,
                        "error": (
                            "The attached MDB requires Base Article class identity, but the "
                            f"loaded product cannot resolve it safely: {reason}"
                        ),
                    }
            elif not callable(ensure):
                return {"ok": False, "error": "Base Article class identity validation is unavailable."}

        try:
            classes = ensure(snapshot, category)
        except Exception as exc:
            return {"ok": False, "error": f"Could not prepare Class Creation classes: {exc}"}

        # Do not mark a different active source dirty in Maintenance mode.
        manager = getattr(self.context, "snapshot_manager", None)
        get_active = getattr(manager, "get_active_snapshot", None)
        mark_modified = getattr(manager, "mark_modified", None)
        if changed and callable(get_active) and get_active() is snapshot and callable(mark_modified):
            mark_modified()
        return {
            "ok": True, "category": category, "classes": len(classes or []),
            "basis": desired_basis, "attached_existing": attached,
        }

    # -- Full MDB build ------------------------------------------------------

    FULL_BUILD_STAGES = (
        "product",
        "articles",
        "class_creation",
        "properties_values",
        "text",
        "relations",
        "pricing",
    )

    def export_full_mdb(
        self,
        snapshot: Snapshot,
        session: MdbExportSession,
        selected_article_ids: set[str] | None = None,
        *,
        article_options: dict[str, Any] | None = None,
        product_options: dict[str, Any] | None = None,
        pricing_options: dict[str, Any] | None = None,
        progress_callback=None,
    ) -> dict[str, Any]:
        """Export every available Full MDB stage; automatically skip absent inputs.

        Product is always attempted. Article-scoped stages are skipped when there
        are no selected articles, and Pricing is skipped when no computed price
        records exist. A stage with available input still uses its specialist
        exporter and any genuine validation/write failure remains fatal.
        """
        selected = {str(value) for value in (selected_article_ids or set()) if str(value)}
        validation_error = self._validate(snapshot, session, "product")
        if validation_error:
            return {
                "ok": False, "complete": False,
                "mdb_path": str(getattr(session, "mdb_path", "") or ""),
                "stages": [], "error": validation_error,
            }

        options_by_stage = {
            "product": {"overwrite_existing": True, **dict(product_options or {})},
            "articles": dict(article_options or {}),
            "class_creation": {},
            "properties_values": {},
            "text": {},
            "relations": {},
            "pricing": dict(pricing_options or {}),
        }
        class_service = getattr(self.context, "engineering_class_service", None)
        get_classes = getattr(class_service, "get_classes", None)
        available_classes = (
            list(get_classes(snapshot) or [])
            if selected and getattr(snapshot, "engineering", None) is not None
            and callable(get_classes) else []
        )
        class_data_available = bool(available_classes)
        completed: list[dict[str, Any]] = []
        skipped: list[str] = []
        for stage_index, stage in enumerate(self.FULL_BUILD_STAGES, start=1):
            skip_reason = ""
            if stage in {"articles", "class_creation", "properties_values", "text", "relations"} and not selected:
                skip_reason = "No selected articles are available."
            elif stage == "class_creation" and not class_data_available:
                skip_reason = "No engineering classes are available."
            elif stage in {"properties_values", "text", "relations"} and not class_data_available:
                skip_reason = "Skipped because Class Creation has no source classes."
            elif stage == "pricing" and not (getattr(snapshot, "price_records", None) or []):
                skip_reason = "No computed price records are available."

            if progress_callback is not None:
                progress_callback({
                    "event": "stage_started", "stage": stage,
                    "index": stage_index, "total": len(self.FULL_BUILD_STAGES),
                })

            if skip_reason:
                stage_result = {
                    "workflow": stage, "ok": True, "status": "skipped",
                    "skipped": True, "reason": skip_reason,
                    "result": {"ok": True, "skipped": True, "reason": skip_reason},
                }
                completed.append(stage_result)
                skipped.append(stage)
                if progress_callback is not None:
                    progress_callback({
                        "event": "stage_completed", "stage": stage,
                        "index": stage_index, "total": len(self.FULL_BUILD_STAGES),
                        "ok": True, "skipped": True, "summary": f"Skipped — {skip_reason}",
                    })
                continue

            result = self.export(
                snapshot, session, stage, selected_article_ids=selected,
                dry_run=False, **options_by_stage[stage],
            )
            stage_result = {
                "workflow": stage, "ok": bool(result.get("ok")),
                "status": "succeeded" if result.get("ok") else "failed",
                "skipped": False,
                "result": result,
            }
            completed.append(stage_result)
            if progress_callback is not None:
                progress_callback({
                    "event": "stage_completed", "stage": stage,
                    "index": stage_index, "total": len(self.FULL_BUILD_STAGES),
                    "ok": bool(result.get("ok")),
                    "summary": (
                        f"{result.get('inserted', 0)} inserted, "
                        f"{result.get('updated', 0)} updated, "
                        f"{result.get('unchanged', 0)} unchanged"
                    ),
                })
            if not result.get("ok"):
                return {
                    "ok": False, "complete": False, "mdb_path": session.mdb_path,
                    "completed_stages": [
                        item["workflow"] for item in completed[:-1]
                        if item.get("status") == "succeeded"
                    ],
                    "skipped_stages": list(skipped), "failed_stage": stage,
                    "stages": completed,
                    "error": result.get("error") or f"{stage} export failed.",
                }

            if stage == "pricing":
                sessions = self.context.mdb_export_session_service
                sessions.record_workflow(session, "pricing", {
                    "inserted": result.get("inserted", result.get("prices_inserted", 0)),
                    "updated": result.get("updated", result.get("prices_updated", 0)),
                    "unchanged": result.get("unchanged", 0),
                })
                sessions.save(session)

        return {
            "ok": True, "complete": True, "mdb_path": session.mdb_path,
            "completed_stages": [
                item["workflow"] for item in completed if item.get("status") == "succeeded"
            ],
            "skipped_stages": list(skipped), "stages": completed,
        }
