"""Shared, target-neutral contracts for full OCD/XOCD exports.

This module intentionally contains no exporter imports and performs no I/O. It is
the stable boundary for the shared full-export coordinator. Incremental MDB
workflow services and their session/conflict semantics are not part of this
contract and must continue to run independently.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping


class ExportTarget(str, Enum):
    """Supported full-export destinations."""

    OCD_MDB = "ocd_mdb"
    XOCD_CSV = "xocd_csv"


class ExportStatus(str, Enum):
    """Target-neutral outcome states."""

    SUCCEEDED = "succeeded"
    VALIDATION_REQUIRED = "validation_required"
    FAILED = "failed"


@dataclass(frozen=True)
class ExportScope:
    """Article scope shared by full-export targets.

    None means the target's complete product/series scope. An explicit empty
    selection is invalid and is never silently interpreted as full scope.
    """

    selected_article_ids: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if self.selected_article_ids is None:
            return
        values = (
            (self.selected_article_ids,)
            if isinstance(self.selected_article_ids, str)
            else self.selected_article_ids
        )
        try:
            normalized = frozenset(
                str(value).strip()
                for value in values
                if str(value).strip()
            )
        except TypeError as exc:
            raise ValueError("Selected article IDs must be an iterable of IDs.") from exc
        object.__setattr__(self, "selected_article_ids", normalized)
        if not normalized:
            raise ValueError("An explicit export selection must contain at least one article ID.")

    @property
    def is_full_scope(self) -> bool:
        return self.selected_article_ids is None


@dataclass(frozen=True)
class ExportRequest:
    """Immutable input to a shared full-export coordinator."""

    target: ExportTarget
    destination: Path
    scope: ExportScope = field(default_factory=ExportScope)
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            target = ExportTarget(self.target)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Unsupported export target: {self.target!r}") from exc
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "destination", Path(self.destination))
        if not isinstance(self.scope, ExportScope):
            raise TypeError("scope must be an ExportScope.")
        try:
            options = dict(self.options)
        except (TypeError, ValueError) as exc:
            raise ValueError("options must be a mapping of export option names to values.") from exc
        object.__setattr__(self, "options", MappingProxyType(options))


@dataclass(frozen=True)
class ExportOutcome:
    """Normalized result without erasing target-specific result details."""

    target: ExportTarget
    status: ExportStatus
    destination: Path
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    findings: tuple[Any, ...] = ()
    error: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        try:
            target = ExportTarget(self.target)
            status = ExportStatus(self.status)
        except (TypeError, ValueError) as exc:
            raise ValueError("Export outcome must use a supported target and status.") from exc
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "destination", Path(self.destination))
        object.__setattr__(self, "findings", tuple(self.findings))
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))
        if self.status is ExportStatus.FAILED and not self.error:
            raise ValueError("A failed export outcome must include an error.")
        if self.status is not ExportStatus.FAILED and self.error:
            raise ValueError("Only a failed export outcome may carry an error.")

    @property
    def ok(self) -> bool:
        return self.status is not ExportStatus.FAILED

    @property
    def needs_validation(self) -> bool:
        return self.status is ExportStatus.VALIDATION_REQUIRED
