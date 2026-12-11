"""Portable Class Creation mapping-file payload.

The mapping stores user-authored Class Creation decisions separately from the
PDM source snapshot so they can be restored after a future PDM refresh.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from models.snapshot import Snapshot
from models.engineering import Engineering
from services.snapshot_serialization import (
    engineering_class_from_dict,
    property_definition_from_dict,
)
from services.snapshot_serialization import (
    engineering_class_to_dict,
    property_definition_to_dict,
)


FORMAT = "mk-product-workbench.class-creation-mapping"
FORMAT_VERSION = 1


def build_class_creation_mapping(
    snapshot: Snapshot, *, exported_at: str | None = None
) -> dict[str, Any]:
    """Build a JSON-compatible mapping document without copying PDM source rows."""
    product = snapshot.product
    if product is None:
        raise ValueError("The active snapshot has no product identity.")

    articles = sorted(
        (
            {
                "id": str(article.id or ""),
                "code": str(article.code or ""),
                "name": str(article.name or ""),
            }
            for article in snapshot.articles
        ),
        key=lambda item: (item["code"].casefold(), item["id"]),
    )
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "exported_at": exported_at or datetime.now(timezone.utc).isoformat(),
        "product": {
            "id": str(product.id or ""),
            "code": str(product.code or ""),
            "name": str(product.name or ""),
        },
        "articles": articles,
        "mapping": {
            "engineering_classes": [
                engineering_class_to_dict(cls)
                for cls in (snapshot.engineering.classes if snapshot.engineering else [])
            ],
            "engineering_properties": [
                property_definition_to_dict(prop)
                for prop in (snapshot.engineering.properties if snapshot.engineering else [])
            ],
            "property_selection": {
                str(prop.id): {
                    "selected": bool(prop.selected),
                    "values": {
                        str(value.id): bool(value.selected) for value in prop.values
                    },
                }
                for prop in snapshot.properties if prop.id is not None
            },
            "option_selection": {
                str(option.id): {
                    "selected": bool(option.selected),
                    "values": {
                        str(value.id): bool(value.selected) for value in option.values
                    },
                }
                for option in snapshot.options if option.id is not None
            },
            "config_code_overrides": snapshot.config_code_overrides,
            "config_value_codes": snapshot.config_value_codes,
            "config_ignore_overrides": snapshot.config_ignore_overrides,
            "split_classes_by_group": bool(snapshot.split_classes_by_group),
            "class_group_basis": str(snapshot.class_group_basis or "range"),
            "class_group_names": snapshot.class_group_names,
            "attribute_category": snapshot.attribute_category,
            "attribute_range": snapshot.attribute_range,
            "mdb_export_property_overrides": snapshot.mdb_export_property_overrides,
        },
    }



def apply_class_creation_mapping(snapshot: Snapshot, payload: dict[str, Any]) -> dict[str, int]:
    """Restore saved Class Creation decisions onto a freshly loaded matching PDM snapshot.

    PDM source records are never replaced. Saved engineering assignments are
    restored, while selections and overrides are limited to IDs still present
    in the refreshed PDM snapshot.
    """
    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        raise ValueError("This is not a supported Class Creation mapping file.")
    if payload.get("format_version") != FORMAT_VERSION:
        raise ValueError(
            f"Unsupported mapping version: {payload.get('format_version')!r}."
        )
    product = payload.get("product") or {}
    current_product = snapshot.product
    if current_product is None:
        raise ValueError("Load the target PDM product before importing a mapping.")
    saved_id = str(product.get("id") or "")
    current_id = str(current_product.id or "")
    saved_code = str(product.get("code") or "").strip().casefold()
    current_code = str(current_product.code or "").strip().casefold()
    if saved_id and current_id:
        matches = saved_id == current_id
    else:
        matches = bool(saved_code and saved_code == current_code)
    if not matches:
        raise ValueError(
            "The mapping belongs to a different product. "
            f"File: {product.get('code') or saved_id}; "
            f"Current PDM product: {current_product.code or current_id}."
        )

    mapping = payload.get("mapping")
    if not isinstance(mapping, dict):
        raise ValueError("The mapping file has no valid mapping section.")

    current_property_ids = {str(p.id) for p in snapshot.properties if p.id is not None}
    current_value_ids = {
        str(v.id) for p in snapshot.properties for v in (p.values or []) if v.id is not None
    }
    current_option_ids = {str(o.id) for o in snapshot.options if o.id is not None}
    current_option_value_ids = {
        str(v.id) for o in snapshot.options for v in (o.values or []) if v.id is not None
    }

    engineering = snapshot.engineering or Engineering()
    engineering.classes = [
        engineering_class_from_dict(item)
        for item in mapping.get("engineering_classes", [])
    ]
    engineering.properties = [
        property_definition_from_dict(item)
        for item in mapping.get("engineering_properties", [])
    ]
    snapshot.engineering = engineering

    property_count = value_count = option_count = option_value_count = 0
    for prop in snapshot.properties:
        saved = (mapping.get("property_selection") or {}).get(str(prop.id))
        if saved is None:
            continue
        prop.selected = bool(saved.get("selected", prop.selected))
        property_count += 1
        saved_values = saved.get("values") or {}
        for value in prop.values:
            key = str(value.id)
            if key in saved_values and key in current_value_ids:
                value.selected = bool(saved_values[key])
                value_count += 1

    for option in snapshot.options:
        saved = (mapping.get("option_selection") or {}).get(str(option.id))
        if saved is None:
            continue
        option.selected = bool(saved.get("selected", option.selected))
        option_count += 1
        saved_values = saved.get("values") or {}
        for value in option.values:
            key = str(value.id)
            if key in saved_values and key in current_option_value_ids:
                value.selected = bool(saved_values[key])
                option_value_count += 1

    def keep_known(source, valid_ids):
        return {
            str(key): value for key, value in (source or {}).items()
            if str(key) in valid_ids
        }

    snapshot.config_code_overrides = {
        key: keep_known(value, current_value_ids)
        for key, value in (mapping.get("config_code_overrides") or {}).items()
        if key in current_property_ids
    }
    snapshot.config_value_codes = {
        key: keep_known(value, current_value_ids)
        for key, value in (mapping.get("config_value_codes") or {}).items()
        if key in current_property_ids
    }
    snapshot.config_ignore_overrides = keep_known(
        mapping.get("config_ignore_overrides"), current_property_ids
    )
    snapshot.class_group_names = keep_known(
        mapping.get("class_group_names"), current_property_ids
    )
    snapshot.attribute_category = keep_known(
        mapping.get("attribute_category"), current_property_ids
    )
    snapshot.attribute_range = keep_known(
        mapping.get("attribute_range"), current_property_ids
    )
    snapshot.mdb_export_property_overrides = keep_known(
        mapping.get("mdb_export_property_overrides"), current_property_ids
    )
    snapshot.split_classes_by_group = bool(
        mapping.get("split_classes_by_group", snapshot.split_classes_by_group)
    )
    snapshot.class_group_basis = str(
        mapping.get("class_group_basis", snapshot.class_group_basis or "range")
    )

    return {
        "classes": len(engineering.classes),
        "engineering_properties": len(engineering.properties),
        "properties_matched": property_count,
        "property_values_matched": value_count,
        "options_matched": option_count,
        "option_values_matched": option_value_count,
    }
