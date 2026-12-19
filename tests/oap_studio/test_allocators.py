import pytest

from models.oap_studio.model import MetatypeKey, OcdKey
from services.oap_studio import allocators as al
from services.oap_studio.allocators import OapIdAllocator, UidAllocator, UidCollisionError, suggest_legal
from tests.oap_studio.helpers import mt, ocd


# -- internal uids ------------------------------------------------------------------------------
def test_uid_is_deterministic_across_allocators():
    assert UidAllocator().allocate(ocd()) == UidAllocator().allocate(ocd())


def test_uid_stable_regardless_of_allocation_order():
    a, b = UidAllocator(), UidAllocator()
    first = [a.allocate(ocd("A")), a.allocate(ocd("B"))]
    second = [b.allocate(ocd("B")), b.allocate(ocd("A"))]
    assert first == second[::-1]


def test_uid_nfc_normalised():
    composed, decomposed = "Gr\u00f6\u00dfe", "Gro\u0308\u00dfe"
    u = UidAllocator()
    assert u.allocate(OcdKey("HM", "LS", composed)) == u.allocate(OcdKey("HM", "LS", decomposed))


def test_uid_preserves_case():
    u = UidAllocator()
    assert u.allocate(ocd("abc")) != u.allocate(ocd("ABC"))


def test_uid_kind_prefix():
    u = UidAllocator()
    assert u.allocate(ocd()).value.startswith("ocd-") and u.allocate(mt()).value.startswith("mt-")


def test_uid_length():
    assert len(UidAllocator().allocate(ocd()).value) == len("ocd-") + 16


def test_reallocating_same_key_is_idempotent_and_known():
    u = UidAllocator()
    assert not u.is_known(ocd())
    first = u.allocate(ocd())
    assert u.is_known(ocd()) and u.allocate(ocd()) == first


def test_simulated_hash_collision_raises(monkeypatch):
    u = UidAllocator()
    u.allocate(ocd("A"))
    monkeypatch.setattr(al, "uid_for", lambda key: al.ArticleUid("ocd-fixed"))
    u2 = UidAllocator()
    u2.allocate(ocd("A"))
    with pytest.raises(UidCollisionError) as exc:
        u2.allocate(ocd("B"))
    assert exc.value.code == "OAP-UID-HASH"


def test_uid_ignores_traceability_fields():
    u = UidAllocator()
    assert u.allocate(OcdKey("H", "S", "A", dataset="x")) == u.allocate(OcdKey("H", "S", "A", dataset="y"))


# -- OAP ids ------------------------------------------------------------------------------------
@pytest.mark.parametrize("role,prefix", [("type", "OAP_"), ("interactor", "IA_"), ("action", "AC_"),
                                         ("text", "TXT_"), ("image", "IMG_"), ("numtripel", "NT_"),
                                         ("propedit_class", "PE_CL_")])
def test_prefixes(role, prefix):
    assert OapIdAllocator().allocate("t", role, "X").oap_id == prefix + "X"


def test_reuse_by_same_owner_is_idempotent():
    ids = OapIdAllocator()
    assert ids.allocate("type", "type", "T").ok and ids.allocate("type", "type", "T").ok


def test_same_id_other_owner_is_duplicate():
    ids = OapIdAllocator()
    ids.allocate("type", "type", "T", owner="a")
    res = ids.allocate("type", "type", "T", owner="b")
    assert not res.ok and res.findings[0].code == "OAP-ID-DUP" and res.findings[0].blocking


def test_case_only_difference_is_error():
    ids = OapIdAllocator()
    ids.allocate("type", "type", "Table")
    res = ids.allocate("type", "type", "TABLE")
    assert res.oap_id is None and res.findings[0].code == "OAP-ID-CASE"


def test_same_name_in_different_tables_is_fine():
    ids = OapIdAllocator()
    assert ids.allocate("a", "text", "X").ok and ids.allocate("b", "text", "X").ok


@pytest.mark.parametrize("name,suggestion", [("Größe", "Groesse"), ("a;b", "a_b"), ('a"b', "a_b"), ("a/b", "a_b"),
                                             ("a\tb", "a_b"), ("a b", "a_b"), ("Café", "Cafe")])
def test_illegal_characters_blocked_with_suggestion(name, suggestion):
    res = OapIdAllocator().allocate("type", "type", name)
    f = res.findings[0]
    assert res.oap_id is None and f.code == "OAP-ID-CHARS" and f.blocking and f.suggestion == suggestion


def test_illegal_name_is_never_rewritten_or_registered():
    ids = OapIdAllocator()
    ids.allocate("type", "type", "a b")
    assert ids.allocate("type", "type", "a_b").ok


def test_trailing_space_is_an_error():
    assert OapIdAllocator().allocate("type", "type", "T ").findings[0].code == "OAP-ID-CHARS"


def test_empty_name_is_an_error():
    assert OapIdAllocator().allocate("type", "type", "").findings[0].code == "OAP-ID-CHARS"


def test_hyphen_and_underscore_allowed():
    assert OapIdAllocator().allocate("type", "type", "a-b_c9").oap_id == "OAP_a-b_c9"


def test_suggest_legal_is_pure():
    assert suggest_legal("ok_name") == "ok_name"
