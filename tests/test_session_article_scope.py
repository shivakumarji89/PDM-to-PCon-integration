"""Session article scope: BOM component-only articles are not session articles.

The rule (see ``services/session_article_scope.py``) is pinned on the pure
function first, then through both real load paths against an in-memory PDM.
"""
from types import SimpleNamespace as NS

from models.article import Article
from models.product import Product
from services.session_article_scope import component_only_ids, filter_session_articles
from tests.test_family_load_performance import FakeFamilyRepo, make_service


def art(i, code, product):
    return Article(id=str(i), code=code, product_id=str(product))


def bom(**parents):
    return {
        pid: [{"sub_item": c, "quantity": 1, "sequence": str(n)}
              for n, c in enumerate(codes)]
        for pid, codes in parents.items()
    }


# -- pure rule ---------------------------------------------------------------
def test_component_only_product_articles_are_dropped_family_kept():
    arts = [art(1, "SUPER.1", 10), art(2, "COMP.A", 20), art(3, "COMP.B", 20)]
    assert component_only_ids(arts, bom(**{"1": ["COMP.A", "COMP.B"]})) == {"2", "3"}


def test_nested_descendants_dropped_sub_assembly_parent_kept():
    arts = [art(1, "ROOT", 10), art(2, "SUBASM", 20), art(3, "LEAF", 30)]
    # ROOT -> SUBASM -> LEAF. SUBASM is a BOM parent (super item), so it stays
    # for VARCOND/pricing parent resolution; the leaf below it goes.
    assert component_only_ids(arts, bom(**{"1": ["SUBASM"], "2": ["LEAF"]})) == {"3"}


def test_family_article_also_used_as_component_is_kept():
    # product 10 owns an ordinary article (FAM.1) AND FAM.2, which is also a
    # component of SUPER: it independently qualifies and must stay.
    arts = [art(1, "SUPER.1", 99), art(2, "FAM.1", 10), art(3, "FAM.2", 10),
            art(4, "COMP.A", 20)]
    assert component_only_ids(arts, bom(**{"1": ["FAM.2", "COMP.A"]})) == {"4"}


def test_cycles_and_self_references_terminate_and_keep_cycle_members():
    arts = [art(1, "A", 10), art(2, "B", 20), art(3, "C", 30)]
    assert component_only_ids(arts, bom(**{"1": ["B"], "2": ["A"], "3": ["C"]})) == set()
    # cycle hanging off a real root and a leaf: only the leaf is dropped
    arts += [art(5, "ROOT", 50), art(6, "LEAF", 60)]
    comps = bom(**{"5": ["A"], "1": ["B"], "2": ["A", "LEAF"]})
    assert component_only_ids(arts, comps) == {"6"}
    assert component_only_ids([art(1, "X", 1)], bom(**{"1": ["X"]})) == set()


def test_no_bom_or_unloaded_parent_changes_nothing():
    arts = [art(1, "A", 10), art(2, "B", 20)]
    assert component_only_ids(arts, {}) == set()
    assert component_only_ids(arts, None) == set()
    assert component_only_ids([], bom(**{"1": ["A"]})) == set()
    # parent not in the session -> its sub-items are not provably components
    assert component_only_ids(arts, bom(**{"999": ["A", "B"]})) == set()


def test_is_super_item_alone_is_not_the_rule():
    flagged = Article(id="2", code="NOTCOMP", product_id="20", is_super_item=True)
    arts = [art(1, "SUPER", 10), flagged]
    assert component_only_ids(arts, bom(**{"1": ["OTHER"]})) == set()
    plain = Article(id="3", code="COMP", product_id="30", is_super_item=False)
    assert component_only_ids(arts + [plain], bom(**{"1": ["COMP"]})) == {"3"}


def test_filter_keeps_relationship_data_whole_and_narrows_products():
    arts = [art(1, "SUPER", 10), art(2, "COMP", 20)]
    components = bom(**{"1": ["COMP"], "2": []})
    snapshot = NS(articles=list(arts), article_components=components,
                  article_property_value_ids={"1": ["v"], "2": ["v"]})
    product = NS(articles=list(arts))
    assert filter_session_articles(snapshot, [product]) == 1
    assert [a.id for a in snapshot.articles] == ["1"]
    assert [a.id for a in product.articles] == ["1"]
    assert snapshot.article_components is components
    assert components["1"][0]["sub_item"] == "COMP"
    assert snapshot.article_property_value_ids == {"1": ["v"], "2": ["v"]}


# -- real load paths ---------------------------------------------------------
def _products(repo):
    return [Product(id=p, code=f"C{p}") for p in repo._products]


def test_family_load_drops_component_only_keeps_family_and_bom_rows():
    # product 1000: SUPER + a family article (fam2) that is also a component
    # product 1001: component-only, three leaves
    repo = FakeFamilyRepo(products=2, per_product=3, components_per_item=0)
    s, _fam, fam2 = repo.by_product["1000"]
    leaves = repo.by_product["1001"]
    repo.components = [
        NS(ParentItemId=s.ItemId, SubItem=leaf.Item, Quantity=1, ComponentSequence=str(n))
        for n, leaf in enumerate(leaves)
    ] + [NS(ParentItemId=s.ItemId, SubItem=fam2.Item, Quantity=1, ComponentSequence="9")]
    products = _products(repo)
    snap = make_service(repo).load_family(products, "Fam").snapshot
    assert {a.id for a in snap.articles} == {i.ItemId for i in repo.by_product["1000"]}
    assert [c["sub_item"] for c in snap.article_components[s.ItemId]] == (
        [leaf.Item for leaf in leaves] + [fam2.Item])
    assert not products[1].articles
    # relationship maps stay whole, independent of session membership
    assert {i.ItemId for i in leaves} <= set(snap.article_property_value_ids)


def test_family_load_nested_and_cyclic_bom_terminates():
    repo = FakeFamilyRepo(products=3, per_product=1, components_per_item=0)
    root, = repo.by_product["1000"]
    sub, = repo.by_product["1001"]
    leaf, = repo.by_product["1002"]
    repo.components = [
        NS(ParentItemId=root.ItemId, SubItem=sub.Item, Quantity=1, ComponentSequence="1"),
        NS(ParentItemId=sub.ItemId, SubItem=leaf.Item, Quantity=1, ComponentSequence="1"),
        NS(ParentItemId=leaf.ItemId, SubItem=sub.Item, Quantity=1, ComponentSequence="1"),
        NS(ParentItemId=root.ItemId, SubItem=root.Item, Quantity=1, ComponentSequence="2"),
    ]
    snap = make_service(repo).load_family(_products(repo), "Nested").snapshot
    # sub and leaf are in a cycle (both parents) and stay; nothing hangs
    assert {a.id for a in snap.articles} == {root.ItemId, sub.ItemId, leaf.ItemId}
    assert set(snap.article_components) == {root.ItemId, sub.ItemId, leaf.ItemId}


def test_load_product_uses_the_same_scope():
    repo = FakeFamilyRepo(products=1, per_product=3, components_per_item=0)
    s, _other, comp = repo.by_product["1000"]
    repo.components = [NS(ParentItemId=s.ItemId, SubItem=comp.Item, Quantity=1,
                          ComponentSequence="1")]
    repo.fetch_product_items = lambda pid, connection=None: repo.by_product[str(pid)]
    repo.fetch_product_attributes = lambda *a, **k: []
    repo.fetch_product_options = lambda *a, **k: []
    repo.fetch_product_info = lambda pid, connection=None: [NS(
        ProductName="P", ProductCode="C", Status=1, NewProduct=0, IsSuperProduct=0,
        RangeName="R")]
    repo.fetch_attribute_option_dependencies = lambda *a, **k: []
    repo.fetch_option_option_dependencies = lambda *a, **k: []
    result = make_service(repo).load_product(Product(id="1000", code="C1000", name="P"))
    assert result.ok, result.message
    # SUPER and its component share a product that also owns an ordinary
    # article: the component independently qualifies and stays.
    assert {a.id for a in result.snapshot.articles} == {i.ItemId for i in repo.by_product["1000"]}
    assert result.snapshot.article_components[s.ItemId][0]["sub_item"] == comp.Item
