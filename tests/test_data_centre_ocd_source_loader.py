from pathlib import Path

from core.config import AppConfig
from data_centre.domains.text_master.models import TextCategory
from data_centre.domains.text_master.ocd_repository_loader import (
    OcdRepositorySeries,
    OcdRepositoryTextSourceLoader,
)


def _write(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(";".join(row) for row in rows) + "\n", encoding="latin-1")


def _descriptor(db: Path):
    fields = ("textnr", "language", "line_nr", "line_fmt", "text")
    lines = [
        "table\t1\tocd_propertytext.csv",
        "fields\t5",
    ]
    lines.extend(f"field\t{i}\t{name}\tchar\t80\tdelim ;" for i, name in enumerate(fields))
    lines.extend(["table\t2\tocd_propvaluetext.csv", "fields\t5"])
    lines.extend(f"field\t{i}\t{name}\tchar\t80\tdelim ;" for i, name in enumerate(fields))
    lines.extend(["table\t3\tocd_propclasstext.csv", "fields\t5"])
    lines.extend(f"field\t{i}\t{name}\tchar\t80\tdelim ;" for i, name in enumerate(fields))
    (db / "pdata.ocd_text.inp_descr").write_text("\n".join(lines) + "\n", encoding="latin-1")


def _repository(tmp_path):
    db = tmp_path / "range" / "ANY" / "1" / "db"
    db.mkdir(parents=True)
    _descriptor(db)

    _write(db / "ocd_article.csv", [
        ["A1", "1", "HM", "AERON", "S1", "", "", "0", "0", "1", "SC"],
        ["A2", "1", "HM", "OTHER", "S2", "", "", "0", "0", "1", "SC"],
    ])
    _write(db / "ocd_propertyclass.csv", [
        ["A1", "1", "CLASS_A", "C1", "0"],
        ["A1", "2", "CLASS_C", "C3", "0"],
        ["A1", "3", "CLASS_MISC", "C4", "0"],
        ["A1", "4", "CLASS_FINISH", "C5", "0"],
        ["A1", "5", "CLASS_SHORT", "C6", "0"],
        ["A1", "6", "CLASS_LONG", "C7", "0"],
        ["A1", "7", "CLASS_VENDOR", "C8", "0"],
        ["A2", "1", "CLASS_B", "C2", "0"],
    ])
    _write(db / "ocd_property.csv", [
        ["CLASS_A", "WIDTH", "1", "P1", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_C", "FRAME", "1", "P3", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_MISC", "TRIM", "1", "P4", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_FINISH", "UPHOLSTERY", "1", "P5", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_SHORT", "SHORT_LABEL", "1", "P6", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_LONG", "LONG_DESCRIPTION", "1", "P7", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_B", "HEIGHT", "1", "P2", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
    ])
    _write(db / "ocd_propertyvalue.csv", [
        ["CLASS_A", "WIDTH", "1", "V1", "", "1", "0", "EQ", "W", "", "", "0", "20200101", "99991231"],
        ["CLASS_C", "FRAME", "1", "V3", "", "1", "0", "EQ", "F", "", "", "0", "20200101", "99991231"],
        ["CLASS_MISC", "TRIM", "1", "V4", "", "1", "0", "EQ", "T", "", "", "0", "20200101", "99991231"],
        ["CLASS_FINISH", "UPHOLSTERY", "1", "V5", "", "1", "0", "EQ", "L", "", "", "0", "20200101", "99991231"],
        ["CLASS_SHORT", "SHORT_LABEL", "1", "V6", "", "1", "0", "EQ", "S", "", "", "0", "20200101", "99991231"],
        ["CLASS_LONG", "LONG_DESCRIPTION", "1", "V7", "", "1", "0", "EQ", "D", "", "", "0", "20200101", "99991231"],
        ["CLASS_B", "HEIGHT", "1", "V2", "", "1", "0", "EQ", "H", "", "", "0", "20200101", "99991231"],
    ])
    _write(db / "ocd_propclasstext.csv", [
        ["C1", "en", "1", "", "Features"],
        ["C2", "en", "1", "", "Finishes"],
        ["C3", "en", "1", "", "Option"],
        ["C4", "en", "1", "", "Miscellaneous"],
        ["C5", "en", "1", "", "Finishes"],
        ["C6", "en", "1", "", "Short Text"],
        ["C7", "en", "1", "", "Long Text"],
        ["C8", "en", "1", "", "Custom control"],
    ])
    _write(db / "ocd_propertytext.csv", [
        ["P1", "en", "2", "", "Width"],
        ["P1", "en", "1", "", "Overall"],
        ["P1", "de", "1", "", "Breite"],
        ["P2", "de", "1", "", "Höhe"],
        ["P3", "en", "1", "", "Frame"],
        ["P4", "en", "1", "", "Polished Trim"],
        ["P5", "en", "1", "", "Upholstery Finish"],
        ["P6", "en", "1", "", "Short label"],
        ["P7", "en", "1", "", "Long description"],
        ["ORPHAN", "en", "1", "", "Unused text"],
    ])
    _write(db / "ocd_propvaluetext.csv", [
        ["V1", "en", "1", "", "Wide"],
        ["V2", "en", "1", "", "Tall"],
        ["V3", "en", "1", "", "Graphite"],
        ["V4", "en", "1", "", "Polished"],
        ["V5", "en", "1", "", "Leather"],
        ["V6", "en", "1", "", "Short value"],
        ["V7", "en", "1", "", "Long value"],
    ])
    return db


def test_ocd_loader_extracts_referenced_english_property_text_for_selected_series(tmp_path):
    db = _repository(tmp_path)
    loader = OcdRepositoryTextSourceLoader(AppConfig())
    series = OcdRepositorySeries(
        series_id="HM:range:AERON",
        series_name="AERON",
        manufacturer="HM",
        program="range",
        db_dir=db,
        article_count=1,
    )

    records = loader._records_for_series(series)

    by_category = {category: [] for category in TextCategory}
    for record in records:
        by_category[record.category].append(record.source_text)

    assert by_category[TextCategory.PROPERTY_NAME] == ["Overall Width"]
    assert by_category[TextCategory.PROPERTY_VALUE] == ["Wide"]
    assert by_category[TextCategory.OPTION_NAME] == ["Frame", "Upholstery Finish"]
    assert by_category[TextCategory.OPTION_VALUE] == ["Graphite", "Leather"]
    assert all(record.series_id == "HM:range:AERON" for record in records)
    assert {record.source_entity_id for record in records} == {
        "property_name:P1", "option_name:P3", "option_name:P5",
        "property_value:V1", "option_value:V3", "option_value:V5",
    }
    assert {record.source_system for record in records} == {"OCD"}


def test_ocd_loader_discovers_series_from_configured_repository_workspace(tmp_path):
    _repository(tmp_path)
    config = AppConfig(hm_repository_workspace=str(tmp_path), knoll_repository_workspace="")

    groups = OcdRepositoryTextSourceLoader(config).list_series()

    assert [(group.series_name, group.article_count) for group in groups] == [
        ("AERON", 1),
        ("OTHER", 1),
    ]
    assert all(group.program == "range" for group in groups)
    assert all(group.manufacturer == "HM" for group in groups)


def test_ocd_loader_preserves_article_class_property_lineage_and_class_coverage(tmp_path):
    db = _repository(tmp_path)
    loader = OcdRepositoryTextSourceLoader(AppConfig())
    series = OcdRepositorySeries(
        series_id="HM:range:AERON", series_name="AERON",
        manufacturer="HM", program="range", db_dir=db, article_count=1,
    )

    loaded = loader.load_records([series])

    assert not loaded.issues
    assert loaded.classifications
    by_class = {item.class_id: item for item in loaded.classifications}
    assert by_class["CLASS_A"].category == "Attribute"
    assert by_class["CLASS_FINISH"].category == "Option"
    assert by_class["CLASS_SHORT"].category == "Excluded"
    assert by_class["CLASS_LONG"].category == "Excluded"
    assert by_class["CLASS_MISC"].category == "Excluded"
    assert by_class["CLASS_VENDOR"].category == "Unclassified"
    width = next(
        item for item in loaded.records
        if item.category is TextCategory.PROPERTY_NAME
    )
    assert width.source_context["references"] == [{
        "program": "range", "article_nr": "A1",
        "prop_class": "CLASS_A", "property_id": "WIDTH", "textnr": "P1",
    }]
    assert len(loaded.raw_records) == 2
    raw_by_property = {raw.property_id: raw for raw in loaded.raw_records}
    assert set(raw_by_property) == {"FRAME", "UPHOLSTERY"}

    frame = raw_by_property["FRAME"]
    assert frame.manufacturer == "HM"
    assert frame.program == "range"
    assert frame.series_id == "HM:range:AERON"
    assert frame.article_nr == "A1"
    assert frame.property_class_id == "CLASS_C"
    assert frame.property_text_id == "P3"
    assert frame.property_name == "Frame"
    assert frame.option_value_text_id == "V3"
    assert frame.option_value == "Graphite"
    assert frame.source_path == str(db.resolve())

    upholstery = raw_by_property["UPHOLSTERY"]
    assert upholstery.property_class_id == "CLASS_FINISH"
    assert upholstery.property_text_id == "P5"
    assert upholstery.property_name == "Upholstery Finish"
    assert upholstery.option_value_text_id == "V5"
    assert upholstery.option_value == "Leather"


def test_ocd_loader_applies_manufacturer_program_scoped_class_override(tmp_path):
    db = _repository(tmp_path)
    loader = OcdRepositoryTextSourceLoader(
        AppConfig(),
        class_overrides={("HM", "range", "CLASS_A"): "Option"},
    )
    series = OcdRepositorySeries(
        series_id="HM:range:AERON", series_name="AERON",
        manufacturer="HM", program="range", db_dir=db, article_count=1,
    )

    loaded = loader.load_records([series])
    records = loaded.records

    assert any(
        item.category is TextCategory.OPTION_NAME and item.source_text == "Overall Width"
        for item in records
    )
    assert not any(
        item.category is TextCategory.PROPERTY_NAME and item.source_text == "Overall Width"
        for item in records
    )
    override_report = next(
        item for item in loaded.classifications if item.class_id == "CLASS_A"
    )
    assert override_report.is_overridden is True


def test_finish_tokens_take_precedence_over_attribute_name_suffix_but_not_conflicting_descriptions():
    from data_centre.domains.text_master.ocd_repository_loader import _class_category

    assert _class_category("CUSTOM_ATTRIBUTE_FINISH", []) == "Option"
    assert _class_category("CUSTOM_FINISH", ["Finishes"]) == "Option"
    assert _class_category("CUSTOM_FINISH", ["Features"]) == "Unclassified"
    assert _class_category("CUSTOM_FINISH", ["Miscellaneous"]) == "Unclassified"


def test_shared_text_id_used_by_attribute_and_option_keeps_separate_occurrence_identity(tmp_path):
    db = _repository(tmp_path)
    with (db / "ocd_propertyclass.csv").open("a", encoding="latin-1") as handle:
        handle.write("A1;8;CLASS_SHARED_OPTION;C9;0\n")
    with (db / "ocd_property.csv").open("a", encoding="latin-1") as handle:
        handle.write("CLASS_SHARED_OPTION;SHARED;1;P1;;1;0;0;1;0;0;0;C;;\n")
    with (db / "ocd_propclasstext.csv").open("a", encoding="latin-1") as handle:
        handle.write("C9;en;1;;Option\n")

    loader = OcdRepositoryTextSourceLoader(AppConfig())
    series = OcdRepositorySeries(
        series_id="HM:range:AERON", series_name="AERON",
        manufacturer="HM", program="range", db_dir=db, article_count=1,
    )
    records = loader._records_for_series(series)
    attribute = next(
        item for item in records
        if item.source_entity_id == "property_name:P1"
    )
    option = next(
        item for item in records
        if item.source_entity_id == "option_name:P1"
    )

    assert attribute.source_text == option.source_text == "Overall Width"
    assert {ref["prop_class"] for ref in attribute.source_context["references"]} == {"CLASS_A"}
    assert {ref["prop_class"] for ref in option.source_context["references"]} == {"CLASS_SHARED_OPTION"}


def test_missing_required_ocd_text_table_is_reported_as_incomplete_series(tmp_path):
    db = _repository(tmp_path)
    (db / "ocd_propvaluetext.csv").unlink()
    loader = OcdRepositoryTextSourceLoader(AppConfig())
    series = OcdRepositorySeries(
        series_id="HM:range:AERON", series_name="AERON",
        manufacturer="HM", program="range", db_dir=db, article_count=1,
    )

    loaded = loader.load_records([series])

    assert loaded.records == ()
    assert len(loaded.issues) == 1
    assert "propvaluetext" in loaded.issues[0].message


def test_missing_optional_class_description_table_allows_standard_rules_but_disables_removal_reconciliation(tmp_path):
    db = _repository(tmp_path)
    (db / "ocd_propclasstext.csv").unlink()
    loader = OcdRepositoryTextSourceLoader(AppConfig())
    series = OcdRepositorySeries(
        series_id="HM:range:AERON", series_name="AERON",
        manufacturer="HM", program="range", db_dir=db, article_count=1,
    )

    loaded = loader.load_records([series])

    assert not loaded.issues
    assert loaded.classification_data_complete is False
    assert any(item.source_text == "Upholstery Finish" for item in loaded.records)
