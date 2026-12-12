"""Reviewed Class Creation MDB export rules (docs/03_Workflows/Class_Creation_MDB_Export_Review_Report.md).

Covers: central ``#`` normalisation, OFML-identifier class names, strict CodeScheme tokens, the shared
per-property export checkbox, value-less property rules, ``PropDigits``, explicit column defaults and
"a blocking error writes nothing".
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from models.mdb_export_session import MdbExportSession
from models.property_value import class_value_code, normalize_value_code
from services.class_creation_mdb_export_service import ClassCreationMdbExportService
from services.class_creation_preflight import (
    check_class_names, check_value_codes, existing_scheme_tokens, required_digits, scheme_tokens,
)
from services.class_export_selection import (
    classes_for_article_export, export_enabled_classes, is_property_exported,
)
from services.ocd_export_service import OcdExportService
from services.properties_values_mdb_export_service import PropertiesValuesMdbExportService


# -- central value-code normalisation ------------------------------------------------------------

def test_normalize_value_code_drops_hash_flag_and_whitespace():
    assert normalize_value_code(" ZMA# ") == "ZMA"
    assert normalize_value_code("1FD#") == "1FD"
    assert normalize_value_code(None) == ""
    assert normalize_value_code("A1") == "A1"


def test_class_value_code_is_normalised_for_genuine_order_codes_and_class_codes():
    genuine = SimpleNamespace(code="ZMA#", code_source="order_code")
    assert class_value_code(SimpleNamespace(value_id="v1", code="old"), {"v1": genuine}) == "ZMA"
    assert class_value_code(SimpleNamespace(value_id="", code="B#"), {}) == "B"


# -- class names -----------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["RY3XB_ATTRIBUTE", "Desk_Option", "PLC", "A1_B2"])
def test_valid_class_names_pass(name):
    assert check_class_names([name]).ok


@pytest.mark.parametrize("name", ["RYSCRMDL._ATTRIBUTE", "A-B_OPTION", "A B", ""])
def test_class_names_with_period_dash_space_or_empty_are_blocked(name):
    result = check_class_names([name])
    assert not result.ok and result.blocking


def test_class_name_length_case_collision_and_leading_digit():
    assert not check_class_names(["X" * 51]).ok
    assert not check_class_names(["Desk_Attr", "DESK_ATTR"]).ok
    digit = check_class_names(["120Degree_ATTRIBUTE"])
    assert digit.ok and digit.warnings


# -- CodeScheme tokens -----------------------------------------------------------------------------

def test_scheme_tokens_round_trip_valid_tokens():
    body = "@,@,@,RY3XS_ATTRIBUTE:Depth, ,RY3XS_OPTION:Worktop_Finish"
    assert scheme_tokens(body) == ["RY3XS_ATTRIBUTE:Depth", "RY3XS_OPTION:Worktop_Finish"]


def test_malformed_generated_token_is_an_error_never_silently_truncated():
    # The old regex findall turned this into the valid-looking "_ATTRIBUTE:Width".
    with pytest.raises(ValueError):
        scheme_tokens("@,@,RYSCRMDL._ATTRIBUTE:Width")


def test_existing_body_is_read_leniently_and_table_calls_are_not_tokens():
    body = "@,@,TABLE CODE1(COL_W=W, ,A_ATTR:Width, ,-"
    assert existing_scheme_tokens(body) == {"A_ATTR:Width"}


def test_extend_body_keeps_existing_body_verbatim_and_adds_only_missing_tokens():
    out = ClassCreationMdbExportService._extend_body("@,@,A:X", ["A:X", "A:Y"], 2)
    assert out == "@,@,A:X, ,A:Y"


# -- digits / values ---------------------------------------------------------------------------------

def test_required_digits_is_never_smaller_than_codes_or_width():
    assert required_digits(declared=1, width=2, codes=["N", "A", "FN", "FA"]) == 2
    assert required_digits(declared=0, width=0, codes=[]) == 1
    assert required_digits(declared=6, width=0, codes=["ABCDE"]) == 6  # PDM-derived floor kept


def test_value_code_rules_space_reserved_length_collision():
    assert not check_value_codes("p", ["A B"]).ok
    assert check_value_codes("p", ["A B"], text_type=True).ok
    assert not check_value_codes("p", ["VOID"]).ok
    assert not check_value_codes("p", ["C" * 31]).ok
    assert not check_value_codes("p", ["A", "a"]).ok


# -- shared export checkbox ----------------------------------------------------------------------------

def _classes():
    return [
        SimpleNamespace(id="c1", name="Desk_Attribute", properties=[
            SimpleNamespace(property_id="p1"), SimpleNamespace(property_id="p2")]),
        SimpleNamespace(id="c2", name="Desk_Option", properties=[SimpleNamespace(property_id="o1")]),
    ]


def test_export_enabled_classes_without_overrides_is_the_same_list_content():
    classes = _classes()
    snapshot = SimpleNamespace()
    assert export_enabled_classes(snapshot, classes) == classes
    assert is_property_exported(snapshot, "p1")


def test_export_enabled_classes_drops_unticked_properties_without_mutating_the_source():
    classes = _classes()
    snapshot = SimpleNamespace(mdb_export_property_overrides={"p2": False, "o1": True})
    result = export_enabled_classes(snapshot, classes)
    assert [a.property_id for a in result[0].properties] == ["p1"]
    assert [a.property_id for a in result[1].properties] == ["o1"]
    assert [a.property_id for a in classes[0].properties] == ["p1", "p2"]  # source untouched


def test_full_and_incremental_selection_use_the_same_helper():
    snapshot = SimpleNamespace(
        mdb_export_property_overrides={"p2": False},
        engineering=SimpleNamespace(classes=_classes()),
    )
    full = OcdExportService._mdb_export_classes(snapshot)
    shared = export_enabled_classes(snapshot, snapshot.engineering.classes)
    assert [[a.property_id for a in c.properties] for c in full] == \
        [[a.property_id for a in c.properties] for c in shared]


def test_classes_for_article_itself_is_unchanged_and_ignores_the_checkbox(monkeypatch):
    import services.class_export_selection as sel
    seen = {}

    def fake(snapshot, classes, article_id, base_of=None):
        seen["props"] = [a.property_id for c in classes for a in c.properties]
        return classes

    monkeypatch.setattr(sel, "classes_for_article", fake)
    snapshot = SimpleNamespace(mdb_export_property_overrides={"p2": False})
    classes_for_article_export(snapshot, _classes(), "a1")
    assert seen["props"] == ["p1", "o1"]  # unticked p2 removed only on the export path
    from services.class_creation_selection_service import classes_for_article
    import inspect
    assert list(inspect.signature(classes_for_article).parameters) == ["snapshot", "classes", "article_id", "base_of"]


# -- Properties & Values integration ------------------------------------------------------------------

class _PvMdb:
    def __init__(self, data):
        self.data = data
        self.batches = []

    @staticmethod
    def is_available():
        return True

    def read_tables(self, _path, queries):
        return {name: deepcopy(self.data.get(name, [])) for name in queries}

    def execute_batch(self, _path, operations, transaction=False):
        assert transaction is True
        self.batches.append(deepcopy(operations))
        tables = {"tCOMd_Property": "properties", "tCOMd_PropValue": "values"}
        for op in operations:
            self.data.setdefault(tables[op["table"]], []).extend(deepcopy(op["rows"]))
        return SimpleNamespace(ok=True, first_error=lambda: None)


def _pv_run(tmp_path, assignments, *, pdm_values=(), existing_properties=(), existing_values=(),
            overrides=None, prototypes=None, dry_run=False):
    mdb_path = tmp_path / "p.mdb"
    mdb_path.touch()
    data = {
        "package": [{"com_PackageID": 10}],
        "classes": [{"com_ClassID": 20, "com_ClassName": "Desk_Attribute", "com_PackageID": 10}],
        "articles": [{"com_ArticleID": 5, "com_ArticleCode": "BASE", "com_PackageID": 10}],
        "properties": list(existing_properties), "values": list(existing_values), "texts": [], "relobjs": [],
    }
    db = _PvMdb(data)
    session = MdbExportSession(
        product_key="id:p1", mdb_path=str(mdb_path), package_id=10,
        article_map={"BASE": {"mdb_id": 5}},
        prototypes=prototypes or {
            "tCOMd_Property": {"com_StatusInfoID": 3, "com_PropObligatory": False,
                               "com_PropAddValues": True, "com_PropPrintCode": "9"},
            "tCOMd_PropValue": {"com_StatusInfoID": 3, "com_PropValueTo": "x"},
        },
    )
    sessions = SimpleNamespace(
        product_key=lambda _s: "id:p1",
        record_workflow=lambda cur, wf, counts: cur.workflow_status.update({wf: {"status": "exported"}}),
        save=lambda _s: None,
    )
    pdm = list(pdm_values)
    props = []
    for a in assignments:
        props.append(SimpleNamespace(id=a.property_id, name=a.property_name, code="", data_type=a.type or "C",
                                     values=[v for v in pdm if v.property_id == a.property_id]))
    snapshot = SimpleNamespace(
        product=SimpleNamespace(id="p1", category="Desk", range_name="Desk"),
        articles=[SimpleNamespace(id="a1", product_id="prod1")],
        properties=props, property_values=pdm, options=[], option_values=[],
        article_property_value_ids={"a1": [v.id for v in pdm]},
        product_property_value_ids={}, product_option_value_ids={},
        product_range={"prod1": "Desks"}, attribute_range={}, article_sets=[],
        split_classes_by_group=False, class_group_basis="range",
        mdb_export_property_overrides=overrides or {},
    )
    xocd = SimpleNamespace(
        base_code_entries=lambda _s: [("a1", "BASE")],
        _value_code_map=lambda _s: {v.id: normalize_value_code(v.code) for v in pdm},
        _value_lengths=lambda _s: {},
        _prop_ident=lambda name: str(name).replace(" ", "_"),
    )
    context = SimpleNamespace(
        mdb_export_session_service=sessions, mdb_service=db, xocd_export_service=xocd,
        engineering_class_service=SimpleNamespace(
            get_classes=lambda _s: [SimpleNamespace(id="c1", name="Desk_Attribute", properties=list(assignments))]),
    )
    result = PropertiesValuesMdbExportService(context).export_to_session(snapshot, session, {"a1"}, dry_run=dry_run)
    return result, db


def _a(pid, name, *, usage="Configuration", type_="C", width=0, values=()):
    return SimpleNamespace(
        property_id=pid, property_name=name, usage=usage, type=type_, width=width, placement=0,
        text_block=name, relation_object="",
        values=[SimpleNamespace(value_id=v.id, code=v.code, value=v.value) for v in values],
    )


def _v(vid, pid, code):
    return SimpleNamespace(id=vid, property_id=pid, code=code, value=code, code_source="order_code")


def test_hash_is_normalised_and_explicit_defaults_beat_prototype_leakage(tmp_path):
    values = [_v("v1", "p1", "ZMA#"), _v("v2", "p1", "1FD#")]
    result, db = _pv_run(tmp_path, [_a("p1", "Fabric", width=2, values=values)], pdm_values=values)
    assert result["ok"], result
    prop = db.data["properties"][0]
    assert [v["com_PropValueFrom"] for v in db.data["values"]] == ["ZMA", "1FD"]
    assert prop["com_PropObligatory"] is True and prop["com_PropAddValues"] is False
    assert prop["com_PropPrintCode"] == "0" and prop["com_StatusInfoID"] is None
    assert prop["com_PropDigits"] >= 3  # longest code
    for row in db.data["values"]:
        assert row["com_StatusInfoID"] is None and row["com_PropValueTo"] == ""
        assert row["com_PropValOpCodeFrom"] == "EQ" and row["com_PropValIsDefault"] is False


def test_digits_cover_class_width_and_longest_code(tmp_path):
    values = [_v("v1", "p1", "N"), _v("v2", "p1", "FN")]
    result, db = _pv_run(tmp_path, [_a("p1", "Access", width=2, values=values)], pdm_values=values)
    assert result["ok"], result
    assert db.data["properties"][0]["com_PropDigits"] == 2


def test_columns_missing_from_the_prototype_are_left_to_the_engine_default(tmp_path):
    values = [_v("v1", "p1", "A")]
    result, db = _pv_run(tmp_path, [_a("p1", "Colour", values=values)], pdm_values=values,
                         prototypes={"tCOMd_Property": {"com_PropInfoPicPrefix": ""}, "tCOMd_PropValue": {"com_PropValueRaster": ""}})
    assert result["ok"], result
    assert "com_PropObligatory" not in db.data["properties"][0]


def test_hash_collision_blocks_and_writes_nothing(tmp_path):
    values = [_v("v1", "p1", "ZMA#"), _v("v2", "p1", "ZMA")]
    result, db = _pv_run(tmp_path, [_a("p1", "Fabric", values=values)], pdm_values=values)
    assert result["ok"] is False and "ZMA" in result["error"] and result["blocking"]
    assert db.batches == []


def test_configuration_property_without_values_warns_and_retains_the_definition(tmp_path):
    # Aligned with Generate MDB: a coded-value-less configuration property no longer aborts the
    # export; its definition is kept, no value rows are written, and a warning is reported.
    codeless = _v("v0", "p1", "")  # the article carries a value, but it has no code
    result, db = _pv_run(tmp_path, [_a("p1", "Type", values=[codeless]), _a("p2", "Colour",
                         values=[_v("v1", "p2", "R")])], pdm_values=[codeless, _v("v1", "p2", "R")])
    assert result["ok"] is True, result
    assert not result.get("blocking")
    assert any("Desk_Attribute.Type" in m and "no exportable values" in m for m in result["warnings"])
    assert len(db.data["properties"]) == 2
    assert len(db.data["values"]) == 1  # only the coded value of Colour; Type gets no value rows


def test_configuration_property_without_values_is_not_blocking_in_the_dry_run(tmp_path):
    codeless = _v("v0", "p1", "")
    result, db = _pv_run(tmp_path, [_a("p1", "Type", values=[codeless])], pdm_values=[codeless], dry_run=True)
    assert result["ok"] is True and result["dry_run"] is True
    assert not result.get("blocking")
    assert db.batches == []


def test_graphic_property_without_values_is_allowed(tmp_path):
    codeless = _v("v0", "p1", "")
    result, db = _pv_run(tmp_path, [_a("p1", "Series", usage="Graphic", values=[codeless])], pdm_values=[codeless])
    assert result["ok"], result
    assert db.data["properties"][0]["com_PropScopeCode"] == "RG"
    assert db.data["values"] == []


def test_text_property_never_generates_values_and_is_not_blocked(tmp_path):
    values = [_v("v1", "p1", "A"), _v("v2", "p1", "B")]
    result, db = _pv_run(tmp_path, [_a("p1", "Remark", type_="T", values=values)], pdm_values=values)
    assert result["ok"], result
    assert db.data["properties"][0]["com_PropTypeCode"] == "T"
    assert db.data["values"] == []


def test_code_less_values_are_skipped_with_a_warning_when_others_have_codes(tmp_path):
    values = [_v("v1", "p1", "A"), _v("v2", "p1", "")]
    result, db = _pv_run(tmp_path, [_a("p1", "Colour", values=values)], pdm_values=values)
    assert result["ok"], result
    assert [v["com_PropValueFrom"] for v in db.data["values"]] == ["A"]
    assert any("no code" in w for w in result["warnings"])


def test_unticked_property_is_not_exported_by_properties_and_values(tmp_path):
    values = [_v("v1", "p1", "A"), _v("v2", "p2", "B")]
    result, db = _pv_run(
        tmp_path, [_a("p1", "One", values=values[:1]), _a("p2", "Two", values=values[1:])],
        pdm_values=values, overrides={"p2": False})
    assert result["ok"], result
    assert [p["com_PropName"] for p in db.data["properties"]] == ["One"]
    assert [v["com_PropValueFrom"] for v in db.data["values"]] == ["A"]


def test_existing_property_with_too_few_digits_blocks_instead_of_being_altered(tmp_path):
    values = [_v("v1", "p1", "ABC")]
    existing = [{"com_PropertyID": 7, "com_ClassID": 20, "com_PropName": "Colour", "com_PropDigits": 1}]
    result, db = _pv_run(tmp_path, [_a("p1", "Colour", values=values)], pdm_values=values,
                         existing_properties=existing)
    assert result["ok"] is False and "never alters existing" in result["error"]
    assert db.batches == []


def test_existing_valueless_configuration_property_with_values_in_mdb_is_not_blocked(tmp_path):
    existing = [{"com_PropertyID": 7, "com_ClassID": 20, "com_PropName": "Type", "com_PropDigits": 1}]
    existing_values = [{"com_ValueID": 1, "com_PropertyID": 7, "com_PropValueFrom": "A"}]
    codeless = _v("v0", "p1", "")
    result, db = _pv_run(tmp_path, [_a("p1", "Type", values=[codeless])], pdm_values=[codeless],
                         existing_properties=existing, existing_values=existing_values)
    assert result["ok"], result


# -- Class Creation integration ---------------------------------------------------------------------------

def test_class_creation_blocks_a_class_name_that_is_not_an_ofml_identifier(monkeypatch, tmp_path):
    import services.class_creation_mdb_export_service as module
    from test_class_creation_mdb_export_service import _fixture

    snapshot, session, context, db, _classes_unused = _fixture(tmp_path)
    bad = SimpleNamespace(id="c9", name="BASE._ATTRIBUTE", properties=[SimpleNamespace(property_id="p1")])
    monkeypatch.setattr(module, "classes_for_article", lambda *_a, **_k: [bad])
    result = ClassCreationMdbExportService(context).export_to_session(snapshot, session, {"a1"})
    assert result["ok"] is False
    assert "BASE._ATTRIBUTE" in result["error"] and "OFML identifier" in result["error"]
    assert db.batches == []


def test_class_creation_new_rows_do_not_inherit_a_prototype_status(tmp_path):
    from test_class_creation_mdb_export_service import _fixture

    snapshot, session, context, db, _classes_unused = _fixture(tmp_path)
    session.prototypes["tCOMd_Class"] = {"com_StatusInfoID": 2}
    session.prototypes["tCOMd_ArticleClass"] = {"com_StatusInfoID": 2}
    result = ClassCreationMdbExportService(context).export_to_session(snapshot, session, {"a1"})
    assert result["ok"], result
    assert db.data["classes"] and all(r["com_StatusInfoID"] is None for r in db.data["classes"])
    assert db.data["article_classes"] and all(r["com_StatusInfoID"] is None for r in db.data["article_classes"])
