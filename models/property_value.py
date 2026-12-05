"""Property value domain model."""
from __future__ import annotations

from dataclasses import dataclass


CODE_SOURCE_ORDER_CODE = "order_code"
CODE_SOURCE_MASK = "product_mask"


@dataclass
class PropertyValue:
    """A value assigned to a property. Fields only."""

    id: str | None = None
    property_id: str | None = None
    value: str = ""
    code: str = ""
    # Where ``code`` came from: CODE_SOURCE_ORDER_CODE (PDM ``OrderCodeValue``), CODE_SOURCE_MASK
    # (``ProductMaskValue`` fallback, not a genuine Order Code) or "" (unknown: the value was not
    # loaded from PDM, or the snapshot predates provenance capture - reload from PDM).
    code_source: str = ""
    model_suffix: str = ""
    display_order: int | None = None
    selected: bool = False
