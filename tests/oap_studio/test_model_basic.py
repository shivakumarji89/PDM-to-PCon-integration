import dataclasses

import pytest

from models.oap_studio.model import (ArticleBinding, DuplicateArticleError, MetatypeKey, OapArticle, OcdKey,
                                     SourceKind, VarCodeType, uid_for)
from tests.oap_studio.helpers import mt, ocd, project


def test_project_identity_and_metadata():
    p = project(project_id="abc", name="Layout", description="d")
    assert (p.project_id, p.name, p.description, p.schema_version) == ("abc", "Layout", "d", 1)
    assert p.articles == {} and p.types == [] and not p.is_mixed


def test_add_ocd_article_keeps_source_identity():
    p = project()
    a = p.add_article(ocd("W1"), label="Desk")
    assert a.source is SourceKind.OCD and a.key == ocd("W1") and a.label == "Desk"
    assert (a.manufacturer, a.series, a.source_id) == ("HM", "LS", "W1")


def test_add_metatype_article_keeps_source_identity():
    a = project().add_article(mt("MT_A"))
    assert a.source is SourceKind.METATYPE and a.source_id == "MT_A" and a.manufacturer == "hmx"


def test_namespaces_follow_source():
    p = project()
    assert p.add_article(ocd()).namespace.value == "commercial"
    assert p.add_article(mt()).namespace.value == "ofml"


def test_uid_has_source_prefix():
    assert str(uid_for(ocd())).startswith("ocd-") and str(uid_for(mt())).startswith("mt-")


def test_same_text_in_both_sources_gives_different_uids():
    assert uid_for(OcdKey("a", "b", "c")) != uid_for(MetatypeKey("a", "b", "c"))


def test_duplicate_article_rejected():
    p = project()
    p.add_article(ocd())
    with pytest.raises(DuplicateArticleError):
        p.add_article(ocd())


def test_traceability_fields_do_not_change_identity():
    assert uid_for(OcdKey("HM", "LS", "W1", dataset="a")) == uid_for(OcdKey("HM", "LS", "W1", dataset="b"))
    assert uid_for(MetatypeKey("h", "s", "m", series_dir="x")) == uid_for(MetatypeKey("h", "s", "m", series_dir="y"))


def test_label_is_not_identity():
    p = project()
    a = p.add_article(ocd("W1"), label="One")
    with pytest.raises(DuplicateArticleError):
        p.add_article(ocd("W1"), label="Another")
    assert a.label == "One"


def test_article_is_frozen():
    a = project().add_article(ocd())
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.label = "x"


def test_source_must_match_key_type():
    with pytest.raises(ValueError):
        OapArticle(uid_for(ocd()), SourceKind.METATYPE, ocd())


def test_uid_must_match_key():
    with pytest.raises(ValueError):
        OapArticle(uid_for(ocd("A")), SourceKind.OCD, ocd("B"))


def test_type_creation_and_binding():
    p = project()
    a = p.add_article(ocd())
    p.add_type("SE_Table")
    b = p.bind("SE_Table", a.uid)
    assert b == ArticleBinding(a.uid, VarCodeType.NONE, "")
    assert p.types[0].bindings == [b]


def test_duplicate_type_name_rejected():
    p = project()
    p.add_type("T")
    with pytest.raises(ValueError):
        p.add_type("T")


def test_bind_unknown_type_or_article_rejected():
    p = project()
    a = p.add_article(ocd())
    with pytest.raises(KeyError):
        p.bind("Nope", a.uid)
    p.add_type("T")
    with pytest.raises(KeyError):
        p.bind("T", uid_for(ocd("ZZ")))


def test_articles_of_and_mixed_flag():
    p = project()
    p.add_article(ocd())
    assert not p.is_mixed and p.source_kinds == {SourceKind.OCD}
    p.add_article(mt())
    assert p.is_mixed and len(p.articles_of(SourceKind.METATYPE)) == 1


def test_covered_article_numbers_are_kept():
    a = project().add_article(mt(), covered_article_nrs=["W1", "W2"])
    assert a.covered_article_nrs == frozenset({"W1", "W2"})
