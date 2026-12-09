"""Property value domain model."""
from __future__ import annotations

from dataclasses import dataclass


CODE_SOURCE_ORDER_CODE = "order_code"
CODE_SOURCE_MASK = "product_mask"


def normalize_value_code(code) -> str:
    """The one exported spelling of a value code, used by every export path.

    # is a deprecated non-standard fabric flag in PDM order codes (1FD#): production MDBs hold
    the same fabrics without it, so it is dropped here, once, instead of per exporter. Surrounding
    whitespace is stripped; the code is otherwise untouched.
    """
    return str(code or "").replace("#", "").strip()


def genuine_order_code(value) -> str:
    """The stripped PDM code of a genuine ``OrderCodeValue``; "" for a mask/blank-source/blank value."""
    if getattr(value, "code_source", "") != CODE_SOURCE_ORDER_CODE:
        return ""
    return (getattr(value, "code", "") or "").strip()


def is_genuine_order_code(value) -> bool:
    """True for a PDM value whose code is a genuine ``OrderCodeValue`` (never a mask fallback)."""
    return bool(genuine_order_code(value))


def raw_class_value_code(class_value, pdm_values_by_id) -> str:
    """class_value_code before normalisation (kept so collisions the normaliser creates can be reported)."""
    pdm = pdm_values_by_id.get(str(getattr(class_value, "value_id", "") or ""))
    return genuine_order_code(pdm) or (getattr(class_value, "code", "") or "").strip()


def class_value_code(class_value, pdm_values_by_id) -> str:
    """The code export / reduction uses for a ``ClassValue``.

    A genuine PDM Order Code, found through the existing ``ClassValue.value_id``, wins over the
    (possibly stale) class code. Anything else - mask, no code, manual (``manual:...`` or empty id),
    an id with no PDM value - keeps the existing precedence: the class code, stripped.
    """
    pdm = pdm_values_by_id.get(str(getattr(class_value, "value_id", "") or ""))
    return normalize_value_code(genuine_order_code(pdm) or (getattr(class_value, "code", "") or "").strip())


def display_value_code_source(value, class_value=None, decoded_code: str = "") -> str:
    """Return the source that wins effective Class Creation code precedence.

    One of: order_code, class_value, pdm_value, configuration, missing.
    Keeping provenance resolution beside code resolution prevents UI diagnostics
    from independently guessing which source supplied the displayed code.
    """
    if is_genuine_order_code(value):
        return "order_code"
    if (getattr(class_value, "code", "") or "").strip():
        return "class_value"
    if (getattr(value, "code", "") or "").strip():
        return "pdm_value"
    if (decoded_code or "").strip():
        return "configuration"
    return "missing"


def class_creation_code_status(value, class_value=None, decoded_code: str = "") -> str:
    """Return the Class Creation property-colour state for one value.

    ``resolved`` means a genuine PDM Order Code or an already assigned
    Class Creation code. ``inferred`` means the effective code is supplied
    only by configuration decoding. Everything else is ``missing`` for
    status purposes; ProductMaskValue fallback codes are not genuine Order
    Codes and must not make a property appear fully resolved.

    Once Merge/Overwrite stores an accepted code on the ClassValue, the
    value becomes ``resolved`` and returns to the default (black) colour.
    """
    if is_genuine_order_code(value):
        return "resolved"
    stored = (getattr(class_value, "code", "") or "").strip()
    if stored:
        # Class Creation stores a code it INFERRED from the article code on a class value that is
        # still labelled ``source="pdm"``. When PDM carries no code for the value and the stored
        # code is exactly the decoded one, nothing but slicing supplied it: it stays inferred
        # (blue) until PDM, a manual edit that changes it, or Import & Compare supplies the code.
        if (
            getattr(class_value, "source", "pdm") in ("", "pdm")
            and not (getattr(value, "code", "") or "").strip()
            and stored == (decoded_code or "").strip()
        ):
            return "inferred"
        return "resolved"
    if not (getattr(value, "code", "") or "").strip() and (decoded_code or "").strip():
        return "inferred"
    return "missing"

def display_value_code(value, class_value=None, decoded_code: str = "") -> str:
    """Return the displayed code using the same precedence as its source resolver."""
    source = display_value_code_source(value, class_value, decoded_code)
    if source == "order_code":
        return (value.code or "").strip()
    if source == "class_value":
        return (getattr(class_value, "code", "") or "").strip()
    if source == "pdm_value":
        return (getattr(value, "code", "") or "").strip()
    if source == "configuration":
        return (decoded_code or "").strip()
    return ""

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
