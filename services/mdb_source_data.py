"""MDB structures the engineering model has no field for, kept on the working copy.

The MDB import stores them in ``snapshot.workflow_state["mdb_source"]`` (plain
JSON values, keyed by codes and names), so they are saved with the project and
the exporters can read them from the working copy alone.
"""
from __future__ import annotations

from typing import Any

KEY = "mdb_source"

_ARTICLE = "tCOMd_Article AS a"

#: name -> SELECT. Each result row becomes a list in the SELECT's column order.
_QUERIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "package": (
        "SELECT p.reg_ProgramCode AS c1, p.reg_ProgramLabel AS c2, g.com_ComGroupCode AS c3, "
        "g.com_ComGroupLabel AS c4 "
        "FROM tCOMd_Package AS p LEFT JOIN tCOMd_ComGroup AS g ON p.com_ComGroupID = g.com_ComGroupID",
        ("c1", "c2", "c3", "c4")),
    "unlinked_relations": (
        "SELECT r.com_RelationName AS c1 FROM tCOMd_Relation AS r LEFT JOIN tCOMd_RelObjRel AS x "
        "ON r.com_RelationID = x.com_RelationID WHERE x.com_RelationID IS NULL",
        ("c1",)),
    "version": (
        "SELECT reg_VersionMajor AS c1, reg_VersionMinor AS c2, reg_VersionBuild AS c3 "
        "FROM tCOMd_Package",
        ("c1", "c2", "c3")),
    "ofml_types": (
        "SELECT com_OfmlTypeLabel AS c1, com_OfmlTypeMF AS c2, com_OfmlTypePK AS c3, "
        "com_OfmlTypeName AS c4 FROM tCOMd_OfmlType",
        ("c1", "c2", "c3", "c4")),
    "article_odb": (
        f"SELECT a.com_ArticleCode AS c1, t.com_OfmlTypeLabel AS c2, a.com_ODBMF AS c3, "
        "a.com_ODBPK AS c4, a.com_ODBName AS c5 "
        f"FROM {_ARTICLE} LEFT JOIN tCOMd_OfmlType AS t ON a.com_OfmlTypeID = t.com_OfmlTypeID",
        ("c1", "c2", "c3", "c4", "c5")),
    "article_series": (
        f"SELECT a.com_ArticleCode AS c1, g.com_ComGroupCode AS c2 FROM {_ARTICLE} "
        "INNER JOIN tCOMd_ComGroup AS g ON a.com_ComGroupID = g.com_ComGroupID",
        ("c1", "c2")),
    "code_schemes": (
        "SELECT com_CodeSchemeName AS c1, com_CodeSchemeBody AS c2, com_CSVarCodeSep AS c3, "
        "com_CSValueSep AS c4, com_CSVisibilityCode AS c5, com_CSInVisibleChar AS c6, "
        "com_CSUnselectChar AS c7, com_CSTrim AS c8, com_MultiOptionSeparator AS c9, "
        "com_MultiOptionBracket AS c10 FROM tCOMd_CodeScheme",
        tuple(f"c{i}" for i in range(1, 11))),
    "article_schemes": (
        f"SELECT a.com_ArticleCode AS c1, s.com_CodeSchemeName AS c2 FROM {_ARTICLE} "
        "INNER JOIN tCOMd_CodeScheme AS s ON a.com_CodeSchemeID = s.com_CodeSchemeID",
        ("c1", "c2")),
    # Value texts are named freely in the MDB, so the link cannot be derived from the code.
    "value_texts": (
        "SELECT c.com_ClassName AS c1, p.com_PropName AS c2, v.com_PropValueFrom AS c3, "
        "t.com_TextName AS c4 FROM ((tCOMd_PropValue AS v "
        "INNER JOIN tCOMd_Property AS p ON v.com_PropertyID = p.com_PropertyID) "
        "INNER JOIN tCOMd_Class AS c ON p.com_ClassID = c.com_ClassID) "
        "INNER JOIN tCOMd_Text AS t ON v.com_TextID = t.com_TextID",
        ("c1", "c2", "c3", "c4")),
    "art_base": (
        "SELECT a.com_ArticleCode AS c1, b.com_ClassName AS c2, b.com_PropName AS c3, "
        "b.com_PropValue AS c4 FROM tCOMd_ArtBase AS b "
        "INNER JOIN tCOMd_Article AS a ON b.com_ArticleID = a.com_ArticleID",
        ("c1", "c2", "c3", "c4")),
    "classification": (
        "SELECT a.com_ArticleCode AS c1, s.com_ClassificationSystemCode AS c2, s.com_Version AS c3, "
        "c.com_ClassificationCode AS c4 FROM (tCOMd_ArticleClassification AS c "
        "INNER JOIN tCOMd_Article AS a ON c.com_ArticleID = a.com_ArticleID) "
        "INNER JOIN tCOMd_ClassificationSystem AS s "
        "ON c.com_ClassificationSystemID = s.com_ClassificationSystemID",
        ("c1", "c2", "c3", "c4")),
    "property_groups": (
        "SELECT g.com_PropertyGroupName AS c1, p.com_Order AS c2, p.com_ClassName AS c3, "
        "p.com_PropertyName AS c4 FROM tCOMd_PropertyGroupProp AS p "
        "INNER JOIN tCOMd_PropertyGroup AS g ON p.com_PropertyGroupID = g.com_PropertyGroupID",
        ("c1", "c2", "c3", "c4")),
    "article_property_groups": (
        "SELECT a.com_ArticleCode AS c1, x.com_Order AS c2, g.com_PropertyGroupName AS c3, "
        "t.com_TextName AS c4 FROM ((tCOMd_ArticlePropertyGroup AS x "
        "INNER JOIN tCOMd_Article AS a ON x.com_ArticleID = a.com_ArticleID) "
        "INNER JOIN tCOMd_PropertyGroup AS g ON x.com_PropertyGroupID = g.com_PropertyGroupID) "
        "LEFT JOIN tCOMd_Text AS t ON x.com_TextID = t.com_TextID",
        ("c1", "c2", "c3", "c4")),
    "article_taxes": (
        "SELECT a.com_ArticleCode AS c1, s.com_TaxSchemeName AS c2, x.com_TaxValidFrom AS c3, "
        "x.com_TaxValidTo AS c4 FROM (tCOMd_ArticleTax AS x "
        "INNER JOIN tCOMd_Article AS a ON x.com_ArticleID = a.com_ArticleID) "
        "INNER JOIN tCOMd_TaxScheme AS s ON x.com_TaxSchemeID = s.com_TaxSchemeID",
        ("c1", "c2", "c3", "c4")),
    "tax_schemes": (
        "SELECT s.com_TaxSchemeName AS c1, r.sys_ISOCountryCode AS c2, r.sys_ISORegionCode AS c3, "
        "r.com_Order AS c4, r.com_TaxType AS c5, r.com_TaxCategory AS c6 "
        "FROM tCOMd_TaxSchemeRegion AS r INNER JOIN tCOMd_TaxScheme AS s "
        "ON r.com_TaxSchemeID = s.com_TaxSchemeID",
        tuple(f"c{i}" for i in range(1, 7))),
    "roundings": (
        "SELECT n.com_RoundingName AS c1, r.com_Order AS c2, r.com_MinPriceValue AS c3, "
        "r.com_MaxPriceValue AS c4, r.com_RoundingType AS c5, r.com_Precision AS c6, "
        "r.com_AddBefore AS c7, r.com_AddAfter AS c8 FROM tCOMd_RoundingRule AS r "
        "INNER JOIN tCOMd_Rounding AS n ON r.com_RoundingID = n.com_RoundingID",
        tuple(f"c{i}" for i in range(1, 9))),
}


def read_mdb_source(mdb_service: Any, path: str) -> dict[str, Any]:
    """Read the structures above from ``path`` (read-only).

    A section whose tables the MDB does not have is listed in ``unread``.
    """
    queries = {name: sql for name, (sql, _columns) in _QUERIES.items()}
    try:
        results = mdb_service.read_tables(path, queries)
    except Exception:
        # One missing table fails the whole batch: read section by section.
        results = {}
        for name, sql in queries.items():
            try:
                results[name] = mdb_service.read_table(path, sql)
            except Exception:
                continue
    data: dict[str, Any] = {"path": str(path), "unread": []}
    for name, (_sql, columns) in _QUERIES.items():
        if name not in results:
            data["unread"].append(name)
            continue
        data[name] = [[row.get(column) for column in columns] for row in results[name]]
    return data


def roundings_by_id(mdb_service: Any, path: str) -> dict[str, str]:
    """``{com_RoundingID: name}``; empty when the MDB has no rounding table."""
    try:
        rows = mdb_service.read_table(path, "SELECT com_RoundingID, com_RoundingName FROM tCOMd_Rounding")
    except Exception:
        return {}
    return {str(r.get("com_RoundingID")): str(r.get("com_RoundingName") or "") for r in rows}


def source_of(snapshot: Any) -> dict[str, Any]:
    """The stored MDB structures of a snapshot (empty for a PDM snapshot)."""
    state = getattr(snapshot, "workflow_state", None)
    value = state.get(KEY) if isinstance(state, dict) else None
    return value if isinstance(value, dict) else {}


def by_code(snapshot: Any, section: str) -> dict[str, list[list[Any]]]:
    """Rows of ``section`` grouped by their first column, without that column."""
    grouped: dict[str, list[list[Any]]] = {}
    for row in source_of(snapshot).get(section) or []:
        grouped.setdefault(str(row[0] or ""), []).append(list(row[1:]))
    return grouped
