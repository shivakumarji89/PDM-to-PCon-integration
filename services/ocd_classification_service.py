"""Shared OCD property-class classification rules.

This is the single classification authority used by the Data Centre OCD loader
and the Article OBX property-selection workflow.
"""
from __future__ import annotations

import re
from typing import Iterable

from services.engineering import class_naming
from services.mdb_classification_service import MdbClassificationService

_CLASS_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9]+")


def classify_ocd_property_class(class_id: str, descriptions: Iterable[str] = ()) -> str:
    """Return Attribute, Option, Excluded, or Unclassified without guessing.

    Finish classes are Options even when a manufacturer-specific class ID also
    contains an Attribute token. Short/Long Text and visual classes stay excluded.
    """
    name_tokens = {
        token.casefold()
        for token in _CLASS_TOKEN_SPLIT.split(str(class_id or ""))
        if token
    }
    description_values = [
        str(value or "").strip()
        for value in descriptions
        if str(value or "").strip()
    ]
    description_tokens = [
        {
            token.casefold()
            for token in _CLASS_TOKEN_SPLIT.split(value)
            if token
        }
        for value in description_values
    ]

    def is_text_control(tokens: set[str]) -> bool:
        return (
            {"short", "text"} <= tokens
            or {"long", "text"} <= tokens
            or "shorttext" in tokens
            or "longtext" in tokens
        )

    if is_text_control(name_tokens) or any(
        is_text_control(tokens) for tokens in description_tokens
    ):
        return "Excluded"

    kind = class_naming.class_kind(class_id)
    if kind == class_naming.VISUAL or name_tokens & {"misc", "miscellaneous", "visual", "graphic"}:
        return "Excluded"

    description_suggestions = set()
    for description in description_values:
        suggestion = MdbClassificationService.suggest_from_description(description)
        if suggestion in {"Attribute", "Option"}:
            description_suggestions.add(suggestion)
        tokens = {
            token.casefold()
            for token in _CLASS_TOKEN_SPLIT.split(description)
            if token
        }
        if tokens & {"misc", "miscellaneous", "visual", "graphic"}:
            description_suggestions.add("Excluded")

    finish_tokens = {"finish", "finishes", "finishing"}
    is_finish = bool(
        name_tokens & finish_tokens
        or any(tokens & finish_tokens for tokens in description_tokens)
    )
    if is_finish:
        return (
            "Option"
            if not description_suggestions or description_suggestions <= {"Option"}
            else "Unclassified"
        )

    if kind == class_naming.ATTRIBUTE:
        return "Attribute"
    if kind == class_naming.OPTION:
        return "Option"

    name_suggestion = MdbClassificationService.suggest(class_id)
    if name_suggestion in {"Attribute", "Option"}:
        return name_suggestion

    if len(description_suggestions) == 1:
        return next(iter(description_suggestions))
    return "Unclassified"
