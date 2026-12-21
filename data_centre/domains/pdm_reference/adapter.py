"""Convert isolated PDM Snapshots into PDM reference observations."""
from __future__ import annotations

from data_centre.domains.pdm_reference.repository import PdmReferenceRecord


_TYPE_CATEGORY = {
    "property": "property_name",
    "option": "option_name",
    "optionvalue": "option_value",
}


def records_from_pdm_snapshots(snapshots, *, groups_by_series=None):
    """Extract English property/option terminology from already-loaded PDM Snapshots.

    The caller must load snapshots through PdmSeriesTextSourceLoader's isolated
    ApplicationContext. This adapter reads only the derived English text blocks;
    it does not mutate the snapshot, OCD inventory, or internal standards.
    """
    groups_by_series = groups_by_series or {}
    records = []
    for snapshot in snapshots or ():
        product = getattr(snapshot, "product", None)
        metadata = getattr(snapshot, "metadata", None)
        series_id = str(
            getattr(product, "series_id", "") or getattr(metadata, "product_code", "")
            or getattr(snapshot, "id", "") or ""
        ).strip()
        if not series_id:
            raise ValueError("PDM Snapshot is missing its series identity")
        group = groups_by_series.get(series_id)
        series_name = str(
            getattr(group, "series_name", "") or getattr(product, "range_name", "")
            or getattr(product, "name", "") or series_id
        )
        manufacturer = str(
            getattr(group, "manufacturer", "") or getattr(product, "manufacturer", "")
            or getattr(product, "manufacturer_name", "")
        )
        program = str(getattr(group, "program", "") or "")
        for block in getattr(snapshot, "text_blocks", ()) or ():
            type_code = str(getattr(block, "type_code", "") or "").casefold()
            category = _TYPE_CATEGORY.get(type_code)
            if category is None:
                continue
            text = (
                block.get_language("en")
                if callable(getattr(block, "get_language", None))
                else getattr(block, "en", "")
            )
            text = str(text or "").strip()
            name = str(getattr(block, "name", "") or "").strip()
            if not text or not name:
                continue
            records.append(PdmReferenceRecord(
                manufacturer=manufacturer,
                program=program,
                series_id=series_id,
                series_name=series_name,
                article_nr="",
                category=category,
                source_text=text,
                source_entity_type=f"tCOMd_Text:{type_code}",
                source_entity_id=str(getattr(product, "id", "") or series_id) + ":" + name,
                source_field="en",
                source_context={
                    "pdm_product_id": str(getattr(product, "id", "") or ""),
                    "pdm_product_code": str(getattr(product, "code", "") or ""),
                    "text_block_name": name,
                    "text_block_type": type_code,
                },
            ))
    return records
