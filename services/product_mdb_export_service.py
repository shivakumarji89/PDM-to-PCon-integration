"""Product Workflow: dependency-aware Manufacturer, ComGroup and Package creation/resolution.

Owns the Product identity tables in an OCD ``pcr_data_com_ocd.mdb``:

* ``tCOMd_Manufacturer``  matched by ``reg_ManufacturerCode``; copied from a trusted template when absent.
* ``tCOMd_ComGroup``      the product line, matched by ``(com_ManufacturerID, com_ComGroupCode)``.
* ``tCOMd_Package``       the program, matched by ``reg_ProgramCode``.
* ``tCOMd_OfmlType``      the per-package type rows, created only for a *new* package.

New records are planned with explicit parent IDs and are ordered using the destination MDB's
actual foreign-key metadata before the transaction is executed. Distribution regions are
reused or copied from the trusted template when required.

Rules (all verified against the reference ``Ratio_Rebuild`` MDB):

* IDs are never matched on and never changed; new IDs are MAX+1.
* Existing rows are never overwritten implicitly. A differing label / material / ComGroup
  link is reported field by field and only written when ``approve_overwrite=True``.
* Rows absent from the identity (other ComGroups / Packages) are never touched or deleted.
* A repeated export finds the rows by key and writes nothing.
* A new Package is built from a *donor* package of the same manufacturer (lowest
  ``com_PackageID``): its flags, region, language and validity are copied, so the new
  package is a valid sibling. Version is ``1.0.0`` and the release date is today.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import os
from pathlib import Path
from typing import Any

from services.base_service import BaseService
from services import mdb_read_cache
from services.mdb_service import MDBProviderUnavailableError

T_MF, T_GRP, T_PKG, T_OFML, T_REGION = (
    "tCOMd_Manufacturer", "tCOMd_ComGroup", "tCOMd_Package", "tCOMd_OfmlType",
    "tCOMd_DistributionRegion",
)
_DEFAULT_MANUFACTURER = "hmx"
_DEFAULT_MATERIAL_PACKAGE = "basics"
#: Package columns that are never copied from the donor.
_PKG_NOT_COPIED = {
    "com_PackageID", "reg_ProgramCode", "reg_ProgramLabel", "com_ComGroupID",
    "reg_VersionMajor", "reg_VersionMinor", "reg_VersionBuild", "reg_ReleaseDate",
    "reg_ReleaseDescription", "com_StatusInfoID", "com_MaterialMF", "com_MaterialPK",
}
_BRIDGE_DATE = re.compile(r"^/Date\((-?\d+)\)/$")


@dataclass(frozen=True)
class ProductIdentity:
    """The Product panel's identity; the single input of this workflow."""

    manufacturer_code: str
    comgroup_code: str          # Product Line
    program_code: str
    comgroup_label: str
    program_label: str
    material_mf: str = _DEFAULT_MANUFACTURER
    material_pk: str = _DEFAULT_MATERIAL_PACKAGE
    material_explicit: bool = False
    #: True only when the Product panel carries an explicit manufacturer override. Session-bound
    #: (coordinator) exports re-point the package/group manufacturer only in that case.
    manufacturer_explicit: bool = False
    pdm_range_id: str = ""

    @classmethod
    def from_snapshot(cls, snapshot) -> "ProductIdentity":
        """Resolve the export identity from the persisted snapshot in one place."""
        return cls.from_product(snapshot.product, snapshot)

    @classmethod
    def from_product(cls, product, snapshot=None) -> "ProductIdentity":
        """Resolve product-derived identity plus any persisted Engineering Context overrides."""
        program_label_override = (
            getattr(snapshot, "generation_program_label", "") or ""
        ).strip()
        program_label = (
            program_label_override
            or (getattr(product, "range_name", "") or "").strip()
        )
        # One human-readable label is the source of both MDB identifiers.
        # Spaces are removed; casing distinguishes Program Code from Product Line.
        compact_label = "".join(program_label.split())
        program = compact_label.lower()
        series = compact_label.upper()
        manufacturer_override = (
            getattr(snapshot, "export_manufacturer_override", "") or ""
        ).strip()
        manufacturer_code = manufacturer_override or _DEFAULT_MANUFACTURER
        raw_material_mf = (getattr(snapshot, "material_manufacturer_code", "") or "").strip()
        raw_material_pk = (getattr(snapshot, "material_package_code", "") or "").strip()
        legacy_default = (raw_material_mf.casefold(), raw_material_pk.casefold()) in {
            ("", ""), ("hmx", "basics")
        }
        # An MDB-sourced snapshot carries the values stored in that MDB: keep them exactly.
        if (getattr(getattr(snapshot, "metadata", None), "source", "") == "MDB"
                and raw_material_mf and raw_material_pk):
            legacy_default = False
        # Manufacturer-aware fallback for projects that still carry the historical HM defaults.
        if legacy_default and manufacturer_code.casefold() in {"kno", "knoll"}:
            material_mf, material_pk = "kno", "os_basics"
        else:
            material_mf = raw_material_mf or _DEFAULT_MANUFACTURER
            material_pk = raw_material_pk or _DEFAULT_MATERIAL_PACKAGE
        range_override = (
            getattr(snapshot, "export_pdm_range_id_override", "") or ""
        ).strip()
        range_id = range_override or str(getattr(product, "series_id", "") or "").strip()
        return cls(
            manufacturer_code=manufacturer_code,
            comgroup_code=series,
            program_code=program,
            comgroup_label=program_label,
            program_label=program_label,
            material_mf=material_mf,
            material_pk=material_pk,
            material_explicit=not legacy_default,
            manufacturer_explicit=bool(manufacturer_override),
            pdm_range_id=range_id,
        )

    def problems(self) -> list[str]:
        out = []
        required = (
            ("Manufacturer", self.manufacturer_code, 32),
            ("Product Line", self.comgroup_code, 16),
            ("Product Line Label", self.comgroup_label, 64),
            ("Program Code", self.program_code, 32),
            ("Program Label", self.program_label, 64),
            ("Material MF", self.material_mf, 32),
            ("Material PK", self.material_pk, 32),
        )
        for name, value, limit in required:
            text = str(value or "").strip()
            if not text:
                out.append(f"{name} is empty.")
            elif len(text) > limit:
                out.append(f"{name} exceeds the MDB limit of {limit} characters.")
        return out


@dataclass
class ProductPlan:
    identity: ProductIdentity
    mdb_path: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    manufacturer: dict[str, Any] = field(default_factory=dict)
    #: table -> "unchanged" | "new" | "different"
    status: dict[str, str] = field(default_factory=dict)
    #: field-level differences of existing rows: {table, key, field, existing, incoming}
    differences: list[dict[str, Any]] = field(default_factory=list)
    inserts: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    #: Supporting records missing from an EXISTING package (created only when approved).
    supporting: list[dict[str, Any]] = field(default_factory=list)
    mdb_only: dict[str, int] = field(default_factory=dict)
    #: Non-empty when the target has no package of this manufacturer and the defaults (package
    #: flags, region, language, validity, OfmlTypes) come from this template MDB (read only).
    defaults_from: str = ""
    #: Human-readable evidence for the donor in ``defaults_from`` (path, consensus, dissenters).
    donor_evidence: list[str] = field(default_factory=list)
    comgroup_id: Any = None
    package_id: Any = None

    @property
    def pending_overwrite(self) -> int:
        return len(self.differences)

    def updates_for(self, approved: Any) -> list[dict[str, Any]]:
        """Bridge update ops for the approved differences only (one op per record).

        ``approved`` is ``True`` (all) or a set of ``(table, record key, field)``.
        """
        grouped: dict[tuple, dict[str, Any]] = {}
        for d in self.differences:
            if approved is not True and (d["table"], d["key"], d["field"]) not in (approved or ()):
                continue
            op = grouped.setdefault((d["table"], tuple(sorted(d["where"].items()))), {
                "op": "update", "table": d["table"], "set": {}, "where": d["where"]})
            op["set"][d["field"]] = d["incoming"]
        return list(grouped.values())

    @property
    def updates(self) -> list[dict[str, Any]]:
        return self.updates_for(True)

    workflow = "product"

    def counts(self) -> dict[str, dict[str, int]]:
        """Per-table ``insert`` / ``unchanged`` / ``update`` counts (the coordinator's preview shape)."""
        inserts = {t: len(r) for t, r in self.inserts}
        updates: dict[str, int] = {}
        for op in self.updates:
            updates[op["table"]] = updates.get(op["table"], 0) + 1
        tables = [t for t in (T_MF, T_GRP, T_PKG, T_OFML, T_REGION)
                  if t in self.status or t in inserts or t in updates]
        return {t: {"insert": inserts.get(t, 0), "update": updates.get(t, 0),
                    "unchanged": 1 if self.status.get(t) == "unchanged" else 0} for t in tables}

    def summary(self) -> dict[str, Any]:
        return {
            "status": dict(self.status),
            "inserts": {t: len(r) for t, r in self.inserts},
            "differences": len(self.differences),
            "supporting_missing": sum(len(x["rows"]) for x in self.supporting),
            "mdb_only": dict(self.mdb_only),
        }


def _norm(value: Any) -> str:
    return str(value if value is not None else "").strip().lower()


def _date_literal(value: Any) -> Any:
    """Bridge read format ``/Date(ms)/`` -> Access literal the bridge accepts for writes."""
    if isinstance(value, str):
        m = _BRIDGE_DATE.match(value)
        if m:
            # Epoch arithmetic, not fromtimestamp(): a 9999-12-31 validity end overflows it on Windows.
            offset = datetime.now().astimezone().utcoffset() or timedelta(0)
            try:
                day = datetime(1970, 1, 1) + timedelta(milliseconds=int(m.group(1))) + offset
            except OverflowError:
                return "#9999-12-31 00:00:00#"
            return f"#{day:%Y-%m-%d} 00:00:00#"
    return value


# -- donor discovery helpers -------------------------------------------------------------

#: Donor tables are cached process-wide in :mod:`services.mdb_read_cache` (keyed by normalised path and
#: invalidated when the file's size or modified time changes) under this key. Read paths only.
_DONOR_CACHE_KEY = "donor_tables"
#: More repository MDBs than this are refused instead of sampled (a sample would be order-dependent).
_MAX_REPOSITORY_DONOR_SCAN = 100
_MANUFACTURER_ALIASES = {
    "hmx": {"hmx", "herman miller", "hermanmiller", "hm"},
    "kno": {"kno", "knoll"},
}
#: Everything the planner needs from a donor package (see ``_plan_new_package``).
_DONOR_PACKAGE_REQUIRED = (
    "com_DistributionRegionID", "reg_ProgramCode", "reg_ProgramLabel", "com_ComGroupID",
    "com_DataValidFrom", "com_DataValidTo", "com_RelLanguageCode", "com_ExportOAMVersion",
    "com_ExportOCDVersion", "com_ExportProgInfo", "com_ExportEpdfProductdb", "com_PlaceHolderOn",
    "com_NeedsAddPrices", "com_NeedSumOrder", "com_ArtSpecMode", "com_MaterialMF", "com_MaterialPK",
)
_DONOR_REGION_REQUIRED = ("com_ManufacturerID", "reg_DistributionRegionCode", "reg_DistributionRegionLabel",
                          "com_TextCat1", "com_TextUseCat2", "sys_ISOLanguageCode")
_DONOR_OFML_REQUIRED = ("com_OfmlTypeLabel", "com_OfmlTypeMF", "com_OfmlTypePK", "com_OfmlTypeName")
#: Fingerprint: the default values a donor contributes. Verified against the 14 Tables repository MDBs.
_FP_PACKAGE = ("com_RelLanguageCode", "com_ExportOAMVersion", "com_ExportOCDVersion", "com_ExportProgInfo",
               "com_ExportEpdfProductdb", "com_PlaceHolderOn", "com_NeedsAddPrices", "com_NeedSumOrder",
               "com_ArtSpecMode", "com_DataValidTo", "com_VarCondVariable", "com_TransferFilterString",
               "com_MaxArtSpecLength", "com_MaterialMF", "com_MaterialPK")
_FP_REGION = ("reg_DistributionRegionCode", "reg_DistributionRegionLabel", "com_TextCat1",
              "com_TextCat2", "com_TextUseCat2", "sys_ISOLanguageCode")
#: Copied from the donor but series- or template-local (dates and filter / status IDs). They are not
#: part of the fingerprint; the representative donor is the member closest to the group's modal values.
_REPRESENTATIVE_FIELDS = (
    ("package", "com_DataValidFrom"),
    ("region", "com_PackageTFilterID"), ("region", "com_ArticleTFilterID"),
    ("region", "com_PropValTFilterID"), ("region", "com_ArtBaseTFilterID"),
    ("region", "com_StatusInfoID"), ("region", "com_ParentDistributionRegionID"),
)


def _norm_path(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _donor_queries() -> dict[str, str]:
    """The five tables a donor/target MDB is read for (one bridge launch)."""
    return {
        "mf": f"SELECT * FROM [{T_MF}]",
        "grp": f"SELECT * FROM [{T_GRP}]",
        "pkg": f"SELECT * FROM [{T_PKG}]",
        "ofml": f"SELECT * FROM [{T_OFML}]",
        "region": f"SELECT * FROM [{T_REGION}]",
    }


def _blank(row: dict[str, Any], name: str) -> bool:
    value = row.get(name)
    return value is None or str(value).strip() == ""


def _file_signature(path: Any) -> tuple[int, int] | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


@dataclass
class DonorResolution:
    """The single result of donor discovery; shared by the planner and the Required Defaults panel."""

    source: str = ""
    path: str | None = None
    package_id: Any = None
    agreeing: list[str] = field(default_factory=list)
    dissenting: list[str] = field(default_factory=list)
    total: int = 0
    log: list[str] = field(default_factory=list)
    error: str = ""
    pending: bool = False

    def evidence(self) -> list[str]:
        if not self.path:
            return []
        lines = [f"Defaults donor: {self.path}",
                 f"Selected by: {self.source}"
                 + (f" (package ID {self.package_id})" if self.package_id is not None else "")]
        if self.agreeing:
            lines.append(f"Consensus: {len(self.agreeing)} of {self.total} repository MDBs agree on these defaults.")
        lines.extend(f"Dissenting: {text}" for text in self.dissenting)
        return lines


def _donor_packages(tables: dict[str, list[dict[str, Any]]], manufacturer_code: str | None
                    ) -> tuple[list[dict[str, Any]], list[str], int]:
    """Complete donor packages (lowest ID first) of ``tables``, why others were rejected, and how many exist.

    A package is complete only if the package row, its single distribution region and its OfmlType
    rows carry every field the planner copies, and the OfmlTypes are the common defaults (none whose
    ``com_OfmlTypePK`` is the package's own program code, i.e. series-specific). The same row set is
    used to validate, fingerprint and copy - validation and copying can never pick different packages.
    """
    mf_rows = [r for r in tables.get("mf", [])
               if manufacturer_code is None or _norm(r.get("reg_ManufacturerCode")) == _norm(manufacturer_code)]
    if manufacturer_code is not None and len(mf_rows) != 1:
        return [], [f"manufacturer {manufacturer_code!r} found {len(mf_rows)} time(s) in tCOMd_Manufacturer"], 0
    mf_ids = {r.get("com_ManufacturerID") for r in mf_rows}
    group_ids = {g.get("com_ComGroupID") for g in tables.get("grp", [])
                 if manufacturer_code is None or g.get("com_ManufacturerID") in mf_ids}
    packages = sorted((p for p in tables.get("pkg", []) if p.get("com_ComGroupID") in group_ids),
                      key=lambda p: p.get("com_PackageID") or 0)
    if not packages:
        return [], ["tCOMd_Package has no package row to copy defaults from"], 0
    eligible: list[dict[str, Any]] = []
    problems: list[str] = []
    for package in packages:
        name = f"package {package.get('reg_ProgramCode')!r}"
        regions = [r for r in tables.get("region", [])
                   if r.get("com_DistributionRegionID") == package.get("com_DistributionRegionID")]
        if len(regions) != 1:
            problems.append(f"{name}: distribution region {package.get('com_DistributionRegionID')!r} "
                            f"resolves to {len(regions)} row(s)")
            continue
        types = [o for o in tables.get("ofml", []) if o.get("com_PackageID") == package.get("com_PackageID")]
        missing = [f for f in _DONOR_PACKAGE_REQUIRED if _blank(package, f)]
        missing += [f for f in _DONOR_REGION_REQUIRED if _blank(regions[0], f)]
        if not types or any(_blank(o, f) for o in types for f in _DONOR_OFML_REQUIRED):
            missing.append("complete tCOMd_OfmlType rows")
        if missing:
            problems.append(f"{name} is missing " + ", ".join(missing))
            continue
        own = _norm(package.get("reg_ProgramCode"))
        specific = [o.get("com_OfmlTypeLabel") for o in types if _norm(o.get("com_OfmlTypePK")) == own]
        if specific:
            problems.append(f"{name} has series-specific OfmlType rows {specific} (not common defaults)")
            continue
        eligible.append({"package": package, "region": regions[0], "ofml": types})
    return eligible, problems, len(packages)


def _eligible_donors(tables: dict[str, list[dict[str, Any]]], manufacturer_code: str | None
                     ) -> tuple[list[dict[str, Any]], list[str]]:
    """Donors of the manufacturer; a generic category template without that manufacturer offers any package."""
    eligible, problems, existing = _donor_packages(tables, manufacturer_code)
    if not eligible and existing == 0 and manufacturer_code is not None:
        generic, generic_problems, _ = _donor_packages(tables, None)
        if generic:
            return generic, []
        problems = problems + generic_problems
    return eligible, problems


def _donor_fingerprint(candidate: dict[str, Any]) -> dict[Any, Any]:
    def clean(value):
        return value.strip() if isinstance(value, str) else value

    package, region = candidate["package"], candidate["region"]
    fp: dict[Any, Any] = {("package", k): clean(package.get(k)) for k in _FP_PACKAGE}
    fp.update({("region", k): clean(region.get(k)) for k in _FP_REGION})
    fp[("region", "root")] = region.get("com_ParentDistributionRegionID") is None
    fp[("ofml", "rows")] = tuple(sorted(
        tuple(clean(o.get(k)) for k in _DONOR_OFML_REQUIRED) for o in candidate["ofml"]))
    return fp


class ProductMdbExportService(BaseService):
    """Preview and perform the Product Workflow's incremental MDB export."""

    #: Read-only category template MDB used for defaults when the target has no package of the
    #: manufacturer to copy from (set by the caller; see :meth:`default_template`).
    template_path: str | Path | None = None

    #: Cache-only mode (see :meth:`required_default_items_cached`): MDB reads are refused and recorded.
    _cache_only: bool = False
    _cache_missed: bool = False

    def required_default_items_cached(self, snapshot, repository_info: dict | None = None,
                                      target_mdb_path: str | Path | None = None) -> list[dict[str, str]] | None:
        """:meth:`required_default_items` served purely from the read cache, never opening an MDB.

        Returns ``None`` when any needed MDB is not cached (the caller must then compute the items on a
        worker thread). Safe to call on the UI thread.
        """
        self._cache_only, self._cache_missed = True, False
        try:
            items = self.required_default_items(snapshot, repository_info, target_mdb_path)
            return None if self._cache_missed else items
        finally:
            self._cache_only = False

    def default_template(self, snapshot, repository_info: dict | None,
                         exclude: str | Path | None = None, scan: bool = True) -> str | None:
        """Resolve package defaults independently from manufacturer master data.

        ``exclude`` is the target MDB: it is never offered as a discovered donor. ``scan=False`` never
        opens uncached repository MDBs (UI refresh); the result is then ``pending`` instead of guessed.
        The outcome, including evidence, is left on ``self.donor_resolution``.
        """
        repo = repository_info or {}
        selected = str(repo.get("ocd_path") or "")
        identity = ProductIdentity.from_snapshot(snapshot)
        code = identity.manufacturer_code
        excluded = _norm_path(exclude) if exclude else None
        self.manufacturer_template_path = None
        resolution = self.donor_resolution = DonorResolution()
        self.donor_search_log = resolution.log
        self.donor_package_id = None

        def finish(path, source: str) -> str:
            resolution.path, resolution.source = str(path), source
            tables, _problem = self._donor_tables(path)
            if tables:
                eligible, _ = _eligible_donors(tables, code)
                if eligible:
                    resolution.package_id = eligible[0]["package"].get("com_PackageID")
            self.donor_package_id = resolution.package_id
            self.manufacturer_template_path = self._resolve_manufacturer_template(code, str(path))
            return str(path)

        # The selected Open Repository template is the strongest package-default source.
        # It need not contain this manufacturer: manufacturer master data is resolved separately.
        if repo.get("is_template") and selected and Path(selected).is_file():
            # Preserve the explicitly selected source even when it is only partially populated.
            # The planner validates each required dependency and reports the exact missing records.
            path = finish(selected, "selected Open Repository template")
            self.manufacturer_template_path = self._resolve_manufacturer_template(code, selected)
            return path

        manufacturer_source = self._resolve_manufacturer_template(code)
        if manufacturer_source:
            self.manufacturer_template_path = manufacturer_source

        wanted_names = _MANUFACTURER_ALIASES.get(code.strip().casefold(), {code.strip().casefold()})
        roots = getattr(self.context.config, "template_browser_roots", {}) or {}
        candidates: list[Path] = []
        for label, root_text in roots.items():
            label_key = str(label).strip().casefold()
            if label_key not in wanted_names and not any(name in label_key for name in wanted_names):
                continue
            root = Path(root_text)
            if root.is_dir():
                candidates.extend(sorted(root.glob("*/pcr_data_com_ocd.mdb")))
                direct = root / "pcr_data_com_ocd.mdb"
                if direct.is_file():
                    candidates.append(direct)
        if excluded:
            candidates = [path for path in candidates if _norm_path(path) != excluded]

        package_candidates = [
            path for path in candidates
            if path.is_file() and self._template_has_package_defaults(path)
        ]
        if not candidates:
            resolution.log.append(
                "Template roots checked, no pcr_data_com_ocd.mdb found: "
                + (", ".join(f"{k}={v}" for k, v in roots.items()) or "none configured"))
        if len(package_candidates) == 1:
            return finish(package_candidates[0], "configured manufacturer template")

        from services import ocd_export_service as _ocd
        product = getattr(snapshot, "product", None)
        kind = (getattr(snapshot, "generation_template", "") or (
            _ocd.OcdExportService._infer_template(product) if product is not None else "")).strip().lower()
        if len(package_candidates) > 1:
            category = str(getattr(product, "category", "") or "").strip().casefold()
            tokens = [value.casefold() for value in (kind, category) if value]
            narrowed = [path for path in package_candidates
                        if any(token in path.parent.name.casefold() for token in tokens)]
            if len(narrowed) > 1:
                # Variants of one category (Seating_Template, Seating_N1_Template): only the plain
                # "<category>_template" is the generic default; a variant is never guessed.
                exact = [path for path in narrowed
                         if path.parent.name.casefold() in {f"{token}_template" for token in tokens}]
                if len(exact) == 1:
                    narrowed = exact
            if len(narrowed) == 1:
                return finish(narrowed[0], "category template")
            resolution.log.append(
                "Ambiguous: several templates carry usable package defaults and none is the plain "
                "category template: " + "; ".join(str(p) for p in package_candidates))

        found = _ocd._template_for_kind(kind) if kind else None
        if (found is not None and Path(found).is_file()
                and not (excluded and _norm_path(found) == excluded)
                and self._template_has_package_defaults(found)):
            return finish(found, "bundled category template")

        # No usable template: derive the donor from the manufacturer's existing repository MDBs of the
        # same category by strict consensus. The target MDB is excluded and nothing is ever written.
        if self._repository_donor(code, kind, getattr(product, "category", ""), excluded, scan, resolution):
            self.donor_package_id = resolution.package_id
            self.manufacturer_template_path = self._resolve_manufacturer_template(code, str(resolution.path))
            return str(resolution.path)
        return None

    @staticmethod
    def _root_fits_manufacturer(label: Any, root_text: Any, wanted: set[str]) -> bool:
        """A repository root is scanned only when its label or path names the manufacturer."""
        haystack = f"{label} {root_text}".casefold().replace(" ", "")
        names = {n.replace(" ", "") for n in wanted if len(n.replace(" ", "")) >= 3}
        return any(name in haystack for name in names)

    def _repository_donor(self, manufacturer_code: str, kind: str, category: Any,
                          excluded: str | None, scan: bool, resolution: DonorResolution) -> bool:
        """Consensus donor from the manufacturer's repository MDBs of the product's category.

        Rule: every readable MDB carrying exactly one row of this manufacturer is a voter. Each
        contributes its lowest-ID *complete* package (see ``_donor_packages``) as a fingerprint of the
        defaults it would copy. A fingerprint wins only with a strict majority of all voters; otherwise
        the search fails and reports the differences. Alphabetical order is never a tie-breaker.
        """
        roots = getattr(self.context.config, "repository_browser_roots", {}) or {}
        wanted = _MANUFACTURER_ALIASES.get(manufacturer_code.strip().casefold(), {manufacturer_code.strip().casefold()})
        tokens = {t for t in (str(kind or "").casefold().replace("hm_", ""),
                              str(category or "").strip().casefold()) if t}
        paths: list[Path] = []
        for label, root_text in roots.items():
            name = str(label).casefold()
            if not any(token in name or name in token for token in tokens):
                continue
            if not self._root_fits_manufacturer(label, root_text, wanted):
                resolution.log.append(
                    f"Repository root {label}={root_text} skipped: it is not a {manufacturer_code!r} root.")
                continue
            root = Path(root_text)
            if not root.is_dir():
                resolution.log.append(f"Repository root {label}={root_text} does not exist.")
                continue
            for candidate in sorted(root.glob("*/pcr_data_com_ocd.mdb")):
                if excluded and _norm_path(candidate) == excluded:
                    resolution.log.append(f"{candidate}: skipped, it is the target MDB.")
                    continue
                paths.append(candidate)
        if not paths:
            resolution.log.append("No repository MDBs of this manufacturer and category were found to search.")
            return False
        if len(paths) > _MAX_REPOSITORY_DONOR_SCAN:
            resolution.error = (f"{len(paths)} repository MDBs match; more than {_MAX_REPOSITORY_DONOR_SCAN}, "
                                "so no consensus donor is derived. Select a template in Open Repository.")
            return False

        voters: list[tuple[Path, dict[str, list[dict[str, Any]]]]] = []
        for candidate in paths:
            tables, problem = self._donor_tables(candidate, allow_read=scan)
            if tables is None and problem is None:
                resolution.pending = True
                continue
            if tables is None:
                resolution.log.append(f"{candidate}: {problem}")
                continue
            if sum(1 for m in tables.get("mf", [])
                   if _norm(m.get("reg_ManufacturerCode")) == _norm(manufacturer_code)) != 1:
                resolution.log.append(f"{candidate}: skipped, manufacturer {manufacturer_code!r} not exactly once.")
                continue
            voters.append((candidate, tables))
        if resolution.pending:
            return False

        eligible_votes: list[dict[str, Any]] = []
        for candidate, tables in voters:
            eligible, problems, _ = _donor_packages(tables, manufacturer_code)
            if not eligible:
                resolution.dissenting.append(f"{candidate}: {'; '.join(problems[:2]) or 'no complete package'}")
                continue
            vote = dict(eligible[0])
            vote["path"] = str(candidate)
            vote["fp"] = _donor_fingerprint(vote)
            eligible_votes.append(vote)
        total = len(voters)
        resolution.total = total
        groups: dict[tuple, list[dict[str, Any]]] = {}
        for vote in eligible_votes:
            groups.setdefault(tuple(sorted(vote["fp"].items(), key=lambda kv: repr(kv[0]))), []).append(vote)
        best = max(groups.values(), key=len, default=[])
        if not best or len(best) * 2 <= total:
            summary = "; ".join(
                f"{len(g)} MDB(s) [{', '.join(Path(v['path']).parent.name for v in g[:3])}"
                f"{'…' if len(g) > 3 else ''}]" for g in sorted(groups.values(), key=len, reverse=True))
            resolution.error = (
                f"No strict majority among {total} repository MDB(s) of this manufacturer: "
                f"{len(eligible_votes)} usable in {len(groups)} differing group(s) ({summary or 'none'}); "
                f"{len(resolution.dissenting)} rejected. Select a template in Open Repository.")
            return False

        modal = {}
        for section, name in _REPRESENTATIVE_FIELDS:
            counts = Counter(repr(v[section].get(name)) for v in best)
            modal[(section, name)] = max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]

        def distance(vote):
            return sum(repr(vote[sec].get(nm)) != modal[(sec, nm)] for sec, nm in _REPRESENTATIVE_FIELDS)

        representative = min(best, key=lambda v: (distance(v), _norm_path(v["path"])))
        best_fp = best[0]["fp"]
        for vote in eligible_votes:
            if vote in best:
                continue
            differing = sorted({f"{k[0]}.{k[1]}" for k in set(best_fp) | set(vote["fp"])
                                if best_fp.get(k) != vote["fp"].get(k)})
            resolution.dissenting.append(f"{vote['path']}: differs in {', '.join(differing)}")
        resolution.agreeing = [v["path"] for v in best]
        resolution.path = representative["path"]
        resolution.package_id = representative["package"].get("com_PackageID")
        resolution.source = "repository consensus"
        return True

    def _donor_evidence(self) -> list[str]:
        """Evidence lines for the donor actually used (empty when the plan uses another source)."""
        resolution = getattr(self, "donor_resolution", None)
        if resolution is None or not resolution.path or not self.template_path:
            return []
        if _norm_path(resolution.path) != _norm_path(self.template_path):
            return []
        return resolution.evidence()

    def required_default_items(self, snapshot, repository_info: dict | None = None,
                               target_mdb_path: str | Path | None = None) -> list[dict[str, str]]:
        """Return field-level mandatory Product export values, sources and validation."""
        identity = ProductIdentity.from_snapshot(snapshot)
        repo = repository_info or {}
        # Same inputs as the export coordinator: a selected workspace MDB (not a template) is the target.
        selected_target = str(repo.get("ocd_path") or "") if not repo.get("is_template") else ""
        template_path = self.default_template(
            snapshot, repo, exclude=selected_target or target_mdb_path, scan=False)
        manufacturer_path = getattr(self, "manufacturer_template_path", None)

        def read(path):
            if not path or not Path(path).is_file():
                return {}
            try:
                # Same five tables the donor discovery reads: served from the file-identity cache.
                tables, _problem = self._donor_tables(path)
                return tables or {}
            except MDBProviderUnavailableError:
                raise
            except Exception:
                return {}

        target_tables = read(str(target_mdb_path or ""))
        target_read = bool(target_tables)
        template_tables = read(str(template_path or ""))
        template_read = bool(template_tables)
        effective_manufacturer_code = identity.manufacturer_code
        bound_package = next((
            row for row in target_tables.get("pkg", [])
            if _norm(row.get("reg_ProgramCode")) == _norm(identity.program_code)
        ), None)
        if bound_package is not None:
            bound_group = next((
                row for row in target_tables.get("grp", [])
                if row.get("com_ComGroupID") == bound_package.get("com_ComGroupID")
            ), None)
            bound_mf_id = bound_package.get("com_ManufacturerID")
            if bound_mf_id is None and bound_group is not None:
                bound_mf_id = bound_group.get("com_ManufacturerID")
            bound_mf = next((
                row for row in target_tables.get("mf", [])
                if row.get("com_ManufacturerID") == bound_mf_id
            ), None)
            if bound_mf and bound_mf.get("reg_ManufacturerCode"):
                effective_manufacturer_code = str(bound_mf["reg_ManufacturerCode"])
        active_tables = target_tables if target_read else template_tables
        active_path = str(target_mdb_path or template_path or "")
        active_source = "Current target MDB" if target_read else (
            "Selected/category template" if template_read else "Source not configured"
        )

        def matching_mf(tables):
            return [row for row in tables.get("mf", [])
                    if _norm(row.get("reg_ManufacturerCode")) == _norm(effective_manufacturer_code)]

        manufacturer_rows = matching_mf(target_tables)
        manufacturer_source = str(target_mdb_path or "")
        manufacturer_checked = target_read
        if not manufacturer_rows:
            fallback = read(str(manufacturer_path or ""))
            fallback_rows = matching_mf(fallback)
            if fallback_rows:
                manufacturer_rows = fallback_rows
                manufacturer_source = str(manufacturer_path)
                manufacturer_checked = True
            else:
                template_matches = matching_mf(template_tables)
                if template_matches:
                    manufacturer_rows = template_matches
                    manufacturer_source = str(template_path or "")
                    manufacturer_checked = template_read
                elif not manufacturer_checked:
                    manufacturer_source = str(manufacturer_path or template_path or "")

        # Prefer a donor package for this manufacturer. If the current target has none,
        # use the selected/category template rather than reporting a false missing state.
        def donor_for(tables):
            mf_ids = {row.get("com_ManufacturerID") for row in matching_mf(tables)}
            group_ids = {row.get("com_ComGroupID") for row in tables.get("grp", [])
                         if row.get("com_ManufacturerID") in mf_ids}
            packages = sorted(
                (row for row in tables.get("pkg", [])
                 if row.get("com_ComGroupID") in group_ids),
                key=lambda row: row.get("com_PackageID") or 0,
            )
            program_matches = [row for row in tables.get("pkg", [])
                               if _norm(row.get("reg_ProgramCode")) == _norm(identity.program_code)]
            if program_matches:
                packages = program_matches
            if not packages:
                packages = sorted(tables.get("pkg", []),
                                  key=lambda row: row.get("com_PackageID") or 0)
            return packages[0] if packages else None

        resolution = getattr(self, "donor_resolution", None)

        def template_donor():
            # The donor the planner will copy: the exact package the shared resolution validated.
            if not template_tables:
                return None
            eligible, _ = _eligible_donors(template_tables, effective_manufacturer_code)
            wanted_id = getattr(self, "donor_package_id", None)
            for candidate in eligible:
                if wanted_id is not None and candidate["package"].get("com_PackageID") == wanted_id:
                    return candidate["package"]
            return eligible[0]["package"] if eligible else None

        donor = donor_for(target_tables) if target_read else None
        donor_tables = target_tables if donor is not None else template_tables
        donor_path = str(target_mdb_path) if donor is not None else str(template_path or "")
        donor_source = "Current target MDB" if donor is not None else (
            (f"{resolution.source}: {template_path}" if resolution is not None and resolution.source
             else "Selected/category template") if template_read else "Package donor not configured"
        )
        if donor is None:
            donor = template_donor()
            if donor is None and resolution is not None:
                if resolution.pending:
                    donor_source = "Repository donors are compared when the export starts"
                elif resolution.error:
                    donor_source = resolution.error
            elif donor is not None and resolution is not None and resolution.agreeing:
                donor_source += f" · consensus {len(resolution.agreeing)}/{resolution.total} MDBs"
        missing_state = None if resolution is not None and resolution.pending else False
        region = None
        ofml_rows = []
        if donor is not None:
            region = next((row for row in donor_tables.get("region", [])
                           if row.get("com_DistributionRegionID") == donor.get("com_DistributionRegionID")), None)
            ofml_rows = [row for row in donor_tables.get("ofml", [])
                         if row.get("com_PackageID") == donor.get("com_PackageID")]

        def fmt(value):
            if value is None or value == "":
                return "—"
            if hasattr(value, "strftime"):
                return value.strftime("%Y-%m-%d")
            return str(value)

        def item(name, value, source, valid):
            status = "Available" if valid is True else "Missing" if valid is False else "Not checked"
            return {"name": name, "value": fmt(value), "status": status,
                    "source": source or "Source not configured"}

        manufacturer = manufacturer_rows[0] if len(manufacturer_rows) == 1 else None
        active_manufacturers = matching_mf(active_tables)
        active_mf_id = active_manufacturers[0].get("com_ManufacturerID") if len(active_manufacturers) == 1 else None
        active_groups = [row for row in active_tables.get("grp", [])
                         if row.get("com_ManufacturerID") == active_mf_id
                         and _norm(row.get("com_ComGroupCode")) == _norm(identity.comgroup_code)]
        active_packages = [row for row in active_tables.get("pkg", [])
                           if _norm(row.get("reg_ProgramCode")) == _norm(identity.program_code)]
        active_group_id = active_groups[0].get("com_ComGroupID") if len(active_groups) == 1 else None
        active_package_id = active_packages[0].get("com_PackageID") if len(active_packages) == 1 else None
        active_region_id = (
            active_packages[0].get("com_DistributionRegionID") if len(active_packages) == 1
            else donor.get("com_DistributionRegionID") if donor is not None and donor_tables is target_tables
            else None
        )
        ofml_ids = [row.get("com_OfmlTypeID") for row in ofml_rows if row.get("com_OfmlTypeID") is not None]
        id_values = (
            f"Manufacturer {fmt(active_mf_id) if active_mf_id is not None else 'App MAX+1 on export'} · "
            f"ComGroup {fmt(active_group_id) if active_group_id is not None else 'Generated on export'} · "
            f"Package {fmt(active_package_id) if active_package_id is not None else 'Generated on export'} · "
            f"Region {fmt(active_region_id) if active_region_id is not None else 'Resolved or app MAX+1'} · "
            f"OFML {', '.join(map(str, ofml_ids)) if ofml_ids else 'App MAX+1 / donor copy'}"
        )
        manufacturer_fields = (
            manufacturer.get("reg_ManufacturerCode"),
            manufacturer.get("reg_SalesManufacturerCode"),
            manufacturer.get("reg_ManufacturerLabel"),
        ) if manufacturer else ()
        manufacturer_ok = bool(manufacturer and all(str(v or "").strip() for v in manufacturer_fields))
        # The code/label are already shown in Product Identity; this row only
        # reports whether a usable master record exists in the MDB sources.
        manufacturer_value = "Record found" if manufacturer else "No matching record"
        region_fields = (
            region.get("reg_DistributionRegionCode"),
            region.get("reg_DistributionRegionLabel"),
            region.get("com_TextCat1"),
            region.get("com_TextUseCat2"),
            region.get("sys_ISOLanguageCode"),
            region.get("com_ManufacturerID"),
        ) if region else (None,) * 6
        region_ok = bool(region and all(v is not None and str(v).strip() != "" for v in region_fields))
        region_value = (
            f"{fmt(region.get('reg_DistributionRegionCode'))} · "
            f"{fmt(region.get('reg_DistributionRegionLabel'))} · "
            f"TextCat1={fmt(region.get('com_TextCat1'))} · "
            f"TextUseCat2={fmt(region.get('com_TextUseCat2'))} · "
            f"ISO={fmt(region.get('sys_ISOLanguageCode'))}"
        ) if region else "—"
        package_fields = (
            donor.get("com_DistributionRegionID"), donor.get("com_ComGroupID"),
            donor.get("reg_ProgramCode"), donor.get("reg_ProgramLabel"),
            donor.get("com_DataValidFrom"), donor.get("com_DataValidTo"),
            donor.get("com_RelLanguageCode"), donor.get("com_ExportOAMVersion"),
            donor.get("com_ExportOCDVersion"), donor.get("com_ExportProgInfo"),
            donor.get("com_ExportEpdfProductdb"), donor.get("com_PlaceHolderOn"),
            donor.get("com_NeedsAddPrices"), donor.get("com_NeedSumOrder"),
            donor.get("com_ArtSpecMode"),
        ) if donor else (None,) * 15
        package_ok = bool(donor and all(v is not None and str(v).strip() != "" for v in package_fields))
        package_value = (
            f"Valid {fmt(donor.get('com_DataValidFrom'))} → {fmt(donor.get('com_DataValidTo'))}; "
            f"Language {fmt(donor.get('com_RelLanguageCode'))}; "
            f"OAM {fmt(donor.get('com_ExportOAMVersion'))}; "
            f"OCD {fmt(donor.get('com_ExportOCDVersion'))}; "
            f"Flags PInfo/Epdf/AddPrices/SumOrder/ArtSpec "
            f"{fmt(donor.get('com_ExportProgInfo'))}/{fmt(donor.get('com_ExportEpdfProductdb'))}/"
            f"{fmt(donor.get('com_NeedsAddPrices'))}/{fmt(donor.get('com_NeedSumOrder'))}/"
            f"{fmt(donor.get('com_ArtSpecMode'))}"
        ) if donor else "—"
        ofml_rows_sorted = sorted(
            ofml_rows, key=lambda row: str(row.get("com_OfmlTypeLabel") or "").casefold())
        ofml_labels = [str(row.get("com_OfmlTypeLabel") or "").strip()
                       for row in ofml_rows_sorted if row.get("com_OfmlTypeLabel")]
        ofml_value = "; ".join(
            f"{row.get('com_OfmlTypeLabel')}: {row.get('com_OfmlTypeMF')}/"
            f"{row.get('com_OfmlTypePK')} · {row.get('com_OfmlTypeName')}"
            for row in ofml_rows_sorted if row.get("com_OfmlTypeLabel")
        ) or "—"
        ofml_ok = bool(ofml_rows) and all(
            all(str(row.get(field) or "").strip() for field in
                ("com_OfmlTypeLabel", "com_OfmlTypeMF", "com_OfmlTypePK", "com_OfmlTypeName"))
            for row in ofml_rows
        )
        return [
            item("Manufacturer master record", manufacturer_value,
                 manufacturer_source or active_source,
                 manufacturer_ok if manufacturer_checked else None),
            item("Package donor", "Package found" if donor else None,
                 donor_source, True if donor else (missing_state if target_read or template_read else None)),
            item("Distribution Region", region_value, donor_source,
                 region_ok if donor is not None else (missing_state if target_read or template_read else None)),
            item("Language, validity and package defaults", package_value, donor_source,
                 package_ok if donor is not None else (missing_state if target_read or template_read else None)),
            item("OFML Types", ofml_value, donor_source,
                 ofml_ok if donor is not None else (missing_state if target_read or template_read else None)),
            item("Database IDs", id_values, active_source,
                 True if active_mf_id is not None and active_group_id is not None
                 and active_package_id is not None else None),
        ]

    def _resolve_manufacturer_template(self, manufacturer_code: str, exclude: str | None = None) -> str | None:
        """Find a trusted MDB carrying the exact manufacturer master row."""
        aliases = {
            "hmx": {"hmx", "herman miller", "hermanmiller", "hm"},
            "kno": {"kno", "knoll"},
        }
        wanted = aliases.get(manufacturer_code.strip().casefold(), {manufacturer_code.strip().casefold()})
        roots = getattr(self.context.config, "template_browser_roots", {}) or {}
        matches: list[str] = []
        for label, root_text in roots.items():
            label_key = str(label).strip().casefold()
            if label_key not in wanted and not any(name in label_key for name in wanted):
                continue
            root = Path(root_text)
            if not root.is_dir():
                continue
            candidates = sorted(root.glob("*/pcr_data_com_ocd.mdb"))
            direct = root / "pcr_data_com_ocd.mdb"
            if direct.is_file():
                candidates.append(direct)
            for candidate in candidates:
                if exclude and str(candidate).casefold() == str(exclude).casefold():
                    continue
                try:
                    tables, _problem = self._donor_tables(candidate)
                    if tables is not None:
                        rows = tables.get("mf", [])
                    elif self._cache_only:
                        continue  # not cached: already recorded, the result will be discarded
                    else:
                        # The full donor read failed (e.g. an unrelated table is absent): the
                        # manufacturer master row may still be readable on its own.
                        rows = self.context.mdb_service.read_table(
                            candidate, f"SELECT reg_ManufacturerCode FROM [{T_MF}]")
                except MDBProviderUnavailableError:
                    raise
                except Exception:
                    continue
                if any(_norm(row.get("reg_ManufacturerCode")) == _norm(manufacturer_code) for row in rows):
                    matches.append(str(candidate))
        if len(matches) == 1:
            return matches[0]
        return None

    def _note_donor_source(self, path: str | Path, problem: str | None) -> None:
        """Record one checked donor source (and why it was rejected) for precise error reporting."""
        log = getattr(self, "donor_search_log", None)
        if log is None:
            log = self.donor_search_log = []
        entry = f"{path}: {'usable package donor' if problem is None else problem}"
        if entry not in log:
            log.append(entry)

    def _donor_tables(self, path: str | Path, allow_read: bool = True
                      ) -> tuple[dict[str, list[dict[str, Any]]] | None, str | None]:
        """Donor tables via the file-signature cache: ``(tables, None)``, ``(None, reason)`` when
        unreadable, or ``(None, None)`` when uncached and ``allow_read`` is False. Read-only."""
        signature = mdb_read_cache.file_signature(path)
        hit = mdb_read_cache.get(path, _DONOR_CACHE_KEY)
        if hit is not mdb_read_cache.MISS:
            return hit, None
        if self._cache_only:
            self._cache_missed = True
            return None, None
        if not allow_read:
            return None, None
        def read_and_cache():
            # Re-check inside the flight: a flight that just finished may have filled the cache.
            cached = mdb_read_cache.get(path, _DONOR_CACHE_KEY)
            if cached is not mdb_read_cache.MISS:
                return cached
            result = self.context.mdb_service.read_tables(path, _donor_queries())
            if signature is not None:
                mdb_read_cache.put(path, _DONOR_CACHE_KEY, result, signature)
            return result

        try:
            # Overlapping refreshes for the same file share one read instead of each spawning the bridge.
            tables = mdb_read_cache.single_flight(path, _DONOR_CACHE_KEY, signature, read_and_cache)
        except MDBProviderUnavailableError:
            raise  # a missing provider is an environment problem, not a rejected candidate
        except Exception as exc:
            return None, f"unreadable ({exc})"
        return tables, None

    def _template_has_package_defaults(self, path: str | Path, manufacturer_code: str | None = None) -> bool:
        """Validate a package donor independently of its manufacturer master row."""
        problem = self._package_defaults_problem(path, manufacturer_code)
        self._note_donor_source(path, problem)
        return problem is None

    def _package_defaults_problem(self, path: str | Path, manufacturer_code: str | None = None) -> str | None:
        """``None`` when ``path`` holds a complete package donor, else the reason it cannot be one."""
        tables, problem = self._donor_tables(path)
        if tables is None:
            return problem or "not read"
        eligible, problems, _ = _donor_packages(tables, manufacturer_code)
        if eligible:
            return None
        return "; ".join(problems[:3]) or "no complete package"

    def _defaults(self, plan: ProductPlan) -> dict[str, list[dict[str, Any]]] | None:
        """Combine manufacturer master data and package defaults from trusted read-only MDBs."""
        package_path = self.template_path
        manufacturer_path = getattr(self, "manufacturer_template_path", None)
        if not package_path or not Path(package_path).is_file():
            return None
        try:
            package_tables = self.context.mdb_service.read_tables(package_path, {
                "mf": f"SELECT * FROM [{T_MF}]", "grp": f"SELECT * FROM [{T_GRP}]",
                "pkg": f"SELECT * FROM [{T_PKG}]", "ofml": f"SELECT * FROM [{T_OFML}]",
                "region": f"SELECT * FROM [{T_REGION}]"})
            if manufacturer_path and Path(manufacturer_path).is_file():
                manufacturer_rows = self.context.mdb_service.read_table(
                    manufacturer_path, f"SELECT * FROM [{T_MF}]")
                package_tables["manufacturer"] = manufacturer_rows
            return package_tables
        except MDBProviderUnavailableError:
            raise
        except Exception as exc:
            plan.warnings.append(f"Template defaults could not be read: {exc}")
            return None

    # -- planning (read only) ---------------------------------------------

    def preview(self, mdb_path: str | Path, identity: ProductIdentity,
                bound: tuple[Any, Any] | None = None) -> ProductPlan:
        """Compare ``identity`` with the MDB (read only).

        ``bound=(package_id, comgroup_id)`` is the coordinator mode: the export session already
        owns a Package / ComGroup, so those rows are matched by their IDs (retained, never changed)
        and only their Product-owned fields are compared. Without it, rows are found by identity
        (manufacturer / product line / program code) and created when absent.
        """
        plan = ProductPlan(identity=identity, mdb_path=str(mdb_path))
        plan.errors.extend(identity.problems())
        if plan.errors:
            return plan
        if not Path(mdb_path).is_file():
            plan.errors.append(f"The MDB does not exist: {mdb_path}")
            return plan
        try:
            data = self.context.mdb_service.read_tables(mdb_path, {
                "mf": f"SELECT * FROM [{T_MF}]", "grp": f"SELECT * FROM [{T_GRP}]",
                "pkg": f"SELECT * FROM [{T_PKG}]", "ofml": f"SELECT * FROM [{T_OFML}]",
                "region": f"SELECT * FROM [{T_REGION}]",
            })
        except Exception as exc:  # provider or schema problem: never read as "empty"
            plan.errors.append(f"Could not read the MDB: {exc}")
            return plan
        if bound is not None:
            self._plan_bound(plan, data, *bound)
        else:
            self._plan(plan, data)
        return plan

    def _plan_bound(self, plan: ProductPlan, data, package_id, comgroup_id) -> None:
        """Session-bound comparison: Product-owned fields of the session's own Package / ComGroup."""
        from services.mdb_manufacturer import ManufacturerLookupError, resolve_package_manufacturer
        ident = plan.identity
        pkgs = [p for p in data["pkg"] if str(p.get("com_PackageID")) == str(package_id)]
        if len(pkgs) != 1:
            plan.errors.append(f"Expected one Package row for ID {package_id}; found {len(pkgs)}.")
            return
        pkg = pkgs[0]
        group_id = comgroup_id if comgroup_id is not None else pkg.get("com_ComGroupID")
        groups = [g for g in data["grp"] if str(g.get("com_ComGroupID")) == str(group_id)]
        if comgroup_id is not None and len(groups) != 1:
            plan.errors.append(f"Expected one ComGroup row for ID {comgroup_id}; found {len(groups)}.")
            return
        plan.package_id, plan.comgroup_id = pkg["com_PackageID"], group_id
        plan.status[T_PKG] = "unchanged"
        wanted_pkg = {
            "reg_ProgramCode": ident.program_code, "reg_ProgramLabel": ident.program_label,
        }
        if ident.material_explicit:
            wanted_pkg.update({
                "com_MaterialMF": ident.material_mf,
                "com_MaterialPK": ident.material_pk,
            })
        wanted_grp = {"com_ComGroupCode": ident.comgroup_code, "com_ComGroupLabel": ident.comgroup_label}
        try:
            found = resolve_package_manufacturer(
                self.context.mdb_service, plan.mdb_path, [pkg], data["grp"])
        except ManufacturerLookupError as exc:
            plan.errors.append(str(exc))
            return
        resolved_code = ident.manufacturer_code if ident.manufacturer_explicit else found.manufacturer_code
        mf_rows = [m for m in data["mf"]
                   if _norm(m.get("reg_ManufacturerCode")) == _norm(resolved_code)]
        if len(mf_rows) != 1:
            plan.errors.append(
                f"Bound Product package resolves to manufacturer {resolved_code!r}, "
                f"but tCOMd_Manufacturer contains {len(mf_rows)} matching rows.")
            return
        plan.manufacturer = dict(mf_rows[0])
        plan.status[T_MF] = "unchanged"
        required_mf_fields = ("reg_ManufacturerCode", "reg_SalesManufacturerCode", "reg_ManufacturerLabel")
        missing_mf_fields = [field for field in required_mf_fields
                             if not str(plan.manufacturer.get(field) or "").strip()]
        if missing_mf_fields:
            plan.errors.append(
                "Bound Product manufacturer master record is missing mandatory fields: "
                + ", ".join(missing_mf_fields))
            return
        if ident.manufacturer_explicit:
            mf_id = mf_rows[0]["com_ManufacturerID"]
            if found.layout == "A":
                wanted_pkg["com_ManufacturerID"] = mf_id
            elif found.layout == "B" and groups:
                wanted_grp["com_ManufacturerID"] = mf_id
        self._diff(plan, T_PKG, ident.program_code, pkg, wanted_pkg, where={"com_PackageID": plan.package_id})
        if groups:
            plan.status[T_GRP] = "unchanged"
            self._diff(plan, T_GRP, ident.comgroup_code, groups[0], wanted_grp,
                       where={"com_ComGroupID": group_id})
        plan.mdb_only[T_GRP] = sum(1 for g in data["grp"] if str(g.get("com_ComGroupID")) != str(group_id))
        plan.mdb_only[T_PKG] = sum(1 for p in data["pkg"] if str(p.get("com_PackageID")) != str(package_id))

    def _plan(self, plan: ProductPlan, data: dict[str, list[dict[str, Any]]]) -> None:
        ident = plan.identity
        # 1. Manufacturer: verify only.
        mfs = [m for m in data["mf"] if _norm(m.get("reg_ManufacturerCode")) == _norm(ident.manufacturer_code)]
        if len(mfs) > 1:
            plan.errors.append(f"Manufacturer {ident.manufacturer_code!r} is ambiguous in tCOMd_Manufacturer.")
            return
        if mfs:
            plan.manufacturer = dict(mfs[0])
            mf_id = mfs[0]["com_ManufacturerID"]
            plan.status[T_MF] = "unchanged"
            missing = [field for field in (
                "reg_ManufacturerCode", "reg_SalesManufacturerCode", "reg_ManufacturerLabel"
            ) if not str(mfs[0].get(field) or "").strip()]
            if missing:
                plan.errors.append(
                    "Existing tCOMd_Manufacturer row is missing mandatory fields: "
                    + ", ".join(missing))
                return
        else:
            # Empty target: the manufacturer row is taken from the template, never invented.
            tpl = self._defaults(plan)
            manufacturer_rows = (tpl or {}).get("manufacturer", (tpl or {}).get("mf", []))
            tmf = [m for m in manufacturer_rows
                   if _norm(m.get("reg_ManufacturerCode")) == _norm(ident.manufacturer_code)]
            if len(tmf) != 1:
                plan.errors.append(
                    f"Manufacturer {ident.manufacturer_code!r} is not present in tCOMd_Manufacturer and "
                    "no template supplies it. Missing: the manufacturer row (select a manufacturer "
                    "template in Open Repository).")
                return
            missing_mf = [field for field in (
                "reg_ManufacturerCode", "reg_SalesManufacturerCode", "reg_ManufacturerLabel"
            ) if not str(tmf[0].get(field) or "").strip()]
            if missing_mf:
                plan.errors.append(
                    "Manufacturer template row is missing mandatory fields: " + ", ".join(missing_mf))
                return
            mf_id = max((m.get("com_ManufacturerID") or 0 for m in data["mf"]), default=0) + 1
            row = {k: v for k, v in tmf[0].items() if not str(k).startswith("sys_tmp")}
            row["com_ManufacturerID"] = mf_id
            plan.manufacturer = dict(row)
            plan.status[T_MF] = "new"
            plan.inserts.append((T_MF, [row]))
            plan.defaults_from = str(self.template_path)
            plan.donor_evidence = self._donor_evidence()

        # 2. ComGroup by (manufacturer, code).
        groups = [g for g in data["grp"] if g.get("com_ManufacturerID") == mf_id]
        hit = [g for g in groups if _norm(g.get("com_ComGroupCode")) == _norm(ident.comgroup_code)]
        if len(hit) > 1:
            plan.errors.append(f"tCOMd_ComGroup has {len(hit)} rows for {ident.comgroup_code!r}; ambiguous.")
            return
        new_group_id = None
        if hit:
            plan.comgroup_id = hit[0]["com_ComGroupID"]
            plan.status[T_GRP] = "unchanged"
            self._diff(plan, T_GRP, ident.comgroup_code, hit[0], {"com_ComGroupLabel": ident.comgroup_label},
                       where={"com_ComGroupID": plan.comgroup_id})
        else:
            new_group_id = max((g.get("com_ComGroupID") or 0 for g in data["grp"]), default=0) + 1
            plan.comgroup_id = new_group_id
            plan.status[T_GRP] = "new"
            plan.inserts.append((T_GRP, [{
                "com_ComGroupID": new_group_id, "com_ManufacturerID": mf_id,
                "com_ComGroupCode": ident.comgroup_code, "com_ComGroupLabel": ident.comgroup_label,
            }]))

        # 3. Package by program code.
        hits = [p for p in data["pkg"] if _norm(p.get("reg_ProgramCode")) == _norm(ident.program_code)]
        if len(hits) > 1:
            plan.errors.append(f"tCOMd_Package has {len(hits)} rows for {ident.program_code!r}; ambiguous.")
            return
        wanted = {
            "reg_ProgramLabel": ident.program_label, "com_ComGroupID": plan.comgroup_id,
            "com_MaterialMF": ident.material_mf, "com_MaterialPK": ident.material_pk,
        }
        if hits:
            plan.package_id = hits[0]["com_PackageID"]
            plan.status[T_PKG] = "unchanged"
            required_package_fields = (
                "com_DistributionRegionID", "reg_ProgramCode", "reg_ProgramLabel",
                "com_ComGroupID", "com_DataValidFrom", "com_DataValidTo",
                "com_RelLanguageCode", "com_ExportOAMVersion", "com_ExportOCDVersion",
                "com_ExportProgInfo", "com_ExportEpdfProductdb", "com_PlaceHolderOn",
                "com_NeedsAddPrices", "com_NeedSumOrder", "com_ArtSpecMode",
                "com_MaterialMF", "com_MaterialPK",
            )
            missing = [field for field in required_package_fields
                       if hits[0].get(field) is None or str(hits[0].get(field)).strip() == ""]
            if missing:
                plan.errors.append(
                    "Existing tCOMd_Package row is missing mandatory fields: "
                    + ", ".join(missing))
                return
            region_rows = [row for row in data["region"]
                           if row.get("com_DistributionRegionID") == hits[0].get("com_DistributionRegionID")]
            if len(region_rows) != 1:
                plan.errors.append(
                    f"Package {plan.package_id} references DistributionRegion "
                    f"{hits[0].get('com_DistributionRegionID')!r}, found {len(region_rows)} rows.")
                return
            missing_region = [field for field in (
                "com_ManufacturerID", "reg_DistributionRegionCode", "reg_DistributionRegionLabel",
                "com_TextCat1", "com_TextUseCat2", "sys_ISOLanguageCode",
            ) if region_rows[0].get(field) is None or str(region_rows[0].get(field)).strip() == ""]
            if missing_region:
                plan.errors.append(
                    "Existing tCOMd_DistributionRegion row is missing mandatory fields: "
                    + ", ".join(missing_region))
                return
            # A link to another product line shows up as a com_ComGroupID difference.
            self._diff(plan, T_PKG, ident.program_code, hits[0], wanted,
                       where={"com_PackageID": plan.package_id})
            self._plan_supporting(plan, data, mf_id)
        else:
            self._plan_new_package(plan, data, mf_id, wanted)

        # 4. Everything else in the MDB is out of scope and left untouched.
        plan.mdb_only[T_GRP] = sum(1 for g in data["grp"] if g.get("com_ComGroupID") != plan.comgroup_id)
        plan.mdb_only[T_PKG] = sum(1 for p in data["pkg"] if p.get("com_PackageID") != plan.package_id)
        plan.mdb_only[T_MF] = sum(1 for m in data["mf"] if m.get("com_ManufacturerID") != mf_id)

    def _diff(self, plan: ProductPlan, table: str, key: str, existing: dict[str, Any],
              wanted: dict[str, Any], where: dict[str, Any]) -> None:
        changed = {}
        for name, incoming in wanted.items():
            current = existing.get(name)
            same = (current == incoming) if name == "com_ComGroupID" else (str(current if current is not None else "") == str(incoming))
            if not same:
                changed[name] = incoming
                plan.differences.append({"table": table, "key": key, "field": name,
                                         "existing": current, "incoming": incoming, "where": dict(where)})
        if changed:
            plan.status[table] = "different"

    def _plan_new_package(self, plan: ProductPlan, data, mf_id, wanted) -> None:
        group_mf = {g.get("com_ComGroupID"): g.get("com_ManufacturerID") for g in data["grp"]}
        donors = sorted((p for p in data["pkg"] if group_mf.get(p.get("com_ComGroupID")) == mf_id),
                        key=lambda p: p.get("com_PackageID") or 0)
        src, src_mf, src_package_id, region_rows = None, None, None, []
        if not donors:
            # Package defaults may come from a generic category template; manufacturer
            # master data is resolved independently in _defaults().
            tpl = self._defaults(plan)
            problems: list[str] = []
            if tpl is not None:
                # The same validation the resolver used: only a COMPLETE package (with its own region
                # and OfmlType rows) is copyable, and exactly that package is copied below.
                eligible, problems = _eligible_donors(tpl, plan.identity.manufacturer_code)
                wanted_id = getattr(self, "donor_package_id", None)
                chosen = next((c for c in eligible
                               if wanted_id is not None and c["package"].get("com_PackageID") == wanted_id), None)
                chosen = chosen or (eligible[0] if eligible else None)
                if chosen is not None:
                    donors = [chosen["package"]]
                    tgroup_mf = {g.get("com_ComGroupID"): g.get("com_ManufacturerID") for g in tpl["grp"]}
                    src, src_package_id, region_rows = tpl, donors[0].get("com_PackageID"), tpl["region"]
                    src_mf = tgroup_mf.get(donors[0].get("com_ComGroupID"))
                    plan.defaults_from = str(self.template_path)
                    plan.donor_evidence = self._donor_evidence()
            if not donors:
                resolution = getattr(self, "donor_resolution", None)
                detail = list(problems)
                if resolution is not None:
                    if resolution.error:
                        detail.append(resolution.error)
                    detail.extend(resolution.log)
                    detail.extend(f"dissenting: {d}" for d in resolution.dissenting)
                plan.errors.append(
                    "No existing package of this manufacturer to copy defaults from, and no usable "
                    f"donor was found ({self.template_path or 'no donor resolved'}). Missing: package "
                    "defaults (region, language, validity, flags) and the OfmlType rows. Sources checked: "
                    + ("; ".join(detail)
                       or "the target MDB (no package of this manufacturer) and the configured template "
                          "and repository roots (no candidate MDB found)")
                    + ". You may also select a template or repository MDB in Open Repository.")
                return
        donor = donors[0]
        required_donor_fields = (
            "com_DistributionRegionID", "reg_ProgramCode", "reg_ProgramLabel",
            "com_ComGroupID", "com_DataValidFrom", "com_DataValidTo",
            "com_RelLanguageCode", "com_ExportOAMVersion", "com_ExportOCDVersion",
            "com_ExportProgInfo", "com_ExportEpdfProductdb", "com_PlaceHolderOn",
            "com_NeedsAddPrices", "com_NeedSumOrder", "com_ArtSpecMode",
        )
        missing_donor = [field for field in required_donor_fields
                         if donor.get(field) is None or str(donor.get(field)).strip() == ""]
        if missing_donor:
            plan.errors.append(
                "Package donor is missing mandatory fields: " + ", ".join(missing_donor))
            return
        donor_region_id = donor.get("com_DistributionRegionID")
        source_regions = region_rows if src is not None else data["region"]
        donor_regions = [r for r in source_regions
                         if r.get("com_DistributionRegionID") == donor_region_id]
        if donor_region_id is None or len(donor_regions) != 1:
            plan.errors.append(
                f"The donor package's distribution region {donor_region_id!r} "
                "does not resolve to exactly one region record.")
            return
        donor_region = donor_regions[0]
        region_code = _norm(donor_region.get("reg_DistributionRegionCode"))
        target_regions = data["region"]
        matching_regions = [
            r for r in target_regions
            if r.get("com_ManufacturerID") == mf_id
            and _norm(r.get("reg_DistributionRegionCode")) == region_code
        ]
        if len(matching_regions) > 1:
            plan.errors.append(
                f"Target MDB has multiple distribution regions for manufacturer "
                f"{plan.identity.manufacturer_code!r} and code "
                f"{donor_region.get('reg_DistributionRegionCode')!r}.")
            return
        region_insert = None
        if matching_regions:
            target_region_id = matching_regions[0].get("com_DistributionRegionID")
        else:
            target_region_id = max(
                (r.get("com_DistributionRegionID") or 0 for r in target_regions), default=0
            ) + 1
            region_row = {
                k: v for k, v in donor_region.items()
                if not str(k).startswith("sys_tmp")
            }
            region_row.update({
                "com_DistributionRegionID": target_region_id,
                "com_ManufacturerID": mf_id,
            })
            region_insert = [region_row]
        new_id = max((p.get("com_PackageID") or 0 for p in data["pkg"]), default=0) + 1
        row = {k: v for k, v in donor.items() if k not in _PKG_NOT_COPIED and not str(k).startswith("sys_tmp")}
        for k in ("com_DataValidFrom", "com_DataValidTo"):
            row[k] = _date_literal(row.get(k))
        material_mf = plan.identity.material_mf
        material_pk = plan.identity.material_pk
        if not plan.identity.material_explicit:
            material_mf = str(donor.get("com_MaterialMF") or material_mf)
            material_pk = str(donor.get("com_MaterialPK") or material_pk)
        row.update({
            "com_PackageID": new_id, "reg_ProgramCode": plan.identity.program_code,
            "reg_ProgramLabel": plan.identity.program_label, "com_ComGroupID": plan.comgroup_id,
            "com_DistributionRegionID": target_region_id,
            "com_MaterialMF": material_mf, "com_MaterialPK": material_pk,
            "reg_VersionMajor": 1, "reg_VersionMinor": 0, "reg_VersionBuild": 0,
            "reg_ReleaseDate": f"#{datetime.now():%Y-%m-%d} 00:00:00#",
        })
        plan.package_id = new_id
        plan.status[T_PKG] = "new"
        if region_insert:
            plan.inserts.append((T_REGION, region_insert))
        plan.inserts.append((T_PKG, [row]))
        try:
            rows = self._missing_types(data, mf_id, new_id, src, src_mf, src_package_id)
        except ValueError as exc:
            plan.errors.append(str(exc))
            return
        if rows:
            plan.status[T_OFML] = "new"
            plan.inserts.append((T_OFML, rows))
        else:
            plan.warnings.append("No package of this manufacturer has tCOMd_OfmlType rows to copy.")

    @staticmethod
    def _donor_types(data, mf_id, package_id) -> list[dict[str, Any]]:
        """OfmlType rows of the lowest-ID package of this manufacturer that has any (never the target)."""
        group_mf = {g.get("com_ComGroupID"): g.get("com_ManufacturerID") for g in data["grp"]}
        for pkg in sorted((p for p in data["pkg"] if group_mf.get(p.get("com_ComGroupID")) == mf_id
                           and p.get("com_PackageID") != package_id),
                          key=lambda p: p.get("com_PackageID") or 0):
            types = [o for o in data["ofml"] if o.get("com_PackageID") == pkg["com_PackageID"]]
            if types:
                return sorted(types, key=lambda o: o.get("com_OfmlTypeID") or 0)
        return []

    def _missing_types(self, data, mf_id, package_id, src=None, src_mf=None, src_package_id=None) -> list[dict[str, Any]]:
        """Donor types whose label (the per-package key) the package does not yet have; new IDs only."""
        have = {_norm(o.get("com_OfmlTypeLabel")) for o in data["ofml"] if o.get("com_PackageID") == package_id}
        next_id = max((o.get("com_OfmlTypeID") or 0 for o in data["ofml"]), default=0) + 1
        rows = []
        if src is not None and src_package_id is not None:
            donor_types = sorted((row for row in src["ofml"] if row.get("com_PackageID") == src_package_id),
                                 key=lambda row: row.get("com_OfmlTypeID") or 0)
        elif src is not None:
            donor_types = self._donor_types(src, src_mf, None)
        else:
            donor_types = self._donor_types(data, mf_id, package_id)
        for o in donor_types:
            missing_fields = [field for field in (
                "com_OfmlTypeLabel", "com_OfmlTypeMF", "com_OfmlTypePK", "com_OfmlTypeName"
            ) if not str(o.get(field) or "").strip()]
            if missing_fields:
                raise ValueError(
                    "OFML Type donor row is missing mandatory fields: " + ", ".join(missing_fields))
            if _norm(o.get("com_OfmlTypeLabel")) in have:
                continue
            r = {k: v for k, v in o.items() if not str(k).startswith("sys_tmp")}
            r.update({"com_OfmlTypeID": next_id + len(rows), "com_PackageID": package_id, "com_StatusInfoID": None})
            rows.append(r)
        return rows

    def _plan_supporting(self, plan: ProductPlan, data, mf_id) -> None:
        """Types the manufacturer's other packages all carry but this EXISTING package lacks.

        Key: (com_PackageID, com_OfmlTypeLabel). Existing rows are never compared or changed,
        so their IDs and the article references to them stay as they are.
        """
        try:
            rows = self._missing_types(data, mf_id, plan.package_id)
        except ValueError as exc:
            plan.errors.append(str(exc))
            return
        if rows:
            plan.status[T_OFML] = "missing"
            plan.supporting.append({"table": T_OFML, "package_id": plan.package_id, "rows": rows})

    # -- execution -----------------------------------------------------------

    @staticmethod
    def _dependency_ordered_inserts(inserts, foreign_keys) -> list[tuple[str, list[dict[str, Any]]]]:
        """Topologically order planned table inserts using actual MDB foreign keys.

        Only dependencies between tables in this insert plan affect ordering. Existing
        parent rows need no insert operation and therefore do not appear in this graph.
        """
        by_table = {table: rows for table, rows in inserts}
        tables = list(by_table)
        dependencies = {table: set() for table in tables}
        for relation in foreign_keys:
            child = relation.get("FK_TABLE_NAME") or relation.get("FKTABLE_NAME")
            parent = relation.get("PK_TABLE_NAME") or relation.get("PKTABLE_NAME")
            if child in dependencies and parent in dependencies and child != parent:
                dependencies[child].add(parent)

        ordered = []
        pending = set(tables)
        while pending:
            ready = [table for table in tables if table in pending and not (dependencies[table] & pending)]
            if not ready:
                cycle = ", ".join(table for table in tables if table in pending)
                raise ValueError(f"Foreign-key dependency cycle detected between: {cycle}")
            for table in ready:
                ordered.append((table, by_table[table]))
                pending.remove(table)
        return ordered

    def export(self, mdb_path: str | Path, identity: ProductIdentity,
               approve_overwrite: bool = False,
               approved_differences: Any = None,
               approve_supporting: bool = False,
               bound: tuple[Any, Any] | None = None) -> dict[str, Any]:
        """Insert missing identity rows; write only the differences / supporting rows approved.

        ``approved_differences`` is a set of ``(table, record key, field)`` exactly as shown by the
        preview; approving one never approves another. ``approve_overwrite=True`` approves all
        (programmatic use). Missing supporting rows of an EXISTING package need
        ``approve_supporting``. One transaction, then a read-back check; a repeat writes nothing.
        """
        plan = self.preview(mdb_path, identity, bound)
        result: dict[str, Any] = {"ok": False, "mdb_path": str(mdb_path), "summary": plan.summary(),
                                  "differences": plan.differences, "warnings": plan.warnings}
        if plan.errors:
            result["error"] = "; ".join(plan.errors)
            return result
        approved: Any = True if approve_overwrite else set(approved_differences or ())
        try:
            schema = self.context.mdb_service.read_schema(mdb_path)
            ordered_inserts = self._dependency_ordered_inserts(
                plan.inserts, schema.get("foreign_keys", []))
        except AttributeError:
            # Test doubles and older MDB adapters may not expose schema metadata; retain
            # the planner's explicitly declared parent-before-child order.
            ordered_inserts = list(plan.inserts)
        except Exception as exc:
            result["error"] = f"Could not verify MDB foreign-key dependencies: {exc}"
            return result
        ops: list[dict[str, Any]] = [{"op": "insert", "table": t, "rows": rows}
                                     for t, rows in ordered_inserts]
        applied_updates = plan.updates_for(approved)
        ops.extend(applied_updates)
        supporting = list(plan.supporting) if approve_supporting else []
        ops.extend({"op": "insert", "table": x["table"], "rows": x["rows"]} for x in supporting)
        applied_fields = sum(len(u["set"]) for u in applied_updates)
        result.update(
            inserted=sum(len(r) for _, r in plan.inserts) + sum(len(x["rows"]) for x in supporting),
            updated=len(applied_updates), fields_updated=applied_fields,
            pending_overwrite=plan.pending_overwrite - applied_fields,
            supporting_pending=0 if approve_supporting else sum(len(x["rows"]) for x in plan.supporting),
            comgroup_id=plan.comgroup_id, package_id=plan.package_id)
        if not ops:
            result["ok"] = True
            return result
        batch = self.context.mdb_service.execute_batch(mdb_path, ops, transaction=True)
        if not batch.ok:
            result.update(error=batch.first_error() or "MDB transaction failed.", inserted=0, updated=0,
                          fields_updated=0)
            return result
        check = self.preview(mdb_path, identity, bound)
        left = {(d["table"], d["key"], d["field"]) for d in check.differences}
        wrongly_open = [k for k in left if approved is True or k in approved]
        remaining = bool(check.errors or check.inserts or wrongly_open
                         or (approve_supporting and check.supporting))
        if remaining:
            result.update(error="Write completed but read-back verification failed: "
                          + "; ".join(check.errors or ["rows differ or are missing"]),
                          verification_failed=True)
            return result
        result.update(ok=True, verified=True)
        return result

    # -- coordinator contract (WorkflowMdbExportService) ------------------------

    def build_plan(self, snapshot, session) -> ProductPlan:
        """Read-only plan against the export session's own Package / ComGroup (matched by ID)."""
        if snapshot is None or getattr(snapshot, "product", None) is None:
            plan = ProductPlan(identity=ProductIdentity("", "", "", "", ""), mdb_path=str(session.mdb_path))
            plan.errors.append("Load a product before exporting Product metadata.")
            return plan
        identity = ProductIdentity.from_snapshot(snapshot)
        if session.package_id in (None, ""):
            plan = ProductPlan(identity=identity, mdb_path=str(session.mdb_path))
            plan.errors.append("The MDB export session has no Package ID.")
            return plan
        return self.preview(session.mdb_path, identity, bound=(session.package_id, session.comgroup_id))

    def export_to_session(
        self, snapshot, session, selected_article_ids: set[str] | None = None,
        dry_run: bool = False, overwrite_existing: bool = False,
    ) -> dict[str, Any]:
        """Coordinator entry: preview (``dry_run``) or write Product-owned fields of the session's rows.

        Differing existing fields are written only with ``overwrite_existing``; nothing is deleted.
        """
        plan = self.build_plan(snapshot, session)
        if plan.errors:
            return {"ok": False, "error": "; ".join(plan.errors), "counts": {}}
        counts = plan.counts()
        if dry_run:
            return {"ok": True, "dry_run": True, "counts": counts,
                    "conflicts": len(plan.updates), "plan": plan}
        result = self.export(session.mdb_path, ProductIdentity.from_snapshot(snapshot),
                             approve_overwrite=overwrite_existing,
                             bound=(session.package_id, session.comgroup_id))
        result["counts"] = counts
        if result.get("ok"):
            result["unchanged"] = sum(c["unchanged"] for c in counts.values())
            if not result.get("pending_overwrite"):
                sessions = self.context.mdb_export_session_service
                sessions.record_workflow(session, "product", {
                    "inserted": result.get("inserted", 0), "updated": result.get("updated", 0),
                    "unchanged": result["unchanged"],
                })
                sessions.save(session)
        return result

    # -- target resolution and session binding ---------------------------------

    def describe_target(self, snapshot, sessions, repository_info: dict | None) -> dict[str, Any]:
        """Step 1: where does this product's MDB live?

        ``kind`` is ``session`` (the product already has one), ``template`` (a new MDB must be
        created from the selected template; the UI supplies the output folder) or ``existing``
        (an existing series repository MDB, resolved by program code). Raises
        :class:`ProductTargetError` when no target can be identified.
        """
        repo = repository_info or {}
        selected = str(repo.get("ocd_path") or "")
        if selected and not repo.get("is_template"):
            # The workspace the user selected is authoritative. A stored per-product session that
            # points at some other MDB must never override it; it is rebound after a successful export.
            if not Path(selected).is_file():
                raise ProductTargetError(f"The selected workspace MDB was not found: {selected}")
            stored = None
            try:
                stored = sessions.load(snapshot)
            except Exception:
                stored = None            # unreadable stale binding: the selection still wins
            same = stored is not None and (os.path.normcase(os.path.abspath(stored.mdb_path))
                                           == os.path.normcase(os.path.abspath(selected)))
            if same:
                return {"kind": "session", "mdb_path": stored.mdb_path, "session": stored}
            return {"kind": "existing", "mdb_path": selected, "session": None,
                    "template_kind": str(repo.get("name") or ""), "rebind": stored is not None}
        session = sessions.get_active(snapshot)      # ExportSessionError propagates (missing file)
        if session is not None:
            return {"kind": "session", "mdb_path": session.mdb_path, "session": session}
        repo = repository_info or {}
        source = str(repo.get("ocd_path") or "")
        if not source:
            raise ProductTargetError("Open Repository and select a manufacturer template or series first.")
        if not Path(source).is_file():
            raise ProductTargetError(f"The selected repository MDB was not found:\n{source}")
        return {"kind": "template" if repo.get("is_template") else "existing", "mdb_path": source,
                "session": None, "template_kind": str(repo.get("name") or "")}

    def prepare_target(self, snapshot, sessions, target: dict[str, Any],
                       output_folder: str | Path | None = None) -> dict[str, Any]:
        """Step 2: initialize a new MDB from the template, or leave an existing one as it is."""
        if target["kind"] == "template":
            if not output_folder:
                raise ProductTargetError("Choose an output folder for the new MDB.")
            session = sessions.initialize(snapshot, output_folder, template_path=target["mdb_path"])
            return {**target, "kind": "session", "session": session, "mdb_path": session.mdb_path,
                    "created": True}
        return {**target, "created": False}

    def verify_identity(self, mdb_path: str | Path, identity: ProductIdentity) -> dict[str, Any]:
        """Resolve the package by Program Code AND check its ComGroup relationship (never by position)."""
        from services.mdb_manufacturer import ManufacturerLookupError, select_package
        try:
            data = self.context.mdb_service.read_tables(mdb_path, {
                "pkg": f"SELECT * FROM [{T_PKG}]", "grp": f"SELECT * FROM [{T_GRP}]",
                "mf": f"SELECT * FROM [{T_MF}]"})
        except Exception as exc:
            raise ProductTargetError(f"Could not read the MDB: {exc}") from exc
        try:
            package = select_package(data["pkg"], identity.program_code)
        except ManufacturerLookupError as exc:
            raise ProductTargetError(str(exc)) from exc
        groups = [g for g in data["grp"] if g.get("com_ComGroupID") == package.get("com_ComGroupID")]
        if len(groups) != 1 or _norm(groups[0].get("com_ComGroupCode")) != _norm(identity.comgroup_code):
            found = groups[0].get("com_ComGroupCode") if groups else None
            raise ProductTargetError(
                f"Package {identity.program_code!r} is linked to product line {found!r}, "
                f"not {identity.comgroup_code!r}.")
        mf = [m for m in data["mf"] if m.get("com_ManufacturerID") == groups[0].get("com_ManufacturerID")]
        if len(mf) != 1 or _norm(mf[0].get("reg_ManufacturerCode")) != _norm(identity.manufacturer_code):
            raise ProductTargetError(
                f"Product line {identity.comgroup_code!r} does not belong to manufacturer "
                f"{identity.manufacturer_code!r}.")
        return {"package_id": package["com_PackageID"], "comgroup_id": groups[0]["com_ComGroupID"],
                "manufacturer_id": mf[0]["reg_ManufacturerCode"]}

    def bind_session(self, sessions, snapshot, mdb_path: str | Path, identity: ProductIdentity,
                     template_kind: str = "", rebind: bool = False):
        """Step 6/7: attach (or refresh) the export session so later workflows use this identity.

        An existing session is refreshed in place; it is rebound to a different package only while
        no other workflow has exported through it. Without a session, the MDB is attached by
        Program Code (no sole-package fallback).
        """
        import os
        from services.mdb_export_session_service import ExportSessionError
        resolved = self.verify_identity(mdb_path, identity)
        if rebind:
            # The user explicitly selected this workspace; drop the stale binding to another MDB
            # (the other MDB file itself is never touched).
            sessions.discard(snapshot)
            session = None
        else:
            session = sessions.get_active(snapshot)
        if session is None:
            return sessions.attach_existing(snapshot, mdb_path, template_kind=template_kind,
                                            sole_package_fallback=False)
        same_file = (os.path.normcase(os.path.abspath(session.mdb_path))
                     == os.path.normcase(os.path.abspath(str(mdb_path))))
        if not same_file:
            raise ExportSessionError("The export session belongs to a different MDB.")
        changed = (session.package_id, session.comgroup_id) != (resolved["package_id"], resolved["comgroup_id"])
        if changed and any(name != "product" for name in session.workflow_status):
            raise ExportSessionError(
                "This session already exported other workflows under a different package; "
                "it cannot be rebound to another package.")
        session.package_id = resolved["package_id"]
        session.comgroup_id = resolved["comgroup_id"]
        session.manufacturer_id = resolved["manufacturer_id"]
        session.program_code = identity.program_code
        session.series_id = identity.comgroup_code
        sessions.record_workflow(session, "product", {"package_id": session.package_id,
                                                      "comgroup_id": session.comgroup_id})
        sessions.save(session)
        return session


class ProductTargetError(RuntimeError):
    """The Product workflow's target MDB / identity cannot be resolved."""
