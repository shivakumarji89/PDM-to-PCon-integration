"""Export and Development reduction: a genuine PDM Order Code wins over a stale ``ClassValue.code``.

Covers the incremental Properties & Values export (Maintenance + Development share it) and the
Development article-set reduction. Mask-derived, blank-source, manual and id-less values keep the
existing precedence. Full OCD / Text / relation exports are untouched (see the Text lookup test).
Previously exported MDB rows are NOT repaired by this change.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from models.mdb_export_session import MdbExportSession
from models.property_value import (
    CODE_SOURCE_MASK, CODE_SOURCE_ORDER_CODE, class_value_code,
)
from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService
from services.text_mdb_export_service import TextMdbExportService
from test_properties_values_mdb_export_service import _ExportFakeMdb

OC, MASK, NONE = CODE_SOURCE_ORDER_CODE, CODE_SOURCE_MASK, ""


def _pv(vid, code, source, text=None):
    return SimpleNamespace(id=vid, property_id="p1", value=text or f"val {vid}", code=code, code_source=source)


def _cv(vid, code, text=None):
    return SimpleNamespace(value_id=vid, code=code, value=text or f"val {vid}")


# -- shared helper ---------------------------------------------------------------------------------
def test_class_value_code_rule():
    by_id = {"1": _pv("1", "08", OC), "2": _pv("2", "MK", MASK), "3": _pv("3", "", NONE), "4": _pv("4", "  ", OC)}
    assert class_value_code(_cv("1", "ZZ"), by_id) == "08"          # genuine wins (stale)
    assert class_value_code(_cv("1", ""), by_id) == "08"            # genuine wins (blank)
    assert class_value_code(_cv("1", "08"), by_id) == "08"          # matching
    assert class_value_code(_cv("2", "QQ"), by_id) == "QQ"          # mask: class code
    assert class_value_code(_cv("3", " QQ "), by_id) == "QQ"        # no PDM code: class code, stripped
    assert class_value_code(_cv("4", "QQ"), by_id) == "QQ"          # blank genuine is not genuine
    assert class_value_code(_cv("manual:1", "Q"), by_id) == "Q"     # manual
    assert class_value_code(_cv("", "Q"), by_id) == "Q"             # id-less
    assert class_value_code(_cv("9", "Q"), by_id) == "Q"            # id unknown to PDM


# -- Properties & Values export ---------------------------------------------------------------------
def _export(tmp_path, pdm_values, class_values, workflow_module="development"):
    mdb_path = tmp_path / "p.mdb"
    mdb_path.touch()
    data = {
        "package": [{"com_PackageID": 10}],
        "classes": [{"com_ClassID": 20, "com_ClassName": "Desk_Attribute", "com_PackageID": 10}],
        "articles": [{"com_ArticleID": 5, "com_ArticleCode": "BASE", "com_PackageID": 10}],
        "properties": [], "values": [], "texts": [], "relobjs": [],
    }
    db = _ExportFakeMdb(data)
    session = MdbExportSession(
        product_key="id:p1", mdb_path=str(mdb_path), package_id=10,
        article_map={"BASE": {"mdb_id": 5}},
        prototypes={"tCOMd_Property": {"com_StatusInfoID": 3}, "tCOMd_PropValue": {"com_StatusInfoID": 3}},
    )
    sessions = SimpleNamespace(
        product_key=lambda _s: "id:p1",
        record_workflow=lambda cur, wf, counts: cur.workflow_status.update({wf: {"status": "exported"}}),
        save=lambda _s: None,
    )
    prop = SimpleNamespace(id="p1", name="Depth", code="DEP", data_type="C", values=pdm_values)
    assignment = SimpleNamespace(
        property_id="p1", property_name="Depth", values=class_values, text_block="Depth",
        usage="Configuration", type="C", placement=0, relation_object="",
    )
    classes = [SimpleNamespace(id="c1", name="Desk_Attribute", properties=[assignment])]
    snapshot = SimpleNamespace(
        product=SimpleNamespace(id="p1", category="Desk", range_name="Desk"),
        articles=[SimpleNamespace(id="a1", product_id="prod1")],
        properties=[prop], property_values=list(pdm_values), options=[], option_values=[],
        article_property_value_ids={"a1": [v.id for v in pdm_values]},
        product_property_value_ids={}, product_option_value_ids={},
        product_range={"prod1": "Desks"}, attribute_range={"p1": ["Desks"]},
        article_sets=[], split_classes_by_group=False, class_group_basis="range",
    )
    # The pre-existing code map (PDM code or decoded; '#' stripped) - unchanged by this fix.
    code_map = {str(v.id): (v.code or "").replace("#", "") for v in pdm_values}
    xocd = SimpleNamespace(
        base_code_entries=lambda _s: [("a1", "BASE")],
        _value_code_map=lambda _s: code_map,
        _value_lengths=lambda _s: {"p1": 2},
        _prop_ident=lambda n: str(n).replace(" ", "_"),
    )
    ctx = SimpleNamespace(
        mdb_export_session_service=sessions, mdb_service=db, xocd_export_service=xocd,
        engineering_class_service=SimpleNamespace(get_classes=lambda _s: classes),
    )
    result = PropertiesValuesMdbExportService(ctx).export_to_session(snapshot, session, {"a1"})
    assert result["ok"], result
    return data, result


def _codes(data):
    return [row["com_PropValueFrom"] for row in data["values"]]


@pytest.mark.parametrize("class_code, expected", [
    ("ZZ", ["08"]),      # 1. stale
    ("", ["08"]),        # 2. blank
    ("08", ["08"]),      # 3. matching
])
def test_genuine_order_code_is_exported_whatever_the_class_code(tmp_path, class_code, expected):
    data, _ = _export(tmp_path, [_pv("v1", "08", OC)], [_cv("v1", class_code)])
    assert _codes(data) == expected


def test_product_mask_code_keeps_the_class_code(tmp_path):                                  # 4.
    data, _ = _export(tmp_path, [_pv("v1", "MK", MASK)], [_cv("v1", "QQ")])
    assert _codes(data) == ["QQ"]
    data, _ = _export(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path,
                      [_pv("v1", "MK", MASK)], [_cv("v1", "")])
    assert _codes(data) == ["MK"]                                  # blank class -> existing code_map fallback


def test_no_pdm_code_keeps_existing_behaviour(tmp_path):                                    # 5.
    data, _ = _export(tmp_path, [_pv("v1", "", NONE)], [_cv("v1", "QQ")])
    assert _codes(data) == ["QQ"]
    (tmp_path / "c").mkdir()
    data, _ = _export(tmp_path / "c", [_pv("v1", "", NONE)], [_cv("v1", "")])
    assert _codes(data) == []                                      # missing code is still skipped


def test_manual_value_is_exported_unchanged_next_to_genuine_ones(tmp_path):                 # 6.
    # Manual / id-less values never replace a genuine PDM code. For an in-scope property the existing
    # article scope still limits export to PDM values (unchanged), so only the genuine one is written.
    data, _ = _export(
        tmp_path, [_pv("v1", "08", OC)],
        [_cv("manual:1", "XX"), _cv("v1", "ZZ"), _cv("", "YY")],
    )
    assert _codes(data) == ["08"]


def test_duplicate_code_collision_and_existing_dedup(tmp_path):                            # 7.
    # v1's stale class code equals v2's PDM code; each genuine value still gets its own PDM code.
    data, _ = _export(
        tmp_path, [_pv("v1", "08", OC), _pv("v2", "06", OC)],
        [_cv("v1", "06"), _cv("v2", "08")],
    )
    assert _codes(data) == ["08", "06"]
    # A manual value repeating a genuine code is still de-duplicated (first wins, ordering kept).
    (tmp_path / "d").mkdir()
    data, _ = _export(tmp_path / "d", [_pv("v1", "08", OC)], [_cv("v1", "ZZ"), _cv("manual:2", "08")])
    assert _codes(data) == ["08"]
    assert [r["com_PropValPosition"] for r in data["values"]] == [100]


def test_hash_flag_is_stripped_from_the_pdm_code_on_export(tmp_path):
    # The trailing "#" is a PDM flag, not part of the exported code (normalize_value_code, Class Creation export rules).
    data, _ = _export(tmp_path, [_pv("v1", "1FD#", OC)], [_cv("v1", "ZZ")])
    assert _codes(data) == ["1FD"]


def test_class_values_are_not_modified_by_export(tmp_path):
    cvs = [_cv("v1", "ZZ")]
    _export(tmp_path, [_pv("v1", "08", OC)], cvs)
    assert [(c.value_id, c.code) for c in cvs] == [("v1", "ZZ")]


def test_maintenance_and_development_use_the_same_properties_values_exporter():          # 9.
    from services.workflow_mdb_export_service import WorkflowMdbExportService

    ctx = SimpleNamespace()
    for _module in ("maintenance", "development"):
        assert isinstance(
            WorkflowMdbExportService(ctx)._service("properties_values"), PropertiesValuesMdbExportService
        )


def test_text_export_finds_the_value_row_after_a_stale_class_code(tmp_path):              # 10.
    data, _ = _export(tmp_path, [_pv("v1", "08", OC)], [_cv("v1", "ZZ")])
    index: dict = {}
    for row in data["values"]:
        index.setdefault((str(row["com_PropertyID"]), TextMdbExportService._key(row["com_PropValueFrom"])), []).append(row)
    pid = data["properties"][0]["com_PropertyID"]
    # Text export looks the row up by the PDM code of the source value.
    assert len(TextMdbExportService._value_rows(index, pid, "08", "08")) == 1


# -- Development article-set reduction ---------------------------------------------------------------
def _suffix_snapshot(source, class_code_fs1):
    """The ModelSuffix feature scenario of test_class_creation_reduction, with a chosen PDM provenance
    and class code for ``fs1`` (PDM code S1). Only a class-vocabulary match connects fs1 to a1."""
    from models.engineering_class import ClassPropertyAssignment, ClassValue
    from models.property import Property
    from models.property_value import PropertyValue
    from test_class_creation_reduction import _snapshot

    snapshot = _snapshot()
    snapshot.properties.append(Property(
        id="p2", name="Feature", has_dependent_options=True,
        values=[
            PropertyValue(id="fs1", property_id="p2", value="Feature S1", code="S1", model_suffix="S1", code_source=source),
            PropertyValue(id="fs2", property_id="p2", value="Feature S2", code="S2", model_suffix="S2", code_source=source),
        ],
    ))
    snapshot.engineering.classes[0].properties.append(ClassPropertyAssignment(
        property_id="p2", property_name="Feature", width=2, placement=1,
        values=[ClassValue(value_id="fs1", code=class_code_fs1, value="Feature S1"),
                ClassValue(value_id="fs2", code="S2", value="Feature S2")],
    ))
    return snapshot


def _feature_values(snapshot):
    from test_class_creation_reduction import _service

    article_set = _service(snapshot).materialize_class_creation_article_sets(snapshot)[0]
    feature = next(a for a in article_set.properties if a.id == "p2")
    return {v.id: (v.code, list(v.article_ids)) for v in feature.values}


@pytest.mark.parametrize("class_code", ["STALE", "", "S1"])
def test_reduction_matches_the_pdm_code_and_keeps_the_pdm_value_id(class_code):             # 8.
    snapshot = _suffix_snapshot(OC, class_code)
    original_links = deepcopy(snapshot.article_property_value_ids)
    values = _feature_values(snapshot)
    assert values["fs1"] == ("S1", ["a1"])                          # matched by PDM code; PDM value id kept
    assert values["fs2"] == ("S2", ["a2"])
    assert snapshot.article_property_value_ids == original_links    # source links untouched
    assert snapshot.engineering.classes[0].properties[1].values[0].code == class_code   # class value untouched


@pytest.mark.parametrize("source", [MASK, NONE])
def test_reduction_without_a_genuine_code_keeps_the_class_code_vocabulary(source):
    snapshot = _suffix_snapshot(source, "STALE")
    values = _feature_values(snapshot)
    assert values.get("fs1", ("S1", []))[1] == []                    # stale class code still blocks fs1
    assert values["fs2"] == ("S2", ["a2"])
