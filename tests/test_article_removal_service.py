from models.article import Article
from models.article_set import ArticleSet, SetAttribute, SetValue
from models.engineering import Engineering
from models.engineering_family import EngineeringFamily
from models.member_article import MemberArticle
from models.product import Product
from models.snapshot import Snapshot
from services.article_removal_service import ArticleRemovalService


def make_snapshot():
    articles = [
        Article(id="a1", product_id="p1", code="BASE-1"),
        Article(id="a2", product_id="p1", code="BASE-2"),
        Article(id="a3", product_id="p1", code="BASE-2"),
    ]
    product = Product(id="p1", articles=list(articles))
    members = [
        MemberArticle(id="m1", article_id="a1"),
        MemberArticle(id="m2", article_id="a2"),
        MemberArticle(id="m3", article_id="a3"),
    ]
    family = EngineeringFamily(id="f1", name="Family", members=members)
    snapshot = Snapshot(
        product=product,
        articles=list(articles),
        article_property_value_ids={"a1": ["v1"], "a2": ["v2"], "a3": ["v3"]},
        article_varcond_terms={"a1": [{"name": "A"}], "a2": [], "a3": []},
        article_components={"a1": [{"sub_item": "x"}], "a2": [], "a3": []},
        article_prefix_length={"a1": 4, "a2": 4, "a3": 4},
        article_class_ids={"a1": ["c1"], "a2": ["c2"], "a3": ["c2"]},
        article_code_scheme_ids={"a1": "s1", "a2": "s2", "a3": "s2"},
        base_length_overrides={"BASE-1": 4, "BASE-2": 4},
        manual_base_length_overrides={"BASE-1": 3, "BASE-2": 4},
        scope_reduced_articles={"m1": ("BASE", ""), "m2": ("BASE", ""), "m3": ("BASE", "")},
        engineering=Engineering(families=[family]),
        article_sets=[
            ArticleSet(
                id="set1",
                article_ids=["a1", "a2", "a3"],
                properties=[
                    SetAttribute(
                        id="prop1",
                        values=[
                            SetValue(id="v1", article_ids=["a1"]),
                            SetValue(id="v2", article_ids=["a2", "a3"]),
                        ],
                    )
                ],
            )
        ],
    )
    snapshot.exclusion_baseline = {"articles": list(articles)}
    return snapshot


def test_remove_multiple_articles_and_article_scoped_data():
    snapshot = make_snapshot()

    count, member_ids = ArticleRemovalService.remove(snapshot, {"a1", "a2"})

    assert count == 2
    assert member_ids == {"m1", "m2"}
    assert [article.id for article in snapshot.articles] == ["a3"]
    assert [member.article_id for member in snapshot.engineering.families[0].members] == ["a3"]
    assert [article.id for article in snapshot.product.articles] == ["a3"]
    assert set(snapshot.article_property_value_ids) == {"a3"}
    assert set(snapshot.article_varcond_terms) == {"a3"}
    assert set(snapshot.article_components) == {"a3"}
    assert set(snapshot.article_prefix_length) == {"a3"}
    assert set(snapshot.article_class_ids) == {"a3"}
    assert set(snapshot.article_code_scheme_ids) == {"a3"}
    assert snapshot.base_length_overrides == {"BASE-2": 4}
    assert snapshot.manual_base_length_overrides == {"BASE-2": 4}
    assert snapshot.scope_reduced_articles == {"m3": ("BASE", "")}
    assert snapshot.article_sets[0].article_ids == ["a3"]
    assert [v.article_ids for v in snapshot.article_sets[0].properties[0].values] == [["a3"]]
    assert [article.id for article in snapshot.exclusion_baseline["articles"]] == ["a3"]


def test_remove_last_article_drops_empty_article_set():
    snapshot = make_snapshot()

    count, member_ids = ArticleRemovalService.remove(snapshot, {"a1", "a2", "a3"})

    assert count == 3
    assert member_ids == {"m1", "m2", "m3"}
    assert snapshot.articles == []
    assert snapshot.engineering.families[0].members == []
    assert snapshot.article_sets == []


def test_remove_unknown_ids_is_noop():
    snapshot = make_snapshot()
    before = list(snapshot.articles)

    count, member_ids = ArticleRemovalService.remove(snapshot, {"missing"})

    assert count == 0
    assert member_ids == set()
    assert snapshot.articles == before
