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
