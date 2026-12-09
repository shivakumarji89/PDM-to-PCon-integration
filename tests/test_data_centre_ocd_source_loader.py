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
        ["A1", "2", "CLASS_OPT", "C3", "0"],
        ["A1", "3", "CLASS_MISC", "C4", "0"],
        ["A2", "1", "CLASS_B", "C2", "0"],
    ])
    _write(db / "ocd_property.csv", [
        ["CLASS_A", "WIDTH", "1", "P1", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_OPT", "FRAME", "1", "P3", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_MISC", "TRIM", "1", "P4", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
        ["CLASS_B", "HEIGHT", "1", "P2", "", "1", "0", "0", "1", "0", "0", "0", "C", "", ""],
    ])
    _write(db / "ocd_propertyvalue.csv", [
        ["CLASS_A", "WIDTH", "1", "V1", "", "1", "0", "EQ", "W", "", "", "0", "20200101", "99991231"],
        ["CLASS_OPT", "FRAME", "1", "V3", "", "1", "0", "EQ", "F", "", "", "0", "20200101", "99991231"],
        ["CLASS_MISC", "TRIM", "1", "V4", "", "1", "0", "EQ", "T", "", "", "0", "20200101", "99991231"],
        ["CLASS_B", "HEIGHT", "1", "V2", "", "1", "0", "EQ", "H", "", "", "0", "20200101", "99991231"],
    ])
    _write(db / "ocd_propclasstext.csv", [
        ["C1", "en", "1", "", "Features"],
        ["C2", "en", "1", "", "Finishes"],
        ["C3", "en", "1", "", "Option"],
        ["C4", "en", "1", "", "Finishes"],
    ])
    _write(db / "ocd_propertytext.csv", [
        ["P1", "en", "2", "", "Width"],
        ["P1", "en", "1", "", "Overall"],
        ["P1", "de", "1", "", "Breite"],
        ["P2", "de", "1", "", "Höhe"],
        ["P4", "en", "1", "", "Polished Trim"],
        ["ORPHAN", "en", "1", "", "Unused text"],
    ])
    _write(db / "ocd_propvaluetext.csv", [
        ["V1", "en", "1", "", "Wide"],
        ["V2", "en", "1", "", "Tall"],
        ["V3", "en", "1", "", "Graphite"],
        ["V4", "en", "1", "", "Polished"],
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
    assert by_category[TextCategory.OPTION_NAME] == ["Frame"]
    assert by_category[TextCategory.OPTION_VALUE] == ["Graphite"]
    assert all(record.series_id == "HM:range:AERON" for record in records)
    assert {record.source_entity_id for record in records} == {"P1", "P3", "V1", "V3"}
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
