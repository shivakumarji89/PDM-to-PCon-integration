"""Typed records for the Text Master domain."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from enum import Enum

class TextCategory(str, Enum):
    PROPERTY_NAME = "property_name"
    PROPERTY_VALUE = "property_value"
    OPTION_NAME = "option_name"
    OPTION_VALUE = "option_value"

class TextMasterStatus(str, Enum):
    DRAFT = "draft"
    APPROVED = "approved"
    ARCHIVED = "archived"

@dataclass(frozen=True, slots=True)
class TextMasterEntry:
    master_text_id: str
    category: TextCategory
    english_text: str
    comparison_key: str
    status: TextMasterStatus
    created_at: str
    updated_at: str
    created_by: str
    updated_by: str
    revision: int

    def to_dict(self) -> dict:
        result = asdict(self)
        result["category"] = self.category.value
        result["status"] = self.status.value
        return result

def entry_from_row(row) -> TextMasterEntry:
    return TextMasterEntry(
        master_text_id=row["master_text_id"], category=TextCategory(row["category"]),
        english_text=row["english_text"], comparison_key=row["comparison_key"],
        status=TextMasterStatus(row["status"]), created_at=row["created_at"],
        updated_at=row["updated_at"], created_by=row["created_by"],
        updated_by=row["updated_by"], revision=int(row["revision"]),
    )
