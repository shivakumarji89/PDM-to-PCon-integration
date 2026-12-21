"""Regression: the OAP Metatype id is go_articles.id (e.g. MT_Desk), never an article number (audit of M3 correction)."""
from __future__ import annotations

from pathlib import Path

import pytest

from models.oap_studio.model import SourceKind
from tests.oap_studio.e2e_fixtures import make_session, pick, project_with_design

ARTICLE_NRS = ("GEPBP", "GEPBE", "GEMTD")


@pytest.fixture
def session(tmp_path):
    return project_with_design(make_session(tmp_path), tmp_path)


def pkg(s) -> Path:
    return Path(s.studio.settings.destination) / s.studio.package_name


def test_source_discovery_lists_metatype_ids_not_article_numbers(tmp_path):
    s = make_session(tmp_path)
    found = s.hub.metatype.list_articles("hmx", "layout")
    assert sorted(a.key.metatype_id for a in found) == ["MT_Desk", "MT_Panel"]       # padding trimmed
    assert all(a.key.metatype_id not in ARTICLE_NRS for a in found)
    desk = next(a for a in found if a.key.metatype_id == "MT_Desk")
    assert desk.covered_article_nrs == frozenset({"GEPBP", "GEPBE"})                 # many articles -> one metatype


def test_identity_survives_persistence_and_reload(session, tmp_path):
    uid = next(u for u, a in session.studio.project.articles.items() if a.source is SourceKind.METATYPE)
    session.save()
    reopened = make_session(tmp_path / 'again', ocd=False)
    reopened.open(session.path)
    art = reopened.studio.project.articles[uid]
    assert art.key.metatype_id == "MT_Desk" and art.source_id == "MT_Desk"
    assert art.covered_article_nrs == frozenset({"GEPBP", "GEPBE"})
    assert "GEPBP" not in art.uid.value and not any(n in art.uid.value for n in ARTICLE_NRS)


def test_tables_reference_metatype_id_only(session):
    report = session.generate()
    assert report.success, report.message
    m2t = (pkg(session) / "oap_metatype2type.csv").read_text(encoding="utf-8")
    assert "hmx;layout;MT_Desk;None;;OAP_T_Desk" in m2t
    assert not any(n in m2t for n in ARTICLE_NRS)
    a2t = (pkg(session) / "oap_article2type.csv").read_text(encoding="utf-8")
    assert "MT_Desk" not in a2t and not any(n in a2t for n in ARTICLE_NRS)           # metatypes never leak into Article2Type
    assert ("metatype", "hmx", "layout", "MT_Desk") in report.articles


def test_generation_after_reload_is_identical(session, tmp_path):
    first = session.generate()
    session.save()
    again = make_session(tmp_path / 'again', ocd=False)
    again.open(session.path)
    again.hub.metatype = session.hub.metatype
    again.hub.ocd = session.hub.ocd
    second = again.generate(overwrite=True)
    assert first.success and second.success and first.input_fingerprint == second.input_fingerprint


def test_two_metatype_articles_get_two_rows(tmp_path):
    s = make_session(tmp_path)
    s.new_project("P", "mk", "demo", ("en",))
    ids = [pick(s.hub.metatype, "hmx", "layout", m) for m in ("MT_Desk", "MT_Panel")]
    added, _ = s.add_articles(ids)
    assert len(added) == 2
    s.add_type("T_A")
    for uid in added:
        s.assign("T_A", uid)
    from services.oap_studio.oap_tables import engine  # noqa: F401  (engine import proves no UI dependency)
    assert {s.studio.project.articles[u].source_id for u in added} == {"MT_Desk", "MT_Panel"}


def test_metatype_article_reuses_one_existing_type_with_matching_suffix(tmp_path):
    s = make_session(tmp_path, ocd=False, metatype=True)
    s.new_project("Existing type")
    s.add_type("T_Desk")
    added, _ = s.add_articles([pick(s.hub.metatype, "hmx", "layout", "MT_Desk")])
    assert [item.name for item in s.studio.project.types] == ["T_Desk"]
    assert [binding.article for binding in s.studio.project.types[0].bindings] == added
    assert "IA_T_DESK_ADD" in s.studio.design.interactors
