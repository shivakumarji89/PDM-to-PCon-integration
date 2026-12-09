"""Read-only adapter from a Workbench Snapshot to Text Master source records."""
from __future__ import annotations

from data_centre.domains.text_master.models import TextCategory
from data_centre.domains.text_master.scanning import TextSourceRecord


TYPE_CATEGORY = {
    "property": TextCategory.PROPERTY_NAME,
    "propvalue": TextCategory.PROPERTY_VALUE,
    "option": TextCategory.OPTION_NAME,
    "optionvalue": TextCategory.OPTION_VALUE,
}


def records_from_snapshot(snapshot):
    """Extract English property/option text blocks without mutating the Snapshot.

    Article descriptions, prices, hints, property classes, and all non-English
    language values are intentionally excluded from this initial Text Master scan.
    """
    if snapshot is None:
        raise ValueError("A loaded Snapshot is required for Text Master scanning.")
    metadata = getattr(snapshot, "metadata", None)
    product = getattr(snapshot, "product", None)
    source_system = getattr(metadata, "source", "") or "PDM"
    series_id = (
        getattr(product, "series_id", None)
        or getattr(metadata, "product_code", "")
        or getattr(product, "code", "")
        or getattr(snapshot, "id", "")
    )
    series_name = (
        getattr(product, "range_name", "")
        or getattr(product, "name", "")
        or getattr(metadata, "product_code", "")
    )
    records = []
    for block in getattr(snapshot, "text_blocks", ()) or ():
        category = TYPE_CATEGORY.get(getattr(block, "type_code", ""))
        if category is None:
            continue
        english_text = block.get_language("en") if hasattr(block, "get_language") else getattr(block, "en", "")
        records.append(TextSourceRecord(
            category=category,
            source_text=english_text or "",
            source_system=str(source_system),
            series_id=str(series_id or ""),
            source_entity_type=f"tCOMd_Text:{block.type_code}",
            source_entity_id=str(getattr(block, "name", "") or ""),
            source_field="en",
            manufacturer="",
            series_name=str(series_name or ""),
        ))
    scope = {
        "source_system": str(source_system),
        "series_id": str(series_id or ""),
        "series_name": str(series_name or ""),
        "record_count": len(records),
    }
    return records, scope
