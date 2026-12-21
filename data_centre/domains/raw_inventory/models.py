"""Immutable source-level option/value occurrence records.

One record represents one option-value occurrence in one source article/class/property
relationship. Repeated labels are intentionally retained when source identities differ.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass

@dataclass(frozen=True, slots=True)
class RawOptionValueRecord:
    source_key: str
    source_system: str
    manufacturer: str
    program: str
    series_id: str
    series_name: str
    article_nr: str
    property_class_id: str
    property_id: str
    property_text_id: str
    property_name: str
    option_id: str
    option_text_id: str
    option_name: str
    option_value_id: str
    option_value_text_id: str
    option_value: str
    source_path: str = ""

    def to_dict(self) -> dict:
        return asdict(self)
