"""PDM product structure is linked automatically into the MDB working copy."""
from __future__ import annotations

import copy

from core.application_context import ApplicationContext
from models.article import Article
from models.engineering_family import EngineeringFamily
from models.member_article import MemberArticle
from models.option import Option
from models.property import Property
from models.property_value import PropertyValue
from models.snapshot import Snapshot
from services.engineering.base_identity import resolve_base_identities

VARIANTS = {"NOATE1": ["A", "B", "C", "D"], "NOATE2": ["A", "B", "C", "D"], "NOATE3": ["A", "B", "C"]}


def _pdm() -> Snapshot:
    pdm = Snapshot()
    pdm.metadata.source = "PDM"
    family = EngineeringFamily(id="fam-pdm", name="NOATE Family", members=[])
    pdm.engineering.families.append(family)
    for n, (base, suffixes) in enumerate(VARIANTS.items()):
        pid = f"P{n}"
        pdm.product_range[pid] = f"Range {base}"
        pdm.product_option_value_ids[pid] = [f"ov-{base}"]
        for s in suffixes:
            aid = f"{base}{s}-id"
            prop = Property(id=f"prop-{base}", name="Colour")
            pdm.articles.append(Article(id=aid, product_id=pid, code=f"{base}{s}",
                                        name=f"PDM {base}{s}", properties=[prop]))
            pdm.article_property_value_ids[aid] = [f"pv-{base}{s}"]
            pdm.property_values.append(PropertyValue(id=f"pv-{base}{s}", property_id=f"prop-{base}"))
            family.members.append(MemberArticle(id=f"m-{aid}", article_id=aid,
                                                family_id=family.id, reduced_article=base))
        pdm.properties.append(Property(id=f"prop-{base}", name="Colour"))
        pdm.options.append(Option(id=f"opt-{base}"))
    return pdm


def _variants(snapshot) -> dict[str, int]:
    """Distinct variant remainders per base, the Articles grouped-view rule."""
    identities = resolve_base_identities(snapshot)
    code = {str(a.id): a.code for a in snapshot.articles}
    out: dict[str, set] = {}
    for aid, base in identities.by_article.items():
        rest = code[aid][len(base):]
        out.setdefault(base, set())
        if rest:
            out[base].add(rest)
    return {b: len(v) for b, v in out.items()}


def _mdb(codes) -> Snapshot:
    snap = Snapshot()
    snap.metadata.source = "MDB"
    snap.articles = [Article(id=f"mdb{i}", code=c, name=f"MDB {c}") for i, c in enumerate(codes)]
    return snap


def test_empty_mdb_is_populated_with_full_pdm_structure():
    ctx = ApplicationContext()
    imported = _mdb([])
    ctx.register_mdb_import_snapshot(imported)
    pdm = _pdm()
    ctx.register_pdm_snapshot(pdm)              # automatic, no review step
    working = ctx.mdb_working_snapshot

    assert _variants(working) == {"NOATE1": 4, "NOATE2": 4, "NOATE3": 3}
    assert [a.code for a in working.articles] == [a.code for a in pdm.articles]
    # Actual relationship records, not counts.
    a = next(x for x in working.articles if x.code == "NOATE1A")
    assert working.article_property_value_ids[str(a.id)] == ["pv-NOATE1A"]
    assert a.properties and a.properties[0].id == "prop-NOATE1"
    assert {p.id for p in working.properties} == {"prop-NOATE1", "prop-NOATE2", "prop-NOATE3"}
    assert len(working.property_values) == 11
    assert {o.id for o in working.options} == {"opt-NOATE1", "opt-NOATE2", "opt-NOATE3"}
    assert working.product_range == pdm.product_range
    assert working.product_option_value_ids == pdm.product_option_value_ids
    assert [f.name for f in working.engineering.families if f.members] == ["NOATE Family"]
    # Original MDB and PDM untouched; working copy is independent of PDM.
    assert imported.articles == [] and imported.engineering.families == []
    assert working.articles[0] is not pdm.articles[0]
    assert len(pdm.articles) == 11


def test_existing_mdb_bases_link_pdm_variants_and_keep_mdb_values():
    ctx = ApplicationContext()
    imported = _mdb(["NOATE1", "NOATE2", "NOATE3", "LEGACY9"])
    before = copy.deepcopy(imported)
    ctx.register_mdb_import_snapshot(imported)
    working = ctx.mdb_working_snapshot
    working.articles[0].name = "Locally edited"
    pdm = _pdm()
    pdm.articles.append(Article(id="noate1-pdm", product_id="P0", code="NOATE1", name="PDM name"))
    ctx.register_pdm_snapshot(pdm)

    codes = [a.code for a in working.articles]
    assert codes[:4] == ["NOATE1", "NOATE2", "NOATE3", "LEGACY9"]   # nothing deleted
    assert sum(c.startswith("NOATE") for c in codes) == 3 + 11       # variants linked, no duplicates
    assert working.articles[0].name == "Locally edited"             # not overwritten
    assert working.articles[0].id == "mdb0"
    variant = next(a for a in working.articles if a.code == "NOATE2C")
    assert working.article_property_value_ids[str(variant.id)] == ["pv-NOATE2C"]
    # The changed value is still offered through the existing review.
    changes = {c["code"]: c for c in ctx.preview_pdm_to_mdb_changes()}
    assert changes["NOATE1"]["fields"]["name"]["pdm"] == "PDM name"
    assert imported == before                                       # baseline unchanged


def test_linking_is_idempotent_and_unrelated_pdm_is_not_pulled_into_populated_mdb():
    ctx = ApplicationContext()
    ctx.register_mdb_import_snapshot(_mdb(["NOATE3"]))
    pdm = _pdm()
    ctx.register_pdm_snapshot(pdm)
    again = ctx.link_pdm_structure_into_mdb_working_copy(pdm)
    assert again["linked"] == 0
    codes = {a.code for a in ctx.mdb_working_snapshot.articles}
    assert codes == {"NOATE3", "NOATE3A", "NOATE3B", "NOATE3C"}
