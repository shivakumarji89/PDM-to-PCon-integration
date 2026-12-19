import pytest

from models.oap_studio.model import (AliasEntry, MetatypeKey, OcdKey, Severity, SourceKind, VarCodeType, uid_for)
from services.oap_studio.validator import ProjectValidator
from tests.oap_studio.helpers import mt, ocd, project, with_type

N, E, P = VarCodeType.NONE, VarCodeType.EXPR, VarCodeType.PVC


def run(p):
    return ProjectValidator(p).validate()


def test_clean_ocd_only_project():
    p = project()
    with_type(p, "T", ocd("A"), ocd("B"))
    r = run(p)
    assert r.state == "clean" and r.can_generate and r.findings == ()


def test_clean_metatype_only_project():
    p = project()
    with_type(p, "T", mt("MT_A"))
    assert run(p).state == "clean"


def test_empty_project_is_clean():
    assert run(project()).findings == ()


def test_incomplete_project_ids_warn():
    r = run(project(oap_manufacturer="", oap_series=""))
    assert r.codes() == ["OAP-PROJECT-INCOMPLETE"] * 2 and r.can_generate and r.state == "warnings"


def test_project_manufacturer_illegal_characters():
    r = run(project(oap_manufacturer="h m"))
    f = r.by_code("OAP-ID-CHARS")[0]
    assert f.blocking and f.suggestion == "h_m"


def test_empty_type_warns():
    p = project()
    p.add_type("T")
    r = run(p)
    assert r.codes() == ["OAP-TYPE-EMPTY"] and r.can_generate


def test_type_with_only_oam_class_is_not_empty():
    p = project()
    p.add_type("T").oam_classes.append("::ofml::oi::X")
    assert run(p).codes() == []


def test_type_name_illegal_characters_block():
    p = project()
    with_type(p, "Gr\u00f6\u00dfe", ocd())
    assert "OAP-ID-CHARS" in run(p).codes() and not run(p).can_generate


def test_type_names_case_only_is_error():
    p = project()
    with_type(p, "Table", ocd("A"))
    with_type(p, "TABLE", ocd("B"))
    assert "OAP-ID-CASE" in run(p).codes()


def test_missing_key_part_is_error():
    p = project()
    p.add_article(OcdKey("HM", "", "W1"))
    assert run(p).codes() == ["OAP-ART-NOKEY"]


def test_key_case_only_difference_is_error():
    p = project()
    p.add_article(ocd("abc"))
    p.add_article(ocd("ABC"))
    assert run(p).by_code("OAP-KEY-CASE")


def test_same_text_across_sources_is_not_a_case_collision():
    p = project()
    p.add_article(OcdKey("x", "y", "z"))
    p.add_article(MetatypeKey("x", "y", "z"))
    assert not run(p).by_code("OAP-KEY-CASE")


def test_unknown_article_in_binding():
    p = project()
    p.add_type("T")
    p.types[0].bindings.append(__import__("models.oap_studio.model", fromlist=["ArticleBinding"]).ArticleBinding(uid_for(ocd())))
    assert "OAP-BIND-UNKNOWN" in run(p).codes()


def test_none_with_text_is_error():
    p = project()
    with_type(p, "T", ocd(), var=N, variant="x")
    assert "OAP-VAR-NONE-TEXT" in run(p).codes()


@pytest.mark.parametrize("vt", [E, P])
def test_empty_variant_warns(vt):
    p = project()
    with_type(p, "T", ocd(), var=vt)
    r = run(p)
    assert r.codes() == ["OAP-VAR-EMPTY"] and r.can_generate


def test_identical_binding_twice_is_duplicate_key():
    p = project()
    with_type(p, "T", ocd(), ocd())
    assert "OAP-KEY-DUP" in run(p).codes()


def test_identical_binding_in_two_types_is_duplicate_key():
    p = project()
    with_type(p, "T1", ocd())
    with_type(p, "T2", ocd())
    assert "OAP-KEY-DUP" in run(p).codes()


def test_two_none_bindings_flagged():
    p = project()
    with_type(p, "T1", ocd())
    with_type(p, "T2", ocd())
    assert "OAP-VAR-NONE2" in run(p).codes()


def test_expr_and_pvc_mix_blocked_across_types():
    p = project()
    with_type(p, "T1", ocd(), var=E, variant="a")
    with_type(p, "T2", ocd(), var=P, variant="b")
    assert "OAP-VAR-MIX" in run(p).codes()


def test_d4_same_article_in_two_types_with_distinct_expr_variants_allowed_with_info():
    p = project()
    with_type(p, "T1", ocd(), var=E, variant="a=1")
    with_type(p, "T2", ocd(), var=E, variant="a=2")
    r = run(p)
    assert r.can_generate and r.codes() == ["OAP-VAR-MULTI-TYPE"]
    assert r.findings[0].severity is Severity.INFO


def test_d4_pvc_in_two_types_allowed():
    p = project()
    with_type(p, "T1", ocd(), var=P, variant="01")
    with_type(p, "T2", ocd(), var=P, variant="02")
    assert run(p).can_generate


def test_none_plus_expr_in_two_types_allowed():
    p = project()
    with_type(p, "T1", ocd(), var=N)
    with_type(p, "T2", ocd(), var=E, variant="a=1")
    assert run(p).can_generate


def test_findings_are_deterministically_ordered():
    p = project(oap_manufacturer="")
    with_type(p, "T", ocd(), ocd())
    a, b = run(p), run(p)
    assert a.findings == b.findings
    assert [f.severity for f in a.findings] == sorted((f.severity for f in a.findings), key=lambda s: ["error", "warning", "info"].index(s.value))


def test_validation_does_not_mutate_project():
    from services.oap_studio.store import to_dict
    p = project()
    with_type(p, "T", ocd(), ocd())
    before = to_dict(p)
    run(p)
    assert to_dict(p) == before


# -- mixed projects -----------------------------------------------------------------------------
def mixed(covered=(), mt_id="MT_Desk"):
    p = project()
    o = p.add_article(ocd("W1"))
    m = p.add_article(mt(mt_id), covered_article_nrs=covered)
    return p, o, m


def test_mixed_without_relation_has_no_overlap():
    p, *_ = mixed(covered=["OTHER"])
    p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio"))
    assert not run(p).by_code("OAP-SRC-OVERLAP")


def test_overlap_by_covered_numbers_with_alias_blocks():
    p, *_ = mixed(covered=["W1"])
    p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio"))
    r = run(p)
    assert r.by_code("OAP-SRC-OVERLAP") and not r.can_generate


def test_overlap_without_alias_is_not_inferred_but_flagged_missing():
    p, *_ = mixed(covered=["W1"])
    r = run(p)
    assert not r.by_code("OAP-SRC-OVERLAP")
    assert len(r.by_code("OAP-ALIAS-MISSING")) == 2


def test_overlap_by_same_identifier_with_alias():
    p, *_ = mixed(mt_id="w1")
    p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio"))
    assert run(p).by_code("OAP-SRC-OVERLAP")


def test_overlap_detected_when_both_sources_spell_pair_identically():
    p = project()
    p.add_article(OcdKey("hmx", "ls", "W1"))
    p.add_article(MetatypeKey("HMX", "LS", "w1"))
    assert run(p).by_code("OAP-SRC-OVERLAP")


def test_overlap_resolution_unblocks_and_is_recorded():
    p, o, m = mixed(covered=["W1"])
    p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio"))
    p.resolve_overlap(o.uid, m.uid, SourceKind.METATYPE)
    r = run(p)
    assert r.can_generate and r.by_code("OAP-SRC-OVERLAP-RESOLVED") and not r.by_code("OAP-SRC-OVERLAP")


def test_resolution_replaces_earlier_choice():
    p, o, m = mixed()
    p.resolve_overlap(o.uid, m.uid, SourceKind.OCD)
    p.resolve_overlap(o.uid, m.uid, SourceKind.METATYPE)
    assert [r.owner for r in p.overlap_resolutions] == [SourceKind.METATYPE]


def test_stale_resolution_warns():
    p, o, m = mixed()
    p.resolve_overlap(o.uid, uid_for(mt("GONE")), SourceKind.OCD)
    assert "OAP-RES-STALE" in run(p).codes()


def test_unknown_cover_info_for_metatype_in_mixed_project():
    p, *_ = mixed()
    assert run(p).by_code("OAP-SRC-COVER-UNKNOWN")


def test_no_cross_source_checks_in_single_source_project():
    p = project()
    p.add_article(mt())
    assert not {"OAP-SRC-COVER-UNKNOWN", "OAP-ALIAS-MISSING"} & set(run(p).codes())


def test_alias_removes_missing_alias_warning():
    p, *_ = mixed()
    p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio", "approved"))
    assert not run(p).by_code("OAP-ALIAS-MISSING")


def test_alias_missing_message_names_the_pair():
    p, *_ = mixed()
    assert "hm" in run(p).by_code("OAP-ALIAS-MISSING")[0].message.lower()


def test_duplicate_commercial_alias_is_error():
    p = project()
    p.add_alias(AliasEntry("HM", "LS", "hmx", "a"))
    p.add_alias(AliasEntry("hm", "ls", "hmx", "b"))
    assert "OAP-ALIAS-DUP" in run(p).codes() and not run(p).can_generate


def test_duplicate_ofml_alias_is_error():
    p = project()
    p.add_alias(AliasEntry("A", "1", "hmx", "ls"))
    p.add_alias(AliasEntry("B", "2", "hmx", "ls"))
    assert "OAP-ALIAS-DUP" in run(p).codes()


def test_incomplete_alias_is_error():
    p = project()
    p.add_alias(AliasEntry("HM", "", "hmx", "ls"))
    assert "OAP-ALIAS-INVALID" in run(p).codes()


def test_alias_keeps_both_identifiers_verbatim():
    a = AliasEntry("HM", "LS", "hmx", "layout_studio", "note")
    p = project()
    p.add_alias(a)
    assert p.aliases == [a]
    assert (a.commercial_manufacturer, a.ofml_manufacturer) == ("HM", "hmx")


def test_same_article_in_both_sources_keeps_two_distinct_articles():
    p = project()
    p.add_article(OcdKey("hmx", "ls", "W1"))
    p.add_article(MetatypeKey("hmx", "ls", "W1"))
    assert len(p.articles) == 2


def test_mixed_type_with_both_sources_validates_when_unrelated():
    p = project()
    p.add_alias(AliasEntry("HM", "LS", "hmx", "layout_studio"))
    with_type(p, "T", ocd("W1"), mt("MT_X"))
    r = run(p)
    assert r.can_generate and not r.by_code("OAP-SRC-OVERLAP")
