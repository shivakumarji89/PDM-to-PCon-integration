"""Shared OAP identifier naming rules, based on the pCon OAP Styleguide 1.4.

UI forms collect editable suffixes; model builders own the final table-specific prefix.
"""
from __future__ import annotations

import re

# Prefixes documented by OAP-Styleguide_en.pdf. Action-kind prefixes are the
# suffix after AC_ used by the model's action builder.
ACTION_PREFIXES = {
    "NoAction": "AC_NA_", "PropChange": "AC_PC_", "PropEdit": "AC_PE_",
    "CreateObj": "AC_CO_", "ShowMedia": "AC_SM_", "ActionChoice": "AC_choice_",
    "MethodCall": "AC_call_", "Message": "AC_MSG_", "DimChange": "AC_DC_",
    "DeleteObj": "AC_DL_", "SelectObj": "AC_SO_",
}
TABLE_PREFIXES = {
    "interactor": "IA_", "action": "AC_", "action_choice": "ACH_", "action_list": "ACL_",
    "create_object": "CO_", "dimension_change": "DC_", "external_media": "XM_",
    "image": "IMG_", "method_call": "MC_", "message": "MSG_",
    "num_triple": "NT_", "type": "OAP_", "object": "OB_",
    "property_change": "PC_", "property_edit": "PE_", "property_edit_property": "PE_PR_",
    "property_edit_class": "PE_CL_", "text": "TXT_", "text_title": "TXT_Title_",
    "action_delete_object": "AC_DL_", "action_select_object": "AC_SO_",
}

SUGGESTIONS = {
    "interactor": "addItem", "NoAction": "noAction", "PropChange": "changeProperty",
    "PropEdit": "editProperties", "CreateObj": "createObject", "ShowMedia": "showMedia",
    "ActionChoice": "chooseOption", "Message": "showMessage", "DimChange": "changeDimension",
    "DeleteObj": "deleteObject", "SelectObj": "selectObject", "text": "newText",
    "image": "newImage", "object": "newObject",
}


def normalize_suffix(value: str, prefix: str = "") -> str:
    """Accept either an editable suffix or a full ID pasted by the user."""
    result = str(value or "").strip()
    if prefix and result.startswith(prefix):
        result = result[len(prefix):]
    error = validate_oap_id(result)
    if error:
        raise ValueError(error)
    return result


def suggest_suffix(category: str, fallback: str = "newElement") -> str:
    """Return a short editable default; never invents an OAP ID by itself."""
    return SUGGESTIONS.get(category, fallback)


def validate_oap_id(value: str, *, symbol: bool = False) -> str | None:
    """Return a human-readable validation error, or None when the ID is legal."""
    if not value:
        return "Enter an identifier."
    pattern = r"[A-Za-z_][A-Za-z0-9_]*" if symbol else r"[A-Za-z_][A-Za-z0-9_-]*"
    if not re.fullmatch(pattern, value):
        allowed = "letters, digits, underscores and hyphens" if not symbol else "letters, digits and underscores"
        return f"Use {allowed}; the first character cannot be a digit."
    return None


def build_oap_id(category: str, name: str) -> str:
    """Build a full identifier from the shared Styleguide prefix registry."""
    try:
        prefix = TABLE_PREFIXES[category]
    except KeyError as exc:
        raise ValueError(f"Unknown OAP identifier category: {category}") from exc
    return prefix + normalize_suffix(name, prefix)


def method_call_action_id(method_call_id: str) -> str:
    """The styleguide requires MC_<key> to pair with AC_call_<key>."""
    if not method_call_id.startswith("MC_"):
        raise ValueError("A MethodCall ID must start with MC_.")
    return "AC_call_" + method_call_id[3:]
