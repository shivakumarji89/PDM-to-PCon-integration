"""Portable Class Creation mapping-file payload.

The mapping stores user-authored Class Creation decisions separately from the
PDM source snapshot so they can be restored after a future PDM refresh.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from models.snapshot import Snapshot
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
