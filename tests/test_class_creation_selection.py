from types import SimpleNamespace

from services.engineering.engineering_class_service import EngineeringClassService
from services.class_creation_selection_service import (
    build_class_creation_scope,
    classes_for_article,
)


def _snapshot():
    prop = SimpleNamespace(id="p1", values=[SimpleNamespace(id="pv1"), SimpleNamespace(id="pv2")])
    option = SimpleNamespace(id="o1", values=[SimpleNamespace(id="ov1")])
    return SimpleNamespace(
        product=SimpleNamespace(category="Desk", range_name="Desk"),
        articles=[
            SimpleNamespace(id="a1", product_id="prod1"),
            SimpleNamespace(id="a2", product_id="prod2"),
        ],
        properties=[prop],
        property_values=[
            SimpleNamespace(id="pv1", property_id="p1"),
            SimpleNamespace(id="pv2", property_id="p1"),
        ],
        options=[option],
        option_values=[SimpleNamespace(id="ov1", option_id="o1")],
        article_property_value_ids={"a1": ["pv1"], "a2": ["pv2"]},
        product_property_value_ids={},
        product_option_value_ids={"prod1": ["ov1"], "prod2": []},
        product_range={"prod1": "Desks", "prod2": "Screens"},
        attribute_range={"p1": ["Desks"]},
        article_sets=[],
        split_classes_by_group=False,
        class_group_basis="range",
    )


def test_scope_for_one_article_contains_only_its_properties_and_options():
    scope = build_class_creation_scope(_snapshot(), {"a1"})
    assert scope.article_ids == frozenset({"a1"})
    assert scope.property_ids == frozenset({"p1"})
    assert scope.property_value_ids == {"p1": frozenset({"pv1"})}
    assert scope.option_ids == frozenset({"o1"})
    assert scope.option_value_ids == {"o1": frozenset({"ov1"})}
    assert scope.product_ranges == frozenset({"Desks"})


def test_scope_for_multiple_articles_unions_their_values_and_ranges():
    scope = build_class_creation_scope(_snapshot(), {"a1", "a2"})
    assert scope.article_ids == frozenset({"a1", "a2"})
    assert scope.property_value_ids == {"p1": frozenset({"pv1", "pv2"})}
    assert scope.option_value_ids == {"o1": frozenset({"ov1"})}
    assert scope.product_ranges == frozenset({"Desks", "Screens"})


def test_classes_for_article_keeps_only_related_class_assignments():
    snapshot = _snapshot()
    attribute = SimpleNamespace(
        id="c1", name="Desk_Attribute",
        properties=[
            SimpleNamespace(property_id="p1"),
            SimpleNamespace(property_id="p2"),
        ],
    )
    options = SimpleNamespace(
        id="c2", name="Desk_Options",
        properties=[SimpleNamespace(property_id="o1")],
    )
    unrelated = SimpleNamespace(
        id="c3", name="Desk_Attribute",
        properties=[SimpleNamespace(property_id="p2")],
    )
    selected = classes_for_article(snapshot, [attribute, options, unrelated], "a1")
    assert [c.id for c in selected] == ["c1", "c2"]
    assert [a.property_id for a in selected[0].properties] == ["p1"]

def test_scope_uses_selected_article_set_coverage_for_derived_properties():
    snapshot = _snapshot()
    snapshot.article_sets = [
        SimpleNamespace(
            article_ids=["a1", "a2"],
            properties=[
                SimpleNamespace(
                    id="p_model_suffix",
                    values=[
                        SimpleNamespace(id="suffix-a1", article_ids=["a1"]),
                        SimpleNamespace(id="suffix-a2", article_ids=["a2"]),
                    ],
                )
            ],
            options=[],
        )
    ]
    scope = build_class_creation_scope(snapshot, {"a2"})
    assert "p_model_suffix" in scope.property_ids
    assert scope.property_value_ids["p_model_suffix"] == frozenset({"suffix-a2"})

def test_article_set_value_coverage_overrides_product_wide_menu_for_base_scope():
    snapshot = _snapshot()
    # PDM product values are the full menu (two values), while the derived
    # ArticleSet records that only pv1 is carried by a1.
    snapshot.product_property_value_ids = {"prod1": ["pv1", "pv2"]}
    snapshot.article_property_value_ids = {}
    snapshot.article_sets = [
        SimpleNamespace(
            article_ids=["a1", "a2"],
            properties=[
                SimpleNamespace(
                    id="p1",
                    values=[
                        SimpleNamespace(id="pv1", article_ids=["a1"]),
                        SimpleNamespace(id="pv2", article_ids=["a2"]),
                    ],
                )
            ],
            options=[],
        )
    ]

    one_article = build_class_creation_scope(snapshot, {"a1"})
    both_articles = build_class_creation_scope(snapshot, {"a1", "a2"})

    assert one_article.property_ids == frozenset({"p1"})
    assert one_article.property_value_ids["p1"] == frozenset({"pv1"})
    assert both_articles.property_ids == frozenset({"p1"})
    assert both_articles.property_value_ids["p1"] == frozenset({"pv1", "pv2"})


def test_article_set_coverage_keeps_an_empty_membership_for_selected_article():
    snapshot = _snapshot()
    snapshot.product_property_value_ids = {"prod1": ["pv1", "pv2"]}
    snapshot.article_property_value_ids = {}
    snapshot.article_sets = [
        SimpleNamespace(
            article_ids=["a1", "a2"],
            properties=[
                SimpleNamespace(
                    id="p1",
                    values=[
                        SimpleNamespace(id="pv1", article_ids=["a2"]),
                        SimpleNamespace(id="pv2", article_ids=["a2"]),
                    ],
                )
            ],
            options=[],
        )
    ]

    scope = build_class_creation_scope(snapshot, {"a1"})

    assert scope.property_ids == frozenset()
    assert "p1" not in scope.property_value_ids

def test_base_article_class_groups_keep_property_specific_article_set_values():
    snapshot = _snapshot()
    snapshot.product_property_value_ids = {"prod1": ["pv1", "pv2"]}
    snapshot.article_property_value_ids = {}
    snapshot.article_sets = [
        SimpleNamespace(
            article_ids=["a1", "a2"],
            properties=[
                SimpleNamespace(
                    id="p1",
                    values=[
                        SimpleNamespace(id="pv1", article_ids=["a1"]),
                        SimpleNamespace(id="pv2", article_ids=["a2"]),
                    ],
                )
            ],
            options=[],
        )
    ]
    snapshot.engineering = SimpleNamespace(properties=[])
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            base_code_entries=lambda _snapshot: [("a1", "BASE1"), ("a2", "BASE2")]
        )
    )

    groups = EngineeringClassService(context).base_article_groups(snapshot)
    by_name = {group.name: group for group in groups}

    assert by_name["BASE1"].property_value_ids == {"p1": frozenset({"pv1"})}
    assert by_name["BASE2"].property_value_ids == {"p1": frozenset({"pv2"})}


def test_product_range_class_groups_keep_property_specific_value_membership():
    snapshot = _snapshot()
    snapshot.engineering = SimpleNamespace(properties=[])
    snapshot.split_classes_by_group = True
    snapshot.class_group_basis = "range"
    snapshot.attribute_range = {"p1": ["Desks", "Screens"]}
    snapshot.value_range = {"pv1": ["Desks"], "pv2": ["Screens"]}
    snapshot.ignored_ranges = []
    snapshot.product_range = {}
    snapshot.product_option_value_ids = {}
    snapshot.options = []
    snapshot.class_group_names = {}

    groups = EngineeringClassService(None).resolve_class_groups(snapshot, "Desk")
    by_name = {group.name: group for group in groups}

    assert by_name["Desks"].property_value_ids == {"p1": frozenset({"pv1"})}
    assert by_name["Screens"].property_value_ids == {"p1": frozenset({"pv2"})}


def _two_property_snapshot():
    """Control Box carried by base A only, Desk Type by base B only (distinct IDs, no name rules)."""
    snapshot = _snapshot()
    snapshot.properties = [
        SimpleNamespace(id="control", values=[SimpleNamespace(id="cv1")]),
        SimpleNamespace(id="desk", values=[SimpleNamespace(id="dv1"), SimpleNamespace(id="dv2")]),
    ]
    snapshot.property_values = [
        SimpleNamespace(id="cv1", property_id="control"),
        SimpleNamespace(id="dv1", property_id="desk"),
        SimpleNamespace(id="dv2", property_id="desk"),
    ]
    snapshot.product_option_value_ids = {}
    snapshot.options = []
    snapshot.article_property_value_ids = {"a1": ["cv1", "dv1"], "a2": ["dv2"]}
    snapshot.engineering = SimpleNamespace(properties=[])
    return snapshot


def _base_service():
    context = SimpleNamespace(
        xocd_export_service=SimpleNamespace(
            base_code_entries=lambda _snapshot: [("a1", "BASE_A"), ("a2", "BASE_B")]
        )
    )
    return EngineeringClassService(context)


def test_base_group_omits_property_carried_only_by_another_base():
    by_name = {g.name: g for g in _base_service().base_article_groups(_two_property_snapshot())}

    assert set(by_name["BASE_A"].prop_ids) == {"control", "desk"}
    assert set(by_name["BASE_B"].prop_ids) == {"desk"}          # Control Box never leaks into B
    assert by_name["BASE_A"].property_value_ids == {
        "control": frozenset({"cv1"}), "desk": frozenset({"dv1"})}
    assert by_name["BASE_B"].property_value_ids == {"desk": frozenset({"dv2"})}


def test_base_group_property_values_are_split_across_bases_without_overlap():
    by_name = {g.name: g for g in _base_service().base_article_groups(_two_property_snapshot())}

    assert not (by_name["BASE_A"].property_value_ids["desk"]
                & by_name["BASE_B"].property_value_ids["desk"])


def test_unscoped_legacy_article_set_property_keeps_the_fallback():
    snapshot = _snapshot()
    snapshot.article_property_value_ids = {}
    snapshot.article_sets = [SimpleNamespace(
        article_ids=["a1"],
        # No per-value carrier lists: membership evidence is genuinely unavailable.
        properties=[SimpleNamespace(id="p_legacy", values=[SimpleNamespace(id="x", article_ids=[])])],
        options=[],
    )]

    assert "p_legacy" in build_class_creation_scope(snapshot, {"a1"}).property_ids


def test_article_set_property_listed_without_any_value_does_not_add_the_property():
    """Real ArticleSets list every class property, including ones with no values/carriers. That is
    an empty entry, not membership: direct article links decide (Control box leaked into every base)."""
    snapshot = _snapshot()          # a1 carries only pv1 (property p1); nothing links a1 to p_other
    snapshot.article_sets = [SimpleNamespace(
        article_ids=["a1"],
        properties=[SimpleNamespace(id="p_other", values=[])],
        options=[],
    )]

    scope = build_class_creation_scope(snapshot, {"a1"})

    assert scope.property_ids == frozenset({"p1"})
    assert "p_other" not in scope.property_value_ids


def test_base_groups_do_not_inherit_empty_article_set_properties():
    snapshot = _two_property_snapshot()
    snapshot.article_sets = [SimpleNamespace(
        article_ids=["a1", "a2"],
        properties=[SimpleNamespace(id="control", values=[]), SimpleNamespace(id="desk", values=[])],
        options=[],
    )]

    by_name = {g.name: g for g in _base_service().base_article_groups(snapshot)}

    assert set(by_name["BASE_B"].prop_ids) == {"desk"}              # Control Box stays out of B
    assert set(by_name["BASE_A"].prop_ids) == {"control", "desk"}
