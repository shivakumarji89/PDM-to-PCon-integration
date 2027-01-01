"""Shared orchestration for full OCD MDB and XOCD CSV exports.

This service is deliberately separate from WorkflowMdbExportService. It dispatches
only to the existing full-export writers and adapts their native results; it does
not call or modify incremental ProductStudio MDB workflows.
"""
from __future__ import annotations

from typing import Any

from core.export_contracts import (
    ExportOutcome, ExportRequest, ExportStatus, ExportTarget,
)
from services.base_service import BaseService


class SharedFullExportService(BaseService):
    """Target-neutral entry point for full OCD / XOCD export operations."""

    def export(self, snapshot: Any, request: ExportRequest) -> ExportOutcome:
        """Run the selected full-export writer and normalize its native result."""
        if not isinstance(request, ExportRequest):
            raise TypeError("request must be an ExportRequest.")

        if request.target is ExportTarget.OCD_MDB:
            return self._export_ocd(snapshot, request)
        if request.target is ExportTarget.XOCD_CSV:
            return self._export_xocd(snapshot, request)
        return self._failed(request, f"Unsupported full-export target: {request.target!r}")

    @staticmethod
    def _failed(
        request: ExportRequest,
        error: str,
        *,
        result: Any = None,
    ) -> ExportOutcome:
        """Create a consistent failure while retaining any native writer result."""
        details = {"native_result": result} if result is not None else {}
        try:
            findings = tuple(getattr(result, "findings", ()) or ())
        except Exception:
            findings = ()
        return ExportOutcome(
            target=request.target,
            status=ExportStatus.FAILED,
            destination=request.destination,
            error=error or "Export failed.",
            findings=findings,
            details=details,
        )

    @staticmethod
    def _native_ok(result: Any) -> bool:
        """Support native result objects with either an explicit ok flag or error text."""
        if result is None:
            return False
        # A missing or indeterminate success flag is not proof that the writer
        # completed. Native OCD/XOCD results expose an affirmative ok flag.
        return getattr(result, "ok", False) is True

    def _export_ocd(self, snapshot: Any, request: ExportRequest) -> ExportOutcome:
        reserved = {"template_kind", "selected_article_ids"} & request.options.keys()
        if reserved:
            return self._failed(
                request,
                "OCD full-export options cannot override coordinator arguments: "
                + ", ".join(sorted(reserved)),
            )
        try:
            if "source_mdb" in request.options:
                # MDB working copy: based on its source file, always the complete copy.
                from services.working_copy_mdb_export import WorkingCopyMdbExportService

                result = self.context.get_service(WorkingCopyMdbExportService).export(
                    snapshot, request.destination, **dict(request.options))
            else:
                result = self.context.ocd_export_service.export(
                    snapshot,
                    request.destination,
                    template_kind=None,
                    selected_article_ids=(
                        set(request.scope.selected_article_ids)
                        if request.scope.selected_article_ids is not None else None
                    ),
                    **dict(request.options),
                )
            if not self._native_ok(result):
                return self._failed(
                    request,
                    getattr(result, "error", None) or "OCD export failed.",
                    result=result,
                )
            table_counts = dict(getattr(result, "table_counts", {}) or {})
            return ExportOutcome(
                target=request.target,
                status=ExportStatus.SUCCEEDED,
                destination=request.destination,
                inserted=sum(table_counts.values()),
                findings=tuple(getattr(result, "findings", ()) or ()),
                details={
                    "native_result": result,
                    "mdb_path": getattr(result, "mdb_path", ""),
                    "template": getattr(result, "template", ""),
                    "table_counts": table_counts,
                    "logs": list(getattr(result, "logs", []) or []),
                },
            )
        except Exception as exc:
            return self._failed(request, str(exc))

    def _export_xocd(self, snapshot: Any, request: ExportRequest) -> ExportOutcome:
        reserved = {"selected_article_ids"} & request.options.keys()
        if reserved:
            return self._failed(
                request,
                "XOCD full-export options cannot override coordinator arguments: "
                + ", ".join(sorted(reserved)),
            )
        try:
            result = self.context.xocd_export_service.export_series(
                snapshot,
                request.destination,
                selected_article_ids=(
                    set(request.scope.selected_article_ids)
                    if request.scope.selected_article_ids is not None else None
                ),
                **dict(request.options),
            )
            if not self._native_ok(result):
                return self._failed(
                    request,
                    getattr(result, "error", None) or "XOCD export failed.",
                    result=result,
                )
            files = dict(getattr(result, "files", {}) or {})
            status = (
                ExportStatus.VALIDATION_REQUIRED
                if bool(getattr(result, "needs_validation", False))
                else ExportStatus.SUCCEEDED
            )
            return ExportOutcome(
                target=request.target,
                status=status,
                destination=request.destination,
                inserted=sum(files.values()),
                findings=tuple(getattr(result, "findings", ()) or ()),
                details={
                    "native_result": result,
                    "program": getattr(result, "program", ""),
                    "applied": bool(getattr(result, "applied", False)),
                    "files": files,
                    "removed": list(getattr(result, "removed", []) or []),
                    "diff": dict(getattr(result, "diff", {}) or {}),
                    "logs": list(getattr(result, "logs", []) or []),
                },
            )
        except Exception as exc:
            return self._failed(request, str(exc))
