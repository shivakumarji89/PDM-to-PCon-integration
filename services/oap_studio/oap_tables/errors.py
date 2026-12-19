"""Validation issues of the table engine. Every issue names table, row and field."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class IssueSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class TableIssue:
    code: str
    severity: IssueSeverity
    table: str
    message: str
    row: int | None = None          # 1-based index among the data rows of the table, as generated
    field: str = ""
    value: str = ""

    def __str__(self) -> str:
        where = self.table + (f" row {self.row}" if self.row is not None else "") + (f" field {self.field}" if self.field else "")
        return f"[{self.code}] {where}: {self.message}"


class TableValidationError(Exception):
    """Raised when generation finds blocking issues. ``issues`` holds every one found, not only the first."""

    def __init__(self, issues: list[TableIssue]) -> None:
        self.issues = tuple(issues)
        errors = [i for i in issues if i.severity is IssueSeverity.ERROR]
        super().__init__(f"{len(errors)} blocking OAP table issue(s):\n" + "\n".join(str(i) for i in errors[:20]))


class GenerationBlockedError(Exception):
    """The M1 project validation does not allow generation (``can_generate`` is False)."""

    def __init__(self, findings) -> None:
        self.findings = tuple(findings)
        super().__init__("project validation blocks generation: " + ", ".join(f.code for f in self.findings))
