"""One selection rule for the per-property "Export MDB" checkbox, shared by every MDB exporter.

The Class Creation page lets the user untick a property so it is not exported
(``snapshot.mdb_export_property_overrides``, keyed by property id, missing = ticked).
The full export, Class Creation, Properties & Values, Text and Relations exports must all
agree on that selection, so they all resolve classes through this module:

* a property is exported **iff** the article/class scope selects it **and** it is not unticked;
* the live engineering classes are never mutated (class copies are returned);
* ``classes_for_article`` itself is untouched, so the Class Creation display is unchanged.
"""
from __future__ import annotations

import copy
from typing import Any

from services.class_creation_selection_service import classes_for_article


def property_export_overrides(snapshot: Any) -> dict[str, bool]:
    """``{property id: ticked}``; empty when nothing was ever unticked."""
    return dict(getattr(snapshot, "mdb_export_property_overrides", None) or {})


def is_property_exported(snapshot: Any, property_id: Any) -> bool:
    return bool(property_export_overrides(snapshot).get(str(property_id), True))


def export_enabled_classes(snapshot: Any, classes: list) -> list:
    """Class copies without the unticked properties; the input list when nothing is unticked."""
    overrides = property_export_overrides(snapshot)
    if not overrides:
        return list(classes or [])
    result = []
    for cls in classes or []:
        export_cls = copy.copy(cls)
        export_cls.properties = [
            assignment for assignment in (getattr(cls, "properties", None) or [])
            if bool(overrides.get(str(getattr(assignment, "property_id", "")), True))
        ]
        result.append(export_cls)
    return result


def classes_for_article_export(snapshot: Any, classes: list, article_id: str, base_of=None) -> list:
    """``classes_for_article`` over the export-enabled properties only.

    A class whose properties are all unticked has nothing to export and is left out (the same as a
    class with no property in the article's scope)."""
    return classes_for_article(snapshot, export_enabled_classes(snapshot, classes), article_id, base_of=base_of)
