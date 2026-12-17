"""QA Article OBX Generator: Attribute properties vary by default; other groups are shared.

Vary (ticked)  : the engine enumerates all valid values; it multiplies the SKU count.
Shared (unticked): it adds no SKUs; its engine-valid values are distributed over the SKUs of the varying space.

Engine tests run the real ``OcdArticleGenerator``. Two repositories are used:

* the demo range (``ocd_repo_fixture``): CHAIR1 = Material {W, M} x Size {S, L} where Size=L requires Material=W;
  SIDE1 has Size and a Colour; STOOL1 has no properties.
* ``_country_range`` below: CTRY1 = Size {S,M,L,XL} x Finish {6 values} with shared Country {D,E,F,G} (G only with
  Size L) and shared Plug {P1,P2} (P2 only with Country E) - the "N SKUs, 4 countries" example of the requirement.
"""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from collections import Counter

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QDialog

from services.ocd_engine.generator import (
    MODE_FIXED, MODE_MATCH, MODE_SHARED, MODE_VARY, ArticleDescription, GenerationError, OcdArticleGenerator,
    PropertyInfo, PropertyRule, ValueInfo, match_cycle,
)
from services.ocd_engine.property_selection import (
    GROUPS, Choice, SelectionError, build_rules, initial_choices, match_problems, merge_descriptions,
    pinned_article_warnings, property_group, shared_value_conflicts, upper_bound,
)
from tests.ocd_engine.ocd_repo_fixture import CHAIR1_FINALS, write, write_demo_range
from ui.dialogs.property_variation_dialog import PropertyVariationDialog

MATERIAL, SIZE = "DEMO_OPT:Material", "DEMO_OPT:Size"
VARY = Choice(vary=True)


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _dispose_dialogs():
    """Dialogs are created without a parent; delete them after each test so no widget outlives its test."""
    yield
    for widget in QApplication.topLevelWidgets():
        if isinstance(widget, PropertyVariationDialog):
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()


@pytest.fixture
def generator(tmp_path):
    return OcdArticleGenerator(write_demo_range(tmp_path))


def _country_range(root):
    """CTRY1: Size x Finish vary; Country and Plug are shared and depend on Size / Country."""
    db = root / "ctry" / "ANY" / "1" / "db"
    db.mkdir(parents=True)
    write(db, "ocd_article.csv", "CTRY1;C;MK;CT;T1;;900;0;1;C62;U1")
    write(db, "ocd_artshorttext.csv", "T1;1;EN;Country Chair")
    write(db, "ocd_propertyclass.csv", "CTRY1;1;CT;10;0")
    write(db, "ocd_property.csv", "\n".join(f"CT;{n};{i};;0;C;1;0;1;0;0;0;C;0;"
                                            for i, n in enumerate(["Size", "Finish", "Country", "Plug"], 1)))
    rows = []
    for i, v in enumerate(["S", "M", "L", "XL"], 1):
        rows.append(f"CT;Size;{i};;0;{1 if i == 1 else 0};0;EQ;{v};;;;;")
    for i, v in enumerate(["F1", "F2", "F3", "F4", "F5", "F6"], 1):
        rows.append(f"CT;Finish;{i};;0;{1 if i == 1 else 0};0;EQ;{v};;;;;")
    for i, v in enumerate(["D", "E", "F", "G"], 1):
        rows.append(f"CT;Country;{i};;{100 if v == 'G' else 0};{1 if i == 1 else 0};0;EQ;{v};;;;;")
    rows.append("CT;Plug;1;;0;1;0;EQ;P1;;;;;")
    rows.append("CT;Plug;2;;101;0;0;EQ;P2;;;;;")
    write(db, "ocd_propertyvalue.csv", "\n".join(rows))
    write(db, "ocd_relationobj.csv",
          "100;1;000000000000000001;1;C\n101;1;000000000000000002;1;C\n900;1;000000000000000003;3;P")
    write(db, "ocd_relation.csv",
          '000000000000000001; 1;"Size = \'L\'"\n'                       # Country G only with Size L
          '000000000000000002; 1;"Country = \'E\'"\n'                    # Plug P2 only with Country E
          '000000000000000003; 1;"$VARCOND = \'F=\' + Finish,"')
    write(db, "ocd_codescheme.csv",
          'U1;@,@,@,@,@, ,CT:Size, ,CT:Finish, ,CT:Country, ,CT:Plug;"";"";0;"-";"X";1;"";""')
    write(db, "ocd_price.csv", "CTRY1;;S;B;;;100;1;EUR;20250101;99991231;1;")
    return OcdArticleGenerator(db)


def _match_range(root, *, depth_values=("800", "1000", "1200"), name="mt"):
    """MT1: Width/Depth/Height (attribute class), Finish/Edge (option class), Country (visual class).

    Finish F3 needs Width <> 800; Country G needs Width 1200. Edge also offers F4 (Finish has no F4)."""
    db = root / name / "ANY" / "1" / "db"
    db.mkdir(parents=True)
    write(db, "ocd_article.csv", "MT1;C;MK;MT;T1;;0;0;1;C62;U1")
    write(db, "ocd_artshorttext.csv", "T1;1;EN;Match Table")
    write(db, "ocd_propertyclass.csv", "MT1;1;MT_ATTRIBUTE;10;0\nMT1;2;MT_OPTION;20;0\nMT1;3;MT_VISUAL;30;0")
    props = [("MT_ATTRIBUTE", "Width"), ("MT_ATTRIBUTE", "Depth"), ("MT_ATTRIBUTE", "Height"),
             ("MT_OPTION", "Finish"), ("MT_OPTION", "Edge"), ("MT_VISUAL", "Country")]
    write(db, "ocd_property.csv", "\n".join(f"{c};{n};{i};;0;C;1;0;1;0;0;0;C;0;" for i, (c, n) in enumerate(props, 1)))
    rows = []
    for cls, prop, values, relobj in (
            ("MT_ATTRIBUTE", "Width", ("800", "1000", "1200"), {}),
            ("MT_ATTRIBUTE", "Depth", depth_values, {}),
            ("MT_ATTRIBUTE", "Height", ("800", "1000", "1200"), {}),
            ("MT_OPTION", "Finish", ("F1", "F2", "F3"), {"F3": 100}),
            ("MT_OPTION", "Edge", ("F1", "F2", "F3", "F4"), {}),
            ("MT_VISUAL", "Country", ("D", "E", "F", "G"), {"G": 101})):
        for i, v in enumerate(values, 1):
            rows.append(f"{cls};{prop};{i};;{relobj.get(v, 0)};{1 if i == 1 else 0};0;EQ;{v};;;;;")
    write(db, "ocd_propertyvalue.csv", "\n".join(rows))
    write(db, "ocd_relationobj.csv", "100;1;000000000000000001;1;C\n101;1;000000000000000002;1;C")
    write(db, "ocd_relation.csv",
          '000000000000000001; 1;"Width NOT IN (\'800\')"\n'
          '000000000000000002; 1;"Width = \'1200\'"')
    write(db, "ocd_codescheme.csv",
          'U1;@,@,@,@,@, ,MT_ATTRIBUTE:Width, ,MT_ATTRIBUTE:Depth, ,MT_ATTRIBUTE:Height, ,MT_OPTION:Finish, '
          ',MT_OPTION:Edge, ,MT_VISUAL:Country;"";"";0;"-";"X";1;"";""')
    write(db, "ocd_price.csv", "MT1;;S;B;;;100;1;EUR;20250101;99991231;1;")
    return OcdArticleGenerator(db)


@pytest.fixture
def mt(tmp_path):
    return _match_range(tmp_path)


W, D, H = "MT_ATTRIBUTE:Width", "MT_ATTRIBUTE:Depth", "MT_ATTRIBUTE:Height"
FIN, EDGE, CTRY = "MT_OPTION:Finish", "MT_OPTION:Edge", "MT_VISUAL:Country"


def _mt_rules(**modes):
    """``{"Width": "vary" | "shared" | ("match", "Depth")}`` -> engine rules (keys resolved from the fixture)."""
    keys = {"Width": W, "Depth": D, "Height": H, "Finish": FIN, "Edge": EDGE, "Country": CTRY}
    rules = []
    for name, mode in modes.items():
        if isinstance(mode, tuple):
            rules.append(PropertyRule(keys[name], MODE_MATCH, source=keys[mode[1]]))
        else:
            rules.append(PropertyRule(keys[name], mode))
    return rules


@pytest.fixture
def ctry(tmp_path):
    return _country_range(tmp_path)


def _rules(generator, numbers, **choices):
    """Engine rules for ``{"Class__Prop": Choice}`` on top of the all-shared defaults."""
    merged = merge_descriptions([generator.describe(n) for n in numbers])
    chosen = {**initial_choices(merged), **{k.replace("__", ":"): v for k, v in choices.items()}}
    return merged, build_rules(merged, chosen)


def _finals(outcome):
    return [s.final_article for s in outcome.skus]


def _generate(generator, numbers, rules, **kw):
    return generator.generate(numbers, rules, price=False, **kw)


def _vals(sku):
    return {n: v for _, n, v, _ in sku.values}


def _used(outcome, prop):
    return Counter(_vals(s).get(prop) for s in outcome.skus)


# ------------------------------------------------------------------ defaults
def test_every_property_is_shared_by_default_and_shared_means_distribute(generator):
    merged = merge_descriptions([generator.describe("CHAIR1")])
    choices = initial_choices(merged)
    assert all(c == Choice(vary=False, value=None) for c in choices.values())
    rules = build_rules(merged, choices)
    assert [(r.key, r.mode) for r in rules] == [(MATERIAL, MODE_SHARED), (SIZE, MODE_SHARED)]
    assert upper_bound(merged, choices) == 1
    outcome = _generate(generator, ["CHAIR1"], rules)
    assert len(outcome.skus) == 1 and outcome.skus[0].final_article in CHAIR1_FINALS     # shared never multiplies
    assert {"Material", "Size"} <= set(_vals(outcome.skus[0]))                            # and is still present


# ------------------------------------------------------- shared: distributed, not locked
def test_shared_values_are_distributed_over_the_varying_space_not_locked_to_one(ctry):
    _, rules = _rules(ctry, ["CTRY1"], CT__Size=VARY, CT__Finish=VARY)
    assert {r.key: r.mode for r in rules} == {"CT:Size": MODE_VARY, "CT:Finish": MODE_VARY,
                                              "CT:Country": MODE_SHARED, "CT:Plug": MODE_SHARED}
    outcome = _generate(ctry, ["CTRY1"], rules)
    assert len(outcome.skus) == 4 * 6                               # Country/Plug did not multiply the 24 SKUs
    assert outcome.invalid == 0 and outcome.warnings == []
    countries = _used(outcome, "Country")
    assert set(countries) == {"D", "E", "F", "G"}                   # not fixed to D for every SKU
    assert max(countries.values()) - min(countries.values()) <= 2   # reasonably balanced (ideal: 6 each)
    assert sum(countries.values()) == 24
    # the varying space itself is exactly Size x Finish, each combination once
    assert Counter((_vals(s)["Size"], _vals(s)["Finish"]) for s in outcome.skus) == Counter(
        {(sz, f): 1 for sz in ("S", "M", "L", "XL") for f in ("F1", "F2", "F3", "F4", "F5", "F6")})


def test_shared_values_never_violate_relations_and_dependent_shared_properties_stay_compatible(ctry):
    _, rules = _rules(ctry, ["CTRY1"], CT__Size=VARY, CT__Finish=VARY)
    outcome = _generate(ctry, ["CTRY1"], rules)
    for sku in outcome.skus:
        v = _vals(sku)
        if v["Country"] == "G":
            assert v["Size"] == "L"                                 # G exists only with Size L
        if v["Plug"] == "P2":
            assert v["Country"] == "E"                              # a shared value depending on another shared one
    assert _used(outcome, "Country")["G"] > 0 and _used(outcome, "Plug")["P2"] > 0     # restricted ones do occur
    assert {"P1", "P2"} == set(_used(outcome, "Plug"))              # multiple shared properties work together


def test_distribution_is_balanced_when_every_candidate_is_equally_valid(ctry):
    # Plug pinned by hand to P1 (valid with every country); Country is distributed. G is the only restricted value.
    _, rules = _rules(ctry, ["CTRY1"], CT__Size=VARY, CT__Finish=VARY, CT__Plug=Choice(value="P1"))
    outcome = _generate(ctry, ["CTRY1"], rules)
    assert {r.key: r.mode for r in rules}["CT:Plug"] == MODE_FIXED
    assert set(_used(outcome, "Plug")) == {"P1"}
    counts = _used(outcome, "Country")
    assert len(outcome.skus) == 24 and max(counts.values()) - min(counts.values()) <= 1, counts


def test_the_distribution_is_reproducible_and_the_seed_changes_it(ctry):
    _, rules = _rules(ctry, ["CTRY1"], CT__Size=VARY, CT__Finish=VARY)
    first = _finals(_generate(ctry, ["CTRY1"], rules))
    again = _finals(_generate(ctry, ["CTRY1"], rules))
    other = _finals(_generate(ctry, ["CTRY1"], rules, distribution_seed=7))
    assert first == again and len(first) == len(other) == 24 and first != other


def test_varying_a_property_that_was_shared_multiplies_by_exactly_its_valid_values(ctry):
    _, rules = _rules(ctry, ["CTRY1"], CT__Size=VARY, CT__Finish=VARY, CT__Country=VARY)
    outcome = _generate(ctry, ["CTRY1"], rules)
    assert set(_used(outcome, "Country")) == {"D", "E", "F", "G"}
    assert len(outcome.skus) == 4 * 6 * 3 + 1 * 6        # Size x Finish x Country, where G exists only with Size L


# -------------------------------------------------- vary semantics (unchanged)
def test_shared_values_follow_the_relations_of_the_varying_size(generator):
    _, rules = _rules(generator, ["CHAIR1"], DEMO_OPT__Size=VARY)
    outcome = _generate(generator, ["CHAIR1"], rules)
    by_size = {_vals(s)["Size"]: _vals(s)["Material"] for s in outcome.skus}
    assert sorted(by_size) == ["L", "S"] and len(outcome.skus) == 2
    assert by_size["L"] == "W"                                      # Metal + Large is forbidden: never assigned


def test_several_varying_properties_give_every_valid_combination_and_respect_relations(generator):
    _, rules = _rules(generator, ["CHAIR1"], DEMO_OPT__Size=VARY, DEMO_OPT__Material=VARY)
    outcome = _generate(generator, ["CHAIR1"], rules)
    assert _finals(outcome) == CHAIR1_FINALS                        # Metal + Large is forbidden by Size=L's precondition
    assert {(_vals(s)["Material"], _vals(s)["Size"]) for s in outcome.skus} == {("W", "S"), ("W", "L"), ("M", "S")}


def test_a_varied_property_contributes_every_one_of_its_valid_values(generator):
    desc = generator.describe("CHAIR1")
    offered = {p.name: {v.value for v in p.values} for p in desc.properties}
    _, rules = _rules(generator, ["CHAIR1"], DEMO_OPT__Size=VARY, DEMO_OPT__Material=Choice(value="W"))
    outcome = _generate(generator, ["CHAIR1"], rules)
    assert set(_used(outcome, "Size")) == offered["Size"] == {"S", "L"}      # every Size value expanded
    assert set(_used(outcome, "Material")) == {"W"}                          # pinned by hand: identical everywhere


def test_a_hand_pinned_value_the_relations_forbid_generates_nothing_and_says_so(generator):
    _, rules = _rules(generator, ["CHAIR1"], DEMO_OPT__Size=Choice(value="L"), DEMO_OPT__Material=Choice(value="M"))
    outcome = _generate(generator, ["CHAIR1"], rules)
    assert outcome.skus == []
    warnings = pinned_article_warnings(["CHAIR1"], outcome, rules)
    assert len(warnings) == 1 and warnings[0].startswith("CHAIR1: no valid configuration")
    _, relaxed = _rules(generator, ["CHAIR1"], DEMO_OPT__Size=Choice(value="L"), DEMO_OPT__Material=VARY)
    assert _finals(_generate(generator, ["CHAIR1"], relaxed)) == ["CHAIR1 W L"]


def test_no_pinned_rules_means_no_empty_article_warning(generator):
    outcome = _generate(generator, ["CHAIR1"], [])
    assert pinned_article_warnings(["CHAIR1"], outcome, []) == []
    assert pinned_article_warnings(["CHAIR1"], outcome, [PropertyRule(SIZE, MODE_SHARED)]) == []


# ------------------------------------------------------ several articles in one run
def test_properties_an_article_does_not_offer_neither_fail_nor_warn(generator):
    """CHAIR1 (Material, Size), SIDE1 (other class: Size, Colour) and STOOL1 (nothing) in one run."""
    numbers = ["CHAIR1", "SIDE1", "STOOL1"]
    merged, rules = _rules(generator, numbers, DEMO_OPT__Size=VARY, DEMO_OPT2__Size=VARY)
    assert {p.key: p.articles for p in merged} == {
        MATERIAL: ("CHAIR1",), SIZE: ("CHAIR1",), "DEMO_OPT2:Size": ("SIDE1",), "DEMO_OPT2:Colour": ("SIDE1",)}
    outcome = _generate(generator, numbers, rules)
    assert not [w for w in outcome.warnings if "rule skipped" in w]      # no noise for shared/vary rules
    by_article: dict[str, list] = {}
    for sku in outcome.skus:
        by_article.setdefault(sku.base_article, []).append(sku)
    assert {a: len(v) for a, v in by_article.items()} == {"CHAIR1": 2, "SIDE1": 2, "STOOL1": 1}
    assert {_vals(s)["Colour"] for s in by_article["SIDE1"]} == {"R", "G"}      # distributed, not locked to R
    assert {_vals(s)["Size"] for s in by_article["SIDE1"]} == {"S", "L"}


def _description(article, values_by_prop):
    props = tuple(PropertyInfo(key=f"C:{name}", class_name="C", name=name, label=name, scope="C",
                               values=tuple(ValueInfo(v, is_default=(i == 0)) for i, v in enumerate(values)))
                  for name, values in values_by_prop.items())
    return ArticleDescription(article, article, "S", props)


def test_the_property_list_is_the_union_over_the_articles_and_conflicting_pins_are_reported():
    a = _description("A", {"Colour": ["R", "G"], "Arm": ["Y"]})
    b = _description("B", {"Colour": ["R", "B"]})                 # no Arm; Colour lacks G, adds B
    merged = merge_descriptions([a, b])
    colour = next(p for p in merged if p.name == "Colour")
    assert [(v.value, v.articles) for v in colour.values] == [("R", ("A", "B")), ("G", ("A",)), ("B", ("B",))]
    assert colour.articles == ("A", "B") and next(p for p in merged if p.name == "Arm").articles == ("A",)
    rules = [PropertyRule("C:Colour", MODE_FIXED, "G"), PropertyRule("C:Arm", MODE_FIXED, "Y")]
    assert shared_value_conflicts(merged, rules, ["A", "B"]) == ["Colour: value 'G' is not offered by B."]
    assert shared_value_conflicts(merged, [PropertyRule("C:Colour", MODE_FIXED, "R")], ["A", "B"]) == []
    assert shared_value_conflicts(merged, [PropertyRule("C:Colour", MODE_SHARED)], ["A", "B"]) == []   # distribute: no clash
    with pytest.raises(SelectionError, match="Colour"):
        build_rules(merged, {"C:Colour": Choice(value="Q")})


def _usage_description(usages):
    props = tuple(PropertyInfo(key=f"C:{n}", class_name="C", name=n, label=n, scope="C", usage=u,
                               values=(ValueInfo("1", is_default=True), ValueInfo("2")))
                  for n, u in usages.items())
    return ArticleDescription("A", "A", "S", props)


@pytest.mark.parametrize("usage", ["Graphic", "Display", " graphic ", "DISPLAY", "gRaPhIc\t"])
def test_graphic_and_display_usage_properties_are_excluded(usage):
    merged = merge_descriptions([_usage_description({"Keep": "Configuration", "Drop": usage})])
    assert [p.name for p in merged] == ["Keep"]


@pytest.mark.parametrize("usage", ["Configuration", "Option", "Relation", "", "   ", None])
def test_other_and_blank_usage_properties_are_retained(usage):
    merged = merge_descriptions([_usage_description({"Colour": usage})])
    assert [p.name for p in merged] == ["Colour"]


def test_excluded_usage_never_reaches_vary_shared_rules():
    merged = merge_descriptions([_usage_description({"Colour": "Configuration", "Img": "Graphic", "Txt": "Display"})])
    rules = build_rules(merged, {"C:Colour": Choice(vary=True)})
    assert [(r.key, r.mode) for r in rules] == [("C:Colour", MODE_VARY)]
    assert set(initial_choices(merged)) == {"C:Colour"}


# ------------------------------------------------------------------- grouping
@pytest.mark.parametrize("class_name, group", [
    ("MT_ATTRIBUTE", "Attribute"), ("X_Attr", "Attribute"), ("TBL_OPTION", "Option"), ("TBL_Options", "Option"),
    ("DEMO_OPT", "Option"), ("MT_VISUAL", "Visual / Misc"), ("Foo_Misc", "Visual / Misc"),
    ("CUSTOM_SHORTTEXT", "Visual / Misc"), ("CT", "Unclassified"), ("", "Unclassified")])
def test_property_group_comes_from_the_class_classification_not_the_property_name(class_name, group):
    assert property_group(class_name) == group


@pytest.mark.parametrize("class_name, descriptions, group", [
    ("CUSTOM_CLASS", ("Features",), "Attribute"),
    ("CUSTOM_CLASS", ("Option",), "Option"),
    ("CUSTOM_FINISH", ("Finishing",), "Option"),
    ("CUSTOM_CLASS", (), "Unclassified"),
    ("CUSTOM_CLASS", ("Features", "Option"), "Unclassified"),
    ("CUSTOM_VISUAL", ("Features",), "Visual / Misc"),
])
def test_property_group_reuses_full_ocd_classification_rules(class_name, descriptions, group):
    assert property_group(class_name, descriptions) == group


def test_merged_property_uses_linked_class_description_for_group():
    description = ArticleDescription(
        article_number="CUSTOM1", label="", scheme_id="",
        properties=(PropertyInfo(
            key="CUSTOM_CLASS:Seat", class_name="CUSTOM_CLASS", name="Seat",
            label="", scope="C", values=(ValueInfo("A"),),
            class_descriptions=("Features",),
        ),),
    )
    merged = merge_descriptions([description])
    assert len(merged) == 1
    assert merged[0].group == "Attribute"


def test_merged_properties_carry_their_group(mt):
    merged = merge_descriptions([mt.describe("MT1")])
    assert {p.name: p.group for p in merged} == {
        "Width": "Attribute", "Depth": "Attribute", "Height": "Attribute",
        "Finish": "Option", "Edge": "Option", "Country": "Visual / Misc"}
    assert GROUPS == ("Attribute", "Option", "Visual / Misc", "Unclassified")


# ------------------------------------------------------------------- the dialog
def _dialog(generator, numbers):
    return PropertyVariationDialog(merge_descriptions([generator.describe(n) for n in numbers]), numbers)


def _row(dialog, name):
    return next(r for r in dialog.rows if r.prop.name == name)


def _set_mode(row, mode):
    row.mode_box.setCurrentIndex(row.mode_box.findData(mode))


def _top_texts(dialog):
    return {g: [dialog.groups[g].child(i).text(0) for i in range(dialog.groups[g].childCount())] for g in dialog.groups}


def test_dialog_lists_properties_under_attribute_option_and_visual_groups_that_can_collapse(mt):
    dialog = _dialog(mt, ["MT1"])
    assert list(dialog.groups) == ["Attribute", "Option", "Visual / Misc"]
    assert _top_texts(dialog) == {"Attribute": ["Width", "Depth", "Height"], "Option": ["Finish", "Edge"],
                                  "Visual / Misc": ["Country"]}
    top = dialog.groups["Option"]
    assert top.isExpanded()
    top.setExpanded(False)
    assert not top.isExpanded()
    dialog.tree.expandAll()
    assert top.isExpanded()
    dialog.filter_edit.setText("fin")                                  # large lists: filter by name
    assert [r.prop.name for r in dialog.rows if not r.item.isHidden()] == ["Finish"]
    assert dialog.groups["Attribute"].isHidden() and not dialog.groups["Option"].isHidden()


def test_multi_article_dialog_groups_properties_by_article_and_links_repeated_properties():
    a = _description("A", {"Colour": ["R", "G"], "Arm": ["Y"]})
    b = _description("B", {"Colour": ["R", "B"], "Width": ["800", "1000"]})
    c = _description("C", {})
    merged = merge_descriptions([a, b, c])
    dialog = PropertyVariationDialog(merged, ["A", "B", "C"])

    assert list(dialog.article_groups) == ["A", "B", "C"]
    assert dialog.article_groups["C"].child(0).text(0) == "No selectable properties for this article"
    assert dialog.article_groups["A"].text(0) == "A  ·  2 properties"
    assert dialog.article_groups["B"].text(0) == "B  ·  2 properties"
    assert dialog.article_groups["C"].text(0) == "C  ·  0 properties"
    group_a = dialog.groups[("A", "Visual / Misc")]
    group_b = dialog.groups[("B", "Visual / Misc")]
    assert [group_a.child(i).text(0) for i in range(group_a.childCount())] == ["Colour", "Arm"]
    assert [group_b.child(i).text(0) for i in range(group_b.childCount())] == [
        "Colour  ·  configured under A", "Width"]
    assert "Available values for B: R, B" in group_b.child(0).toolTip(0)

    # A property shared by articles has one rule/control; the other article shows a reference.
    assert len(dialog.rows) == 3
    colour = _row(dialog, "Colour")
    _set_mode(colour, MODE_VARY)
    assert len(dialog.choices()) == 3
    assert dialog.choices()["C:Colour"].vary
    assert "3 properties | 1 Vary | 2 Shared | 0 Match" == dialog.summary.text()


def test_dialog_defaults_attribute_to_vary_and_other_groups_to_shared(mt):
    dialog = _dialog(mt, ["MT1"])
    assert all(dialog.mode_of(r) == MODE_VARY for r in dialog.rows if r.group == "Attribute")
    assert all(dialog.mode_of(r) == MODE_SHARED for r in dialog.rows if r.group != "Attribute")
    assert all((not r.value_box.isEnabled()) == (r.group == "Attribute") for r in dialog.rows)
    assert all(not r.source_box.isEnabled() for r in dialog.rows)
    width, depth, country = _row(dialog, "Width"), _row(dialog, "Depth"), _row(dialog, "Country")
    assert not width.value_box.isEnabled() and not width.source_box.isEnabled()      # Attribute starts Vary
    _set_mode(depth, MODE_MATCH)
    assert depth.source_box.isEnabled() and not depth.value_box.isEnabled()          # Match: only the source
    assert country.value_box.isEnabled() and not country.source_box.isEnabled()      # Shared row remains unchanged
    _set_mode(depth, MODE_SHARED)                                                     # back: shared handling restored
    assert depth.value_box.isEnabled() and not depth.source_box.isEnabled()
    assert "2 Vary | 1 Shared | 0 Match" in dialog.groups["Attribute"].text(0)
    assert "6 properties | 2 Vary | 4 Shared | 0 Match" == dialog.summary.text()        # counts span every group


def _shown(dialog):
    dialog.show()
    QCoreApplication.processEvents()
    return dialog


def test_setting_column_shows_only_the_control_of_the_rows_mode(mt):
    dialog = _shown(_dialog(mt, ["MT1"]))
    row = _row(dialog, "Width")
    _set_mode(row, MODE_SHARED)                                           # switch Attribute from its Vary default
    # Shared: the Setting dropdown button; ``value_box`` is only its hidden backing combo.
    assert row.stack.currentWidget() is row.setting_button.parentWidget()
    assert row.setting_button.isVisible() and not row.value_box.isVisible()
    _set_mode(row, MODE_MATCH)
    assert row.stack.currentWidget() is row.source_box                      # Match: only the source selector
    assert not row.setting_button.isVisible() and row.source_box.isVisible()
    _set_mode(row, MODE_VARY)
    assert row.stack.currentWidget() not in (row.setting_button.parentWidget(), row.source_box)   # Vary: a plain placeholder
    assert not row.setting_button.isVisible() and not row.source_box.isVisible()
    _set_mode(row, MODE_SHARED)
    assert row.setting_button.isVisible() and not row.source_box.isVisible()
    other = _row(dialog, "Depth")                                           # other rows are not affected
    assert other.stack.currentWidget() is other.setting_button.parentWidget()
    dialog.close()


def test_layout_gives_each_column_room_and_needs_no_horizontal_scrolling(mt):
    dialog = _shown(_dialog(mt, ["MT1"]))
    tree, header = dialog.tree, dialog.tree.header()
    widths = [header.sectionSize(i) for i in range(4)]
    assert widths[1] >= 140                                                 # Mode: "Vary / Shared / Match" never clipped
    row = _row(dialog, "Width")
    assert row.mode_box.isVisible() and row.mode_box.width() >= row.mode_box.sizeHint().width()   # not clipped
    assert widths[0] >= 190 and widths[2] >= 250 and widths[3] >= 90        # Property, Setting and Status have room
    assert sum(widths) <= tree.viewport().width() + 2                      # nothing runs past the viewport
    assert not tree.horizontalScrollBar().isVisible()
    assert dialog.width() >= 760 and dialog.minimumWidth() <= 760 and dialog.isSizeGripEnabled()   # resizable
    dialog.resize(900, 560)                                                 # narrower: columns refit, still no scrolling
    QCoreApplication.processEvents()
    assert not tree.horizontalScrollBar().isVisible()
    dialog.close()


def test_status_and_footer_show_concise_text_and_flag_problems(mt):
    dialog = _shown(_dialog(mt, ["MT1"]))
    assert dialog.error.isHidden()                                          # no empty red box when all is fine
    width, depth = _row(dialog, "Width"), _row(dialog, "Depth")
    _set_mode(width, MODE_SHARED)                                      # Attribute defaults to Vary; exercise Shared first
    assert width.item.text(3) == "distributed · 3 value(s)"
    _set_mode(width, MODE_VARY)
    assert width.item.text(3) == "varies · 3 value(s)"
    _set_mode(depth, MODE_MATCH)                                            # incomplete match: flagged, Generate blocked
    assert "choose the property" in depth.item.text(3) and depth.item.font(3).bold()
    dialog.generate_button.click()
    assert dialog.error.isVisible() and "choose the property" in dialog.error.text()
    assert dialog.result() != QDialog.DialogCode.Accepted
    depth.source_box.setCurrentIndex(depth.source_box.findData(W))
    assert dialog.error.isHidden() and not depth.item.font(3).bold()
    assert dialog.summary.text() == "6 properties | 2 Vary | 3 Shared | 1 Match"
    assert dialog.generate_button.isVisible() and dialog.cancel_button.isVisible()
    dialog.close()


def test_dialog_returns_vary_shared_and_match_rules_without_manual_values(mt):
    dialog = _dialog(mt, ["MT1"])
    _set_mode(_row(dialog, "Width"), MODE_VARY)
    _set_mode(_row(dialog, "Finish"), MODE_VARY)
    depth, edge = _row(dialog, "Depth"), _row(dialog, "Edge")
    _set_mode(depth, MODE_MATCH)
    depth.source_box.setCurrentIndex(depth.source_box.findData(W))
    _set_mode(edge, MODE_MATCH)
    edge.source_box.setCurrentIndex(edge.source_box.findData(FIN))
    assert "follows Width" in depth.item.text(3) and dialog.summary.text() == "6 properties | 3 Vary | 1 Shared | 2 Match"
    dialog.generate_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert {r.key: (r.mode, r.source) for r in dialog.rules()} == {
        W: (MODE_VARY, ""), D: (MODE_MATCH, W), H: (MODE_VARY, ""), FIN: (MODE_VARY, ""),
        EDGE: (MODE_MATCH, FIN), CTRY: (MODE_SHARED, "")}


def test_dialog_blocks_and_names_incomplete_circular_and_incompatible_matches(mt):
    dialog = _dialog(mt, ["MT1"])
    depth, width = _row(dialog, "Depth"), _row(dialog, "Width")
    _set_mode(depth, MODE_MATCH)                                       # no source chosen yet
    dialog.generate_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted and "choose the property" in dialog.error.text()
    assert "choose the property" in depth.item.text(3)
    depth.source_box.setCurrentIndex(depth.source_box.findData(W))
    _set_mode(width, MODE_MATCH)                                       # Width -> Depth -> Width
    width.source_box.setCurrentIndex(width.source_box.findData(D))
    dialog.generate_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted and "circular" in dialog.error.text()
    assert "circular" in depth.item.text(3) and "circular" in width.item.text(3)
    _set_mode(width, MODE_VARY)                                        # break the cycle: accepted
    dialog.generate_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    incompatible = _dialog(mt, ["MT1"])
    finish, depth = _row(incompatible, "Finish"), _row(incompatible, "Depth")
    _set_mode(finish, MODE_MATCH)                                      # Finish F1..F3 vs Width 800..1200: no common value
    finish.source_box.setCurrentIndex(finish.source_box.findData(W))
    incompatible.generate_button.click()
    assert incompatible.result() != QDialog.DialogCode.Accepted and "no value equals" in finish.item.text(3)


def test_dialog_allows_pinning_a_shared_property_and_refuses_a_pin_an_article_does_not_offer():
    merged = merge_descriptions([_description("A", {"Colour": ["R", "G"]}), _description("B", {"Colour": ["R", "B"]})])
    dialog = PropertyVariationDialog(merged, ["A", "B"])
    row = dialog.rows[0]
    row.value_box.setCurrentIndex(row.value_box.findData("G"))
    assert row.item.text(3).startswith("Colour: value 'G' is not offered by B")
    dialog.generate_button.click()
    assert dialog.result() != QDialog.DialogCode.Accepted and "not offered by B" in dialog.error.text()
    row.value_box.setCurrentIndex(row.value_box.findData("R"))
    dialog.generate_button.click()
    assert dialog.rules() == [PropertyRule("C:Colour", MODE_FIXED, "R")]


def test_grouping_does_not_change_what_is_generated(mt):
    """The rules the grouped dialog returns are exactly build_rules() of the same choices, in model order."""
    dialog = _dialog(mt, ["MT1"])
    _set_mode(_row(dialog, "Width"), MODE_VARY)
    _set_mode(_row(dialog, "Finish"), MODE_VARY)
    dialog.generate_button.click()
    merged = merge_descriptions([mt.describe("MT1")])
    expected = build_rules(merged, {**initial_choices(merged), W: VARY, D: VARY, H: VARY, FIN: VARY})
    assert sorted(dialog.rules(), key=lambda r: r.key) == sorted(expected, key=lambda r: r.key)
    assert _finals(_generate(mt, ["MT1"], dialog.rules())) == _finals(_generate(mt, ["MT1"], expected))


def test_cancel_rejects_and_yields_no_rules(mt):
    dialog = _dialog(mt, ["MT1"])
    dialog.cancel_button.click()
    assert dialog.result() == QDialog.DialogCode.Rejected and dialog.rules() == []


# ------------------------------------------------------------------- Match (engine)
def _vm(sku):
    return {n: v for _, n, v, _ in sku.values}


def test_match_follows_a_varying_property_and_adds_no_dimension(mt):
    """Width, Finish vary; Depth follows Width, Edge follows Finish; Country is shared."""
    rules = _mt_rules(Width=MODE_VARY, Depth=("match", "Width"), Height=MODE_SHARED, Finish=MODE_VARY,
                      Edge=("match", "Finish"), Country=MODE_SHARED)
    outcome = _generate(mt, ["MT1"], rules)
    assert len(outcome.skus) == 3 * 3 - 1                           # Width x Finish, minus F3 with Width 800 (relation)
    assert {(_vm(s)["Width"], _vm(s)["Finish"]) for s in outcome.skus} == {
        (w, f) for w in ("800", "1000", "1200") for f in ("F1", "F2", "F3") if not (w == "800" and f == "F3")}
    for sku in outcome.skus:
        v = _vm(sku)
        assert v["Depth"] == v["Width"] and v["Edge"] == v["Finish"]    # the underlying value, in every configuration
        assert v["Country"] != "G" or v["Width"] == "1200"             # shared value still respects its relation
    assert len({_vm(s)["Country"] for s in outcome.skus}) >= 3          # and is distributed, not locked
    assert outcome.warnings == []


def test_match_follows_a_shared_property_and_stays_with_its_assigned_value(mt):
    """Width is shared (distributed); Depth follows it; only Finish varies, so there are 3 SKUs."""
    rules = _mt_rules(Width=MODE_SHARED, Depth=("match", "Width"), Height=MODE_SHARED, Finish=MODE_VARY,
                      Edge=MODE_SHARED, Country=MODE_SHARED)
    outcome = _generate(mt, ["MT1"], rules)
    assert len(outcome.skus) == 3                                     # Depth did not multiply the varying space
    assert all(_vm(s)["Depth"] == _vm(s)["Width"] for s in outcome.skus)
    assert len({_vm(s)["Width"] for s in outcome.skus}) >= 2            # distributed across the SKUs
    f3 = next(s for s in outcome.skus if _vm(s)["Finish"] == "F3")
    assert _vm(f3)["Width"] != "800" and _vm(f3)["Depth"] != "800"     # F3's relation filters both


def test_match_chains_resolve_through_every_link(mt):
    rules = _mt_rules(Width=MODE_VARY, Depth=("match", "Width"), Height=("match", "Depth"), Finish=MODE_SHARED,
                      Edge=MODE_SHARED, Country=MODE_SHARED)
    outcome = _generate(mt, ["MT1"], rules)
    assert len(outcome.skus) == 3
    assert all(_vm(s)["Width"] == _vm(s)["Depth"] == _vm(s)["Height"] for s in outcome.skus)
    shared_root = _mt_rules(Width=MODE_SHARED, Depth=("match", "Width"), Height=("match", "Depth"), Finish=MODE_VARY,
                            Edge=MODE_SHARED, Country=MODE_SHARED)
    outcome = _generate(mt, ["MT1"], shared_root)                      # a chain whose root is shared
    assert len(outcome.skus) == 3 and all(_vm(s)["Width"] == _vm(s)["Depth"] == _vm(s)["Height"] for s in outcome.skus)


def test_match_follows_a_hand_pinned_source(mt):
    rules = _mt_rules(Width=MODE_VARY, Depth=("match", "Width"))
    rules[0] = PropertyRule(W, MODE_FIXED, "1000")
    outcome = _generate(mt, ["MT1"], rules)
    assert {(_vm(s)["Width"], _vm(s)["Depth"]) for s in outcome.skus} == {("1000", "1000")}


def test_circular_and_self_matches_are_detected_and_refused(mt):
    cycle = [PropertyRule(D, MODE_MATCH, source=W), PropertyRule(W, MODE_MATCH, source=D)]
    assert match_cycle(cycle) == [D, W, D] or match_cycle(cycle) == [W, D, W]
    assert match_cycle([PropertyRule(D, MODE_MATCH, source=D)]) == [D, D]
    assert match_cycle([PropertyRule(D, MODE_MATCH, source=W), PropertyRule(H, MODE_MATCH, source=D)]) == []
    with pytest.raises(GenerationError, match="Circular matching"):
        _generate(mt, ["MT1"], cycle)
    with pytest.raises(GenerationError, match="needs a source"):
        _generate(mt, ["MT1"], [PropertyRule(D, MODE_MATCH)])
    merged = merge_descriptions([mt.describe("MT1")])
    problems = match_problems(merged, cycle, ["MT1"])
    assert {p.key for p in problems} == {D, W} and all("circular" in p.message for p in problems)


def test_incompatible_matches_are_reported_not_generated(tmp_path):
    # no value of Depth equals a value of Width
    gen = _match_range(tmp_path, depth_values=("A", "B"), name="bad")
    outcome = _generate(gen, ["MT1"], _mt_rules(Width=MODE_VARY, Depth=("match", "Width")))
    assert outcome.skus == []
    assert any("no value of Depth equals a value of Width" in w and "not generated" in w for w in outcome.warnings)
    merged = merge_descriptions([gen.describe("MT1")])
    assert [p.key for p in match_problems(merged, _mt_rules(Depth=("match", "Width")), ["MT1"])] == [D]
    # a source the article does not offer
    outcome = _generate(gen, ["MT1"], [PropertyRule(D, MODE_MATCH, source="MT_ATTRIBUTE:Nope")])
    assert outcome.skus == [] and any("does not offer it" in w for w in outcome.warnings)


def test_a_partly_overlapping_match_skips_the_unmatched_values_and_says_so(tmp_path):
    gen = _match_range(tmp_path, depth_values=("800", "1000"), name="part")        # Depth has no 1200
    outcome = _generate(gen, ["MT1"], _mt_rules(Width=MODE_VARY, Depth=("match", "Width")))
    assert {_vm(s)["Width"] for s in outcome.skus} == {"800", "1000"}
    assert any("1200" in w and "not offered by Depth" in w for w in outcome.warnings)


def test_match_rules_for_properties_an_article_does_not_offer_are_ignored(generator):
    """CHAIR1 does not offer the matched property at all: the rule does not apply, nothing fails."""
    rules = [PropertyRule(SIZE, MODE_VARY), PropertyRule("MT_ATTRIBUTE:Depth", MODE_MATCH, source="MT_ATTRIBUTE:Width")]
    outcome = _generate(generator, ["CHAIR1"], rules)
    assert not any("Depth" in w for w in outcome.warnings)
    assert _finals(outcome) == CHAIR1_FINALS                      # Material has no rule and varies, as before


def test_empty_results_with_matches_are_explained(mt):
    rules = _mt_rules(Width=MODE_FIXED, Depth=("match", "Width"))
    rules[0] = PropertyRule(W, MODE_FIXED, "800")
    rules.append(PropertyRule(FIN, MODE_FIXED, "F3"))                  # F3 is forbidden with Width 800
    outcome = _generate(mt, ["MT1"], rules)
    assert outcome.skus == []
    assert pinned_article_warnings(["MT1"], outcome, rules)[0].startswith("MT1: no valid configuration")


# ----------------------------------------- fabric: vary expansion and the automatic reduction
def _fabric(tmp_path):
    from tests.ocd_engine.test_ocd_fabric_override import build
    gen = OcdArticleGenerator(build(tmp_path))
    merged = merge_descriptions([gen.describe("FO1")])
    return gen, {p.name: p.key for p in merged}, merged


def _cover_shade(sku):
    v = _vals(sku)
    return v["Cover"], v["Shade"]


def test_a_varied_fabric_colour_keeps_all_its_valid_values_not_only_the_default_one(tmp_path):
    """Regression: the automatic one-colour reduction used to hide the values of a property ticked as Vary."""
    gen, keys, merged = _fabric(tmp_path)
    assert {v.value for p in merged if p.name == "Shade" for v in p.values} == {"A1", "A2", "A3", "B1", "B2"}

    def rules(**choices):
        return build_rules(merged, {**initial_choices(merged), **{keys[k]: c for k, c in choices.items()}})

    only_shade = _generate(gen, ["FO1"], rules(Shade=VARY, Cover=Choice(value="A")))
    assert {_cover_shade(s) for s in only_shade.skus} == {("A", "A1"), ("A", "A2"), ("A", "A3")}
    assert len(only_shade.skus) == 3                                # Care and Grade are shared: no multiplication
    assert any("varied by choice" in n for n in only_shade.fabric_notes)
    both = _generate(gen, ["FO1"], rules(Shade=VARY, Cover=VARY))
    assert {_cover_shade(s) for s in both.skus} == {("A", "A1"), ("A", "A2"), ("A", "A3"), ("B", "B1"), ("B", "B2")}
    assert both.invalid == 0 and len(both.skus) == 5


def test_a_shared_fabric_colour_keeps_the_automatic_one_colour_per_type(tmp_path):
    gen, keys, merged = _fabric(tmp_path)
    rules = build_rules(merged, {**initial_choices(merged), keys["Cover"]: VARY})
    outcome = _generate(gen, ["FO1"], rules)
    assert {_cover_shade(s) for s in outcome.skus} == {("A", "A1"), ("B", "B1")}      # the engine's default colour
    assert len(outcome.skus) == 2                                                     # Care/Grade/Shade did not multiply


def test_without_any_rule_the_automatic_fabric_reduction_is_unchanged(tmp_path):
    gen, _, _ = _fabric(tmp_path)
    outcome = gen.generate(["FO1"], [], price=False)               # legacy "no rules": everything varies, as before
    assert len(outcome.skus) == 8 and {_cover_shade(s)[1] for s in outcome.skus} == {"A1", "B1"}


# ----------------------------------------------------- Must shared-value coverage
def test_shared_must_values_are_prioritized_without_multiplying_skus(ctry):
    merged, base_rules = _rules(ctry, ["CTRY1"], CT__Size=VARY, CT__Finish=VARY)
    country = next(p for p in merged if p.name == "Country")
    choices = initial_choices(merged)
    choices[next(p.key for p in merged if p.name == "Size")] = VARY
    choices[next(p.key for p in merged if p.name == "Finish")] = VARY
    choices[country.key] = Choice(must_values=("G", "F"))
    rules = build_rules(merged, choices)
    outcome = _generate(ctry, ["CTRY1"], rules)
    assert len(outcome.skus) == 24  # only Size x Finish vary; Must coverage does not add SKUs
    values = {_vals(s)["Country"] for s in outcome.skus}
    assert "G" in values and "F" in values
    assert not any("Must value(s) not covered" in warning for warning in outcome.warnings)


def test_shared_must_coverage_reports_values_that_constraints_prevent(ctry):
    merged, _ = _rules(ctry, ["CTRY1"])
    country = next(p for p in merged if p.name == "Country")
    rules = build_rules(merged, {**initial_choices(merged), country.key: Choice(must_values=("G", "Z"))})
    outcome = _generate(ctry, ["CTRY1"], rules)
    assert any("Must value(s) not covered" in warning and "Z" in warning for warning in outcome.warnings)


def test_shared_setting_dropdown_contains_checkable_must_values_and_pin_choices(ctry):
    merged = merge_descriptions([ctry.describe("CTRY1")])
    dialog = PropertyVariationDialog(merged, ["CTRY1"])
    country = _row(dialog, "Country")
    menu = country.setting_button.menu()
    actions = menu.actions()
    assert actions[0].text().startswith("Distribute across")
    pin_menu = actions[1].menu()
    assert pin_menu is not None and pin_menu.actions()
    must_actions = actions[3:]
    assert must_actions and all(action.isCheckable() and not action.isChecked() for action in must_actions)
    must_actions[0].setChecked(True)
    assert country.must_values
    assert dialog.choices()[country.prop.key].must_values == tuple(sorted(country.must_values))
    # Pin selection remains available as a submenu, independent of Must checkboxes.
    pin_menu.actions()[0].trigger()
    assert country.value_box.currentData() == country.prop.values[0].value
    assert dialog.choices()[country.prop.key].must_values == ()
    menu.actions()[0].trigger()
    assert dialog.choices()[country.prop.key].must_values
