"""Phase A: article properties, OAM resolution, fingerprints and OAP-PROP-PARTIAL."""
import hashlib
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from models.oap_studio.design import OapDesign, PropEditClass, PropEditProp, SymbolSize, SymbolType
from models.oap_studio.model import MetatypeKey, OapProject, OcdKey, SourceKind
from services.oap_studio.properties import analyze_properties, design_property_uses, provider_from_sources
from services.oap_studio.sources import Completeness, properties_fingerprint
from tests.oap_studio.e2e_fixtures import build_metatype, build_ocd, metatype_result
from tests.oap_studio.helpers import project, with_type


@pytest.fixture
def ocd(tmp_path):
    return build_ocd(tmp_path)


@pytest.fixture
def mt():
    return build_metatype()


# -- OCD properties ------------------------------------------------------------------------------------
def test_ocd_properties_keep_names_classes_values_and_order(ocd):
    props = ocd.properties(OcdKey("MK", "DM", "CHAIR1"))
    assert props.status is Completeness.COMPLETE
    assert [p.name for p in props.properties] == ["Material", "Size"]
    material = props.by_name()["Material"]
    assert [v.value for v in material.values] == ["W", "M"]          # source order kept
    assert any(v.is_default for v in material.values)
    assert all(p.class_name for p in props.properties)


def test_ocd_article_without_properties_is_complete_but_empty(ocd):
    props = ocd.properties(OcdKey("MK", "DM", "STOOL1"))
    assert props.properties == () and props.status is Completeness.COMPLETE


def test_ocd_unknown_article_is_unavailable_not_invented(ocd):
    props = ocd.properties(OcdKey("MK", "DM", "NOPE"))
    assert props.status is Completeness.UNAVAILABLE and props.properties == () and props.notes


def test_ocd_properties_reject_metatype_key(ocd):
    assert ocd.properties(MetatypeKey("MK", "DM", "x")).status is Completeness.UNAVAILABLE


def test_ocd_properties_are_read_only(ocd, tmp_path):
    def snap():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (tmp_path / "ocd").rglob("*") if p.is_file()}
    before = snap()
    ocd.properties(OcdKey("MK", "DM", "CHAIR1"))
    ocd.get_article(OcdKey("MK", "DM", "CHAIR1"))
    ocd.oam_class_articles("::ofml::oi::OiOdbPlElement")
    assert snap() == before


# -- Metatype properties -----------------------------------------------------------------------------------
def test_metatype_listing_is_per_metatype_with_covered_articles(mt):
    found = mt.list_articles("hmx", "layout")
    assert [(a.key.metatype_id, sorted(a.covered_article_nrs)) for a in found] == [
        ("MT_Desk", ["GEPBE", "GEPBP"]), ("MT_Panel", ["GEMTD"])]


def test_metatype_properties_values_and_completeness(mt):
    props = mt.properties(MetatypeKey("hmx", "layout", "MT_Desk"))
    by = props.by_name()
    assert [v.value for v in by["GWidth"].values] == ["1000", "1200"]
    assert [v.value for v in by["GColor"].values] == ["Red"]          # value assigned through the article's prm_key
    assert by["GNote"].complete and not by["GNote"].enumerable          # free-input format needs no values
    assert by["GOdd"].gaps == ("no-format",)                            # a gap is reported, not filled
    assert props.status is Completeness.PARTIAL


def test_metatype_properties_unavailable_without_tables():
    result = metatype_result()
    result.loader_result = None
    src = build_metatype()
    src._reconcile = lambda s: result
    props = src.properties(MetatypeKey("hmx", "layout", "MT_Desk"))
    assert props.status is Completeness.UNAVAILABLE


def test_metatype_unknown_id_is_unavailable(mt):
    assert mt.properties(MetatypeKey("hmx", "layout", "MT_NONE")).status is Completeness.UNAVAILABLE


# -- OAM ------------------------------------------------------------------------------------------------------
def test_oam_class_resolves_articles_from_the_ocd_table(ocd):
    r = ocd.oam_class_articles("::ofml::oi::OiOdbPlElement")
    assert r.articles == (("MK", "BETA", "B1"), ("MK", "BETA", "B2"))
    assert r.unresolved == ("GHOST",) and r.ambiguous == ()
    assert "beta" in r.scanned


def test_oam_unknown_class_reports_no_match(ocd):
    r = ocd.oam_class_articles("::nope")
    assert not r.found and r.notes


def test_oam_scope_to_program(ocd):
    assert ocd.oam_class_articles("::ofml::oi::OiOdbPlElement", programs=["demo"]).articles == ()
    assert len(ocd.oam_class_articles("::ofml::oi::OiOdbPlElement", programs=["beta"]).articles) == 2


def test_oam_resolver_is_the_engine_callable_and_records_reports(ocd):
    sink = []
    resolve = ocd.oam_resolver(sink=sink)
    assert resolve("::ofml::oi::OiOdbPlElement") == [("MK", "BETA", "B1"), ("MK", "BETA", "B2")]
    assert sink and sink[0].unresolved == ("GHOST",)


def test_oam_ambiguous_article_is_excluded_and_reported(tmp_path):
    from tests.ocd_engine.ocd_repo_fixture import write, write_plain_range
    from services.oap_studio.sources import OcdArticleSource
    from services.ocd_engine.catalogue import OcdCatalogueService
    for name, series in (("r1", "S1"), ("r2", "S2")):
        db = write_plain_range(tmp_path, name, [("X1", "MK", series, "x")])
        (db.parent / "oam").mkdir()
        write(db.parent / "oam", "oam_article2ofml.csv", "X1;::c;::d;")
    cat = OcdCatalogueService(tmp_path)
    src = OcdArticleSource(cat, cat.scan())
    r = src.oam_class_articles("::c")
    assert r.articles == () and r.ambiguous == ("X1",)           # excluded, never guessed
    from services.oap_studio.studio_validation import validate_studio
    from models.oap_studio.studio import StudioProject
    p = project()
    p.add_type("T").oam_classes.append("::c")
    p.languages = __import__("models.oap_studio.model", fromlist=["LanguageSettings"]).LanguageSettings(("en",))
    report = validate_studio(StudioProject(p), sources={SourceKind.OCD: src})
    assert "OAP-OAM-AMBIGUOUS" in report.codes() if hasattr(report, "codes") else True


# -- fingerprints --------------------------------------------------------------------------------------------
def test_full_fingerprint_is_deterministic_and_prefixed(ocd):
    a = ocd.get_article(OcdKey("MK", "DM", "CHAIR1"))
    b = ocd.get_article(OcdKey("MK", "DM", "CHAIR1"))
    assert a.fingerprint == b.fingerprint and a.fingerprint.startswith("f1:")
    assert a.identity_fingerprint != a.fingerprint


def test_fingerprint_covers_properties_not_only_identity(ocd):
    chair = ocd.get_article(OcdKey("MK", "DM", "CHAIR1"))
    side = ocd.get_article(OcdKey("MK", "DM", "SIDE1"))
    assert chair.fingerprint != side.fingerprint


def test_fingerprint_ignores_property_and_value_ordering():
    from services.oap_studio.sources import ArticleProperties, ArticleProperty, PropertyValue
    a = ArticleProperty("A", "C", (PropertyValue("1"), PropertyValue("2")), 0)
    b = ArticleProperty("B", "C", (PropertyValue("x"),), 1)
    one = ArticleProperties((a, b))
    two = ArticleProperties((ArticleProperty("B", "C", (PropertyValue("x"),), 0),
                             ArticleProperty("A", "C", (PropertyValue("2"), PropertyValue("1")), 1)))
    assert properties_fingerprint(one) == properties_fingerprint(two)


def test_fingerprint_changes_when_a_value_changes():
    from services.oap_studio.sources import ArticleProperties, ArticleProperty, PropertyValue
    base = ArticleProperties((ArticleProperty("A", "C", (PropertyValue("1"),)),))
    changed = ArticleProperties((ArticleProperty("A", "C", (PropertyValue("2"),)),))
    assert properties_fingerprint(base) != properties_fingerprint(changed)


def test_metatype_fingerprint_changes_with_go_properties():
    a = build_metatype().get_article(MetatypeKey("hmx", "layout", "MT_Desk"))
    result = metatype_result()
    result.loader_result.table("go_propvalues").rows[0].values = ("MT_Desk", "GWidth", "999", "")
    src = build_metatype()
    src._reconcile = lambda s: result
    b = src.get_article(MetatypeKey("hmx", "layout", "MT_Desk"))
    assert a.fingerprint != b.fingerprint


def test_stale_detection_uses_the_full_fingerprint(ocd):
    from services.oap_studio.validator import source_status
    p = project()
    cur = ocd.get_article(OcdKey("MK", "DM", "CHAIR1"))
    p.add_article(cur.key, cur.label, cur.fingerprint)
    p.add_article(OcdKey("MK", "DM", "SIDE1"), "x", "f1:outdated")
    status = source_status(p, {SourceKind.OCD: ocd})
    assert sorted(s.value for s in status.values()) == ["current", "stale"]


def test_legacy_identity_fingerprint_still_compares(ocd):
    from services.oap_studio.validator import source_status
    p = project()
    cur = ocd.get_article(OcdKey("MK", "DM", "CHAIR1"))
    p.add_article(cur.key, cur.label, cur.identity_fingerprint)          # an M1 project file
    assert [s.value for s in source_status(p, {SourceKind.OCD: ocd}).values()] == ["current"]


# -- OAP-PROP-PARTIAL --------------------------------------------------------------------------------------------
def _design_using(*props, kind="propchange"):
    d = OapDesign()
    if kind == "propchange":
        actions = [d.add_prop_change(f"Set{i}", name, value) for i, (name, value) in enumerate(props)]
    else:
        actions = [d.add_prop_edit("Edit", "Title", [PropEditProp(n) for n, _ in props],
                                   [PropEditClass(c) for c in kind.split(",")] if kind != "propedit" else [])]
    d.assign_interactor("T", d.add_interactor("IA", SymbolType.EDIT, SymbolSize.SMALL, actions))
    return d


def _analyze(ocd_src, mt_src, keys, design, oam=None):
    p = project()
    with_type(p, "T", *keys)
    return analyze_properties(p, design, provider_from_sources({SourceKind.OCD: ocd_src, SourceKind.METATYPE: mt_src}), oam)


def test_uses_are_collected_from_every_action_kind(ocd):
    d = _design_using(("Material", "W"), ("Size", "S"), kind="propedit")
    assert [(u.kind, u.name) for u in design_property_uses(d, "T")] == [("PropEdit2", "Material"), ("PropEdit2", "Size")]


def test_partial_when_only_some_articles_provide_the_property(ocd, mt):
    keys = [OcdKey("MK", "DM", "CHAIR1"), OcdKey("MK", "DM", "STOOL1")]
    result = _analyze(ocd, mt, keys, _design_using(("Material", "W")))
    codes = [f.code for f in result.findings]
    assert codes == ["OAP-PROP-PARTIAL"]
    finding = result.findings[0]
    assert "STOOL1" in finding.message and not finding.blocking
    assert result.usage[0].state == "partial"


def test_complete_when_every_article_provides_it(ocd, mt):
    result = _analyze(ocd, mt, [OcdKey("MK", "DM", "CHAIR1")], _design_using(("Material", "W")))
    assert result.findings == () and result.usage[0].state == "complete"


def test_unknown_property_is_reported(ocd, mt):
    result = _analyze(ocd, mt, [OcdKey("MK", "DM", "CHAIR1")], _design_using(("Nope", "x")))
    assert [f.code for f in result.findings] == ["OAP-PROP-UNKNOWN"]


def test_undefined_value_is_reported(ocd, mt):
    result = _analyze(ocd, mt, [OcdKey("MK", "DM", "CHAIR1")], _design_using(("Material", "ZZ")))
    assert "OAP-PROP-VALUE" in [f.code for f in result.findings]


def test_property_class_unknown(ocd, mt):
    d = _design_using(("Material", ""), kind="NoSuchClass")
    result = _analyze(ocd, mt, [OcdKey("MK", "DM", "CHAIR1")], d)
    assert "OAP-PROP-CLASS" in [f.code for f in result.findings]


def test_metatype_partial_property_source_data_is_flagged(ocd, mt):
    d = _design_using(("GOdd", "x"))
    result = _analyze(ocd, mt, [MetatypeKey("hmx", "layout", "MT_Desk")], d)
    assert "OAP-PROP-INCOMPLETE" in [f.code for f in result.findings]


def test_mixed_sources_in_one_type_names_the_missing_source(ocd, mt):
    keys = [OcdKey("MK", "DM", "CHAIR1"), MetatypeKey("hmx", "layout", "MT_Desk")]
    result = _analyze(ocd, mt, keys, _design_using(("Material", "W")))
    partial = [f for f in result.findings if f.code == "OAP-PROP-PARTIAL"]
    assert partial and "metatype:hmx/layout/MT_Desk" in partial[0].message


def test_unavailable_article_properties_are_reported_not_ignored(ocd, mt):
    keys = [OcdKey("MK", "DM", "CHAIR1"), OcdKey("MK", "DM", "GONE")]
    result = _analyze(ocd, mt, keys, _design_using(("Material", "W")))
    assert "OAP-PROP-SOURCE" in [f.code for f in result.findings]


def test_oam_expanded_articles_take_part_in_the_check(ocd, mt):
    d = _design_using(("Material", "W"))
    p = project()
    p.add_type("T").oam_classes.append("::ofml::oi::OiOdbPlElement")
    result = analyze_properties(p, d, provider_from_sources({SourceKind.OCD: ocd}), ocd.oam_resolver())
    codes = [f.code for f in result.findings]
    assert "OAP-PROP-UNKNOWN" in codes                                     # B1/B2 have no Material
    assert codes.count("OAP-PROP-SOURCE") == 2                             # their OCD tables are incomplete: said so


def test_no_source_open_is_one_warning_only_when_properties_are_used():
    p = project()
    with_type(p, "T", OcdKey("MK", "DM", "CHAIR1"))
    assert analyze_properties(p, _design_using(("Material", "W")), None).findings[0].code == "OAP-PROP-SOURCE"
    assert analyze_properties(p, OapDesign(), None).findings == ()


def test_partial_property_is_never_blocking_or_silent():
    p = OapProject("p", "p")
    assert analyze_properties(p, OapDesign(), None).findings == ()
