import json

import pytest

from models.oap_studio.model import AliasEntry, LanguageSettings, SourceKind, VarCodeType
from services.oap_studio import store
from services.oap_studio.store import ProjectFormatError
from tests.oap_studio.helpers import mt, ocd, project, with_type


def build(kind):
    p = project(description="d")
    p.languages = LanguageSettings(("en", "de"), "Full")
    if kind in ("ocd", "mixed"):
        with_type(p, "T1", ocd("W1"), var=VarCodeType.PVC, variant="01")
    if kind in ("mt", "mixed"):
        with_type(p, "T2", mt("MT_A"))
    if kind == "mixed":
        p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio", "n"))
        o, m = list(p.articles)
        p.resolve_overlap(o, m, SourceKind.OCD)
    return p


@pytest.mark.parametrize("kind", ["ocd", "mt", "mixed"])
def test_round_trip_through_file(tmp_path, kind):
    p = build(kind)
    store.save(p, tmp_path / "p.json")
    assert store.load(tmp_path / "p.json") == p


def test_round_trip_dict_is_stable():
    p = build("mixed")
    assert store.to_dict(store.from_dict(store.to_dict(p))) == store.to_dict(p)


def test_empty_project_round_trip(tmp_path):
    store.save(project(), tmp_path / "e.json")
    assert store.load(tmp_path / "e.json") == project()


def test_source_identity_survives_round_trip(tmp_path):
    p = build("mixed")
    store.save(p, tmp_path / "p.json")
    loaded = store.load(tmp_path / "p.json")
    assert {a.source for a in loaded.articles.values()} == {SourceKind.OCD, SourceKind.METATYPE}
    assert [a.key for a in loaded.articles_of(SourceKind.OCD)] == [ocd("W1")]


def test_unicode_preserved(tmp_path):
    p = project(name="Größe")
    store.save(p, tmp_path / "u.json")
    assert store.load(tmp_path / "u.json").name == "Größe"


def test_unknown_top_level_field_rejected():
    data = store.to_dict(project())
    data["surprise"] = 1
    with pytest.raises(ProjectFormatError, match="surprise"):
        store.from_dict(data)


def test_unknown_nested_field_rejected():
    data = store.to_dict(build("ocd"))
    data["types"][0]["bindings"][0]["extra"] = 1
    with pytest.raises(ProjectFormatError):
        store.from_dict(data)


def test_unsupported_schema_version_rejected():
    data = store.to_dict(project())
    data["schema_version"] = 99
    with pytest.raises(ProjectFormatError, match="schema_version"):
        store.from_dict(data)


def test_tampered_uid_rejected():
    data = store.to_dict(build("ocd"))
    data["articles"][0]["uid"] = "ocd-0000000000000000"
    with pytest.raises(ProjectFormatError, match="uid"):
        store.from_dict(data)


def test_duplicate_article_in_file_rejected():
    data = store.to_dict(build("ocd"))
    data["articles"].append(dict(data["articles"][0]))
    with pytest.raises(ProjectFormatError, match="OAP-ART-DUP"):
        store.from_dict(data)


def test_invalid_json_and_missing_fields(tmp_path):
    bad = tmp_path / "b.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(ProjectFormatError):
        store.load(bad)
    with pytest.raises(ProjectFormatError):
        store.from_dict({"schema_version": 1})
    with pytest.raises(ProjectFormatError):
        store.from_dict([])


def test_save_is_atomic_and_leaves_no_temp_files(tmp_path):
    target = tmp_path / "p.json"
    store.save(build("ocd"), target)
    store.save(build("mixed"), target)
    assert [f.name for f in tmp_path.iterdir()] == ["p.json"]


def test_failed_save_keeps_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "p.json"
    store.save(build("ocd"), target)
    before = target.read_text(encoding="utf-8")
    monkeypatch.setattr(store.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        store.save(build("mixed"), target)
    assert target.read_text(encoding="utf-8") == before
    assert [f.name for f in tmp_path.iterdir()] == ["p.json"]


def test_file_is_deterministic_json(tmp_path):
    store.save(build("mixed"), tmp_path / "a.json")
    store.save(build("mixed"), tmp_path / "b.json")
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()
    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))["schema_version"] == 1


def test_no_derived_data_stored():
    text = json.dumps(store.to_dict(build("mixed")))
    assert "OAP_" not in text
