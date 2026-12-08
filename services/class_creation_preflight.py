"""Pure validation rules for the Class Creation / Properties & Values MDB exports.

Everything here runs *before* any MDB write and has no I/O. Findings carry a severity:

* ``blocking`` - the export must stop with zero writes;
* ``warning``  - written, but the user is told;
* ``info``     - context only.

Rules and their evidence are documented in
``docs/03_Workflows/Class_Creation_MDB_Export_Review_Report.md`` (section 12).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: tCOMd_Class.com_ClassName / tCOMd_Property.com_PropName column length.
NAME_LIMIT = 50
#: tCOMd_PropValue.com_PropValueFrom column length.
VALUE_LIMIT = 30

#: Class names are OFML identifiers: letters, digits and underscore only. The grammar is deliberately
#: not widened (no ``.``, ``-`` or space): the CodeScheme token ``<Class>:<Property>`` and the
#: KeyValueList format ``<Class>.<Property>=<Value>`` both rely on it.
_CLASS_NAME = re.compile(r"[A-Za-z0-9_]+")
_TOKEN = re.compile(r"[A-Za-z0-9_]+:[A-Za-z0-9_]+")
_RESERVED_VALUES = {"VOID"}


#: Columns written explicitly so a new row never inherits them from the prototype row (the prototype
#: is simply the first row of the table). Values follow the ProductStudio-authored rows: every
#: property obligatory, no restrictions/multi-option, print code '0', no transaction status.
PROPERTY_DEFAULTS: dict[str, object] = {
    "com_PropPrintCode": "0", "com_PropObligatory": True, "com_PropAddValues": False,
    "com_PropRestrictable": False, "com_MultiOption": False, "com_PropEAPos": 0,
    "com_StatusInfoID": None,
}
VALUE_DEFAULTS: dict[str, object] = {
    "com_PropValOpCodeTo": "", "com_PropValueTo": "", "com_PropValueRaster": "",
    "com_PropValSuppressText": False, "com_TransferFilterString": None, "com_DateFrom": None,
    "com_DateTo": None, "com_PropInfoPic": None, "com_StatusInfoID": None,
}


def explicit_defaults(proto: dict, defaults: dict) -> dict:
    """The explicit defaults for the columns this table's prototype actually has (a stand-in or older
    schema without a column is left alone; the engine default then applies)."""
    return {name: value for name, value in defaults.items() if name in proto}


@dataclass
class PreflightResult:
    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocking

    def merge(self, other: "PreflightResult") -> "PreflightResult":
        self.blocking.extend(other.blocking)
        self.warnings.extend(other.warnings)
        self.info.extend(other.info)
        return self

    def error_text(self, limit: int = 8) -> str:
        shown = self.blocking[:limit]
        more = len(self.blocking) - len(shown)
        text = "Export blocked - nothing was written:\n- " + "\n- ".join(shown)
        return text + (f"\n- ... and {more} more" if more > 0 else "")

    def as_dict(self) -> dict[str, list[str]]:
        return {"blocking": list(self.blocking), "warnings": list(self.warnings), "info": list(self.info)}


def is_valid_class_name(name: str) -> bool:
    return bool(_CLASS_NAME.fullmatch(str(name or ""))) and len(str(name)) <= NAME_LIMIT


def check_class_names(names: list[str]) -> PreflightResult:
    """V1: OFML identifier, <= 50 characters, unique case-insensitively."""
    result = PreflightResult()
    seen: dict[str, str] = {}
    for name in dict.fromkeys(str(n or "") for n in names):
        if not name:
            result.blocking.append("A class has an empty name.")
            continue
        if not _CLASS_NAME.fullmatch(name):
            bad = "".join(sorted({c for c in name if not re.fullmatch(r"[A-Za-z0-9_]", c)}))
            result.blocking.append(
                f"Class name '{name}' is not a valid OFML identifier (illegal character(s): {bad!r}). "
                "Only letters, digits and '_' are allowed in a class name; the class is built from the "
                "article's base code, so correct that code/class before exporting."
            )
        elif len(name) > NAME_LIMIT:
            result.blocking.append(f"Class name '{name}' is longer than {NAME_LIMIT} characters.")
        elif name[0].isdigit():
            result.warnings.append(f"Class name '{name}' starts with a digit.")
        key = name.casefold()
        if key in seen and seen[key] != name:
            result.blocking.append(f"Class names '{seen[key]}' and '{name}' differ only by case.")
        seen.setdefault(key, name)
    return result


def scheme_tokens(body: str) -> list[str]:
    """Strict ``Class:Property`` tokens of a **generated** CodeScheme body.

    The body is split on ``,`` and every element is validated whole, so a malformed token can never be
    silently cut down to a valid-looking suffix. Raises ``ValueError`` on a malformed token."""
    tokens: list[str] = []
    for element in str(body or "").split(","):
        item = element.strip()
        if not item or item == "@" or ":" not in item:
            continue
        if not _TOKEN.fullmatch(item):
            raise ValueError(f"Malformed CodeScheme token '{item}' (expected Class:Property).")
        tokens.append(item)
    return tokens


def existing_scheme_tokens(body: str) -> set[str]:
    """Tokens already present in a body read from the MDB. Lenient: table calls and other literal
    elements the manufacturer allows are simply not tokens, and the body itself is never rewritten."""
    return {e.strip() for e in str(body or "").split(",") if _TOKEN.fullmatch(e.strip())}


def check_value_codes(property_label: str, codes: list[str], *, text_type: bool = False) -> PreflightResult:
    """V3: engine and vendor rules for the codes one property will carry."""
    result = PreflightResult()
    seen: dict[str, str] = {}
    for code in codes:
        if not code:
            result.blocking.append(f"{property_label}: empty value code.")
            continue
        if len(code) > VALUE_LIMIT:
            result.blocking.append(f"{property_label}: value code '{code}' is longer than {VALUE_LIMIT} characters.")
        if not text_type and any(ch.isspace() for ch in code):
            result.blocking.append(f"{property_label}: value code '{code}' contains a space (not allowed for character properties).")
        if code.upper() in _RESERVED_VALUES:
            result.blocking.append(f"{property_label}: value code '{code}' is reserved.")
        key = code.casefold()
        if key in seen and seen[key] != code:
            result.blocking.append(f"{property_label}: value codes '{seen[key]}' and '{code}' collide (case-insensitive).")
        seen.setdefault(key, code)
    return result


def required_digits(*, declared: int = 0, width: int = 0, codes: list[str] | None = None) -> int:
    """``PropDigits``: never smaller than the longest exported code or the class slice width.

    Real MDBs always satisfy ``PropDigits >= max(len(code))``; Digits may exceed the longest code
    (PDM-derived ``declared`` is kept as a floor). Minimum 1."""
    longest = max((len(c) for c in (codes or [])), default=0)
    return max(1, int(declared or 0), int(width or 0), longest)
