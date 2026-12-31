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
        return ExportOutcome(
            target=request.target,
            status=ExportStatus.FAILED,
            destination=request.destination,
            error=f"Unsupported full-export target: {request.target!r}",
        )

    def _export_ocd(self, snapshot: Any, request: ExportRequest) -> ExportOutcome:
        try:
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
        except Exception as exc:
            return ExportOutcome(
                target=request.target, status=ExportStatus.FAILED,
                destination=request.destination, error=str(exc),
            )

        if not result.ok:
            return ExportOutcome(
                target=request.target, status=ExportStatus.FAILED,
                destination=request.destination, error=result.error or "OCD export failed.",
                findings=tuple(getattr(result, "findings", ()) or ()),
                details={"native_result": result},
            )
        return ExportOutcome(
            target=request.target, status=ExportStatus.SUCCEEDED,
            destination=request.destination,
            inserted=sum((getattr(result, "table_counts", {}) or {}).values()),
            findings=tuple(getattr(result, "findings", ()) or ()),
            details={
                "native_result": result,
                "mdb_path": getattr(result, "mdb_path", ""),
                "template": getattr(result, "template", ""),
                "table_counts": dict(getattr(result, "table_counts", {}) or {}),
                "logs": list(getattr(result, "logs", []) or []),
            },
        )

    def _export_xocd(self, snapshot: Any, request: ExportRequest) -> ExportOutcome:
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
        except Exception as exc:
            return ExportOutcome(
                target=request.target, status=ExportStatus.FAILED,
                destination=request.destination, error=str(exc),
            )

        if not getattr(result, "ok", not bool(getattr(result, "error", None))):
            return ExportOutcome(
                target=request.target, status=ExportStatus.FAILED,
                destination=request.destination, error=result.error or "XOCD export failed.",
                findings=tuple(getattr(result, "findings", ()) or ()),
                details={"native_result": result},
            )
        status = (
            ExportStatus.VALIDATION_REQUIRED
            if bool(getattr(result, "needs_validation", False)) else ExportStatus.SUCCEEDED
        )
        return ExportOutcome(
            target=request.target, status=status,
            destination=request.destination,
            inserted=sum((getattr(result, "files", {}) or {}).values()),
            findings=tuple(getattr(result, "findings", ()) or ()),
            details={
                "native_result": result,
                "program": getattr(result, "program", ""),
                "applied": bool(getattr(result, "applied", False)),
                "files": dict(getattr(result, "files", {}) or {}),
                "removed": list(getattr(result, "removed", []) or []),
                "diff": dict(getattr(result, "diff", {}) or {}),
                "logs": list(getattr(result, "logs", []) or []),
            },
        )
