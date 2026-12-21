"""EngineeringClass model.

A user-created *class* (the OCD ``tCOMd_Class`` / ``PropertyClass`` concept): a
named grouping of properties. It lives under
:class:`~models.engineering.Engineering` alongside families and property
definitions.

A class stores STRUCTURE, not per-article values. Each property inside a class
is a :class:`ClassPropertyAssignment` that declares:

* ``width`` - maximum character capacity for this property's code segment.
  It remains the configured upper bound used by Class Creation and MDB export.
* ``values`` - the property's :class:`ClassValue` list (``code`` -> ``value``),
  seeded from the linked PDM property and extendable manually. Each article
  consumes the exact length of the matched value code, so mixed one- and
  two-character values do not shift the following property.

Pure data - fields only, no methods, logic, validation or services.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ClassValue:
    """One value of a class property: the reduction ``code`` -> ``value``."""

    value_id: str = ""   # linked PDM PropertyValue id when sourced from PDM
    code: str = ""       # the pre-dot code removed from the article
    value: str = ""      # the value name/meaning
    source: str = "pdm"  # "pdm" | "manual" | "comparison" (applied from Import & Compare)
    text_block: str = ""  # Editable MDB Text-block key for this individual value.


@dataclass
class ClassPropertyAssignment:
    """A property in a class: manual slice width + its code->value list."""

    property_id: str = ""
    property_name: str = ""
    width: int = 0      # maximum character capacity for this property's value codes
    # Authoritative pre-dot reduction order. Lower values are removed first.
    # Kept explicit so placement is no longer an accidental side-effect of UI order.
    placement: int = 0
    type: str = ""      # C=character, L=length, N=number, T=Text
    usage: str = ""     # MDB Usage: Configuration | Graphic
    text_block: str = ""  # MDB Text-block (display key, e.g. Desk_Type)
    configurable: bool = True  # Remaining article segment is configurable through this class property.
    relation_object: str = ""  # Explicit relation-object link owned by Class Creation.
    values: list[ClassValue] = field(default_factory=list)


@dataclass
class EngineeringClass:
    """A named class grouping properties (list order = slice order)."""

    id: str = ""
    name: str = ""
    properties: list[ClassPropertyAssignment] = field(default_factory=list)
