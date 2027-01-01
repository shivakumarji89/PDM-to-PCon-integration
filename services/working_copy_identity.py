"""Product and ODB package identity of the MDB working copy.

An MDB that already has a package owns its identity: it is read from the MDB,
never derived from a label. A template has none; the user establishes it on the
working copy, and the Full MDB export creates the product from it.
"""
from __future__ import annotations

from typing import Any

from services.mdb_source_data import source_of
from services.product_mdb_export_service import ProductIdentity

KEY = "product_identity"

FIELDS = (
    "manufacturer_code", "program_code", "program_label",
    "comgroup_code", "comgroup_label", "material_mf", "material_pk",
)


class IdentityError(ValueError):
    """The identity cannot be established as requested."""


def _text(value: Any) -> str:
    return str(value or "").strip()


def native_identity(snapshot: Any) -> dict[str, str] | None:
    """The identity the opened MDB stores, or ``None`` for a template (no package)."""
    rows = source_of(snapshot).get("package") or []
    if not rows:
        return None
    row = list(rows[0]) + [""] * 4
    return {
        "program_code": _text(row[0]), "program_label": _text(row[1]),
        "comgroup_code": _text(row[2]), "comgroup_label": _text(row[3]),
        "manufacturer_code": _text(getattr(snapshot, "export_manufacturer_override", "")),
        "material_mf": _text(getattr(snapshot, "material_manufacturer_code", "")),
        "material_pk": _text(getattr(snapshot, "material_package_code", "")),
    }


def established_identity(snapshot: Any) -> dict[str, str] | None:
    value = (getattr(snapshot, "workflow_state", None) or {}).get(KEY)
    return dict(value) if isinstance(value, dict) and value.get("program_code") else None


def is_template_copy(snapshot: Any) -> bool:
    """True when the working copy was opened from an MDB without a package."""
    source = source_of(snapshot)
    return bool(source) and "package" not in source.get("unread", []) and not source.get("package")


def current_identity(snapshot: Any) -> dict[str, str]:
    """What the exports will use: the MDB's own identity, else the established one."""
    native = native_identity(snapshot)
    if native is None:
        return established_identity(snapshot) or {name: "" for name in FIELDS}
    changes = {
        "program_code": _text(getattr(snapshot, "generation_program", "")),
        "program_label": _text(getattr(snapshot, "generation_program_label", "")),
    }
    return {**native, **{k: v for k, v in changes.items() if v}}


def suggest_identity(label: str, manufacturer_code: str = "hmx") -> dict[str, str]:
    """Prefill for a template: the same label rule the PDM Product export uses."""
    compact = "".join(_text(label).split())
    return {
        "manufacturer_code": manufacturer_code, "program_code": compact.lower(),
        "program_label": _text(label), "comgroup_code": compact.upper(),
        "comgroup_label": _text(label),
        "material_mf": "", "material_pk": "",
    }


def establish_identity(snapshot: Any, values: dict[str, str], *, confirm_change: bool = False) -> dict[str, str]:
    """Store ``values`` as the working copy's identity.

    On an MDB that has a package, only the program code and label and the material
    package can change, and only with ``confirm_change``.
    """
    merged = {**current_identity(snapshot), **{k: _text(v) for k, v in values.items() if k in FIELDS}}
    native = native_identity(snapshot)
    if native is None:
        if not source_of(snapshot):
            raise IdentityError("Open an MDB or template in Repository first.")
        problems = to_product_identity(snapshot, merged).problems()
        if problems:
            raise IdentityError(" ".join(problems))
        snapshot.workflow_state[KEY] = {name: merged.get(name, "") for name in FIELDS}
        if snapshot.product is not None:
            snapshot.product.code = merged["program_code"]
            snapshot.product.name = merged["program_label"]
            snapshot.product.range_name = merged["program_code"]
        if getattr(snapshot, "metadata", None) is not None:
            snapshot.metadata.product_code = merged["program_code"]
    else:
        current = current_identity(snapshot)
        changed = [name for name in FIELDS if merged[name].casefold() != current[name].casefold()]
        if not changed:
            return current
        fixed = [n for n in changed if n in ("manufacturer_code", "comgroup_code", "comgroup_label")]
        if fixed:
            raise IdentityError(
                "The manufacturer and product line of an existing product are kept as the MDB "
                "stores them: " + ", ".join(fixed) + ".")
        if not confirm_change:
            raise IdentityError(
                "This replaces the existing identity (" + ", ".join(changed) + "); confirm the change.")
        problems = to_product_identity(snapshot, merged).problems()
        if problems:
            raise IdentityError(" ".join(problems))
    snapshot.generation_program = merged["program_code"]
    snapshot.generation_program_label = merged["program_label"]
    if native is None:
        snapshot.export_manufacturer_override = merged["manufacturer_code"]
    if merged.get("material_mf") and merged.get("material_pk"):
        snapshot.material_manufacturer_code = merged["material_mf"]
        snapshot.material_package_code = merged["material_pk"]
    return current_identity(snapshot)


def to_product_identity(snapshot: Any, values: dict[str, str] | None = None) -> ProductIdentity:
    """The shared Product/ODB export input. Codes are taken as held, never derived."""
    data = values or current_identity(snapshot)
    mf, pk = _text(data.get("material_mf")), _text(data.get("material_pk"))
    return ProductIdentity(
        manufacturer_code=_text(data.get("manufacturer_code")) or "hmx",
        comgroup_code=_text(data.get("comgroup_code")),
        program_code=_text(data.get("program_code")),
        comgroup_label=_text(data.get("comgroup_label")),
        program_label=_text(data.get("program_label")),
        material_mf=mf or "hmx", material_pk=pk or "basics",
        material_explicit=bool(mf and pk),
        manufacturer_explicit=True,
    )
