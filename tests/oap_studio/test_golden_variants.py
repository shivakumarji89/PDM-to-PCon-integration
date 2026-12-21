"""Validator vs the observed Create OAP behaviour (inventory section 4). No golden files needed:
the table below records the observed outcome; where the tool was lax the validator is deliberately stricter."""
import pytest

from models.oap_studio.model import VarCodeType
from services.oap_studio.allocators import OapIdAllocator
from services.oap_studio.validator import ProjectValidator
from tests.oap_studio.helpers import ocd, project, with_type

E, P, N = VarCodeType.EXPR, VarCodeType.PVC, VarCodeType.NONE


def codes(p):
    return ProjectValidator(p).validate().codes()


def test_n21_none_with_variant_matches_tool_error():
    p = project()
    with_type(p, "T", ocd(), var=N, variant="x")
    assert "OAP-VAR-NONE-TEXT" in codes(p)


@pytest.mark.parametrize("vt", [E, P])
def test_g01_variants_with_text_accepted_like_tool(vt):
    p = project()
    with_type(p, "T", ocd(), var=vt, variant="A=1")
    assert codes(p) == []


def test_g05f_same_article_two_types_same_variant_tool_lax_validator_strict():
    p = project()
    with_type(p, "T1", ocd(), var=E, variant="a")
    with_type(p, "T2", ocd(), var=E, variant="a")
    assert "OAP-KEY-DUP" in codes(p)


def test_g05g_article_twice_in_type_tool_lax_validator_strict():
    p = project()
    with_type(p, "T", ocd(), ocd())
    assert "OAP-KEY-DUP" in codes(p)


def test_g05c_case_only_names_tool_lax_validator_strict():
    ids = OapIdAllocator()
    ids.allocate("type", "type", "Table")
    assert ids.allocate("type", "type", "table").findings[0].code == "OAP-ID-CASE"


def test_g05a_duplicate_type_name_matches_tool_error():
    ids = OapIdAllocator()
    ids.allocate("type", "type", "T", owner="1")
    assert ids.allocate("type", "type", "T", owner="2").findings[0].code == "OAP-ID-DUP"


@pytest.mark.parametrize("ch", [";", '"', "/", "\t", " ", "ö"])
def test_g05d_special_characters_tool_writes_them_validator_blocks(ch):
    assert OapIdAllocator().allocate("type", "type", f"a{ch}b").findings[0].code == "OAP-ID-CHARS"


def test_n01_empty_type_tool_accepts_validator_warns():
    p = project()
    p.add_type("T")
    r = ProjectValidator(p).validate()
    assert r.codes() == ["OAP-TYPE-EMPTY"] and r.can_generate


def test_n10_empty_manufacturer_tool_accepts_validator_blocks():
    from models.oap_studio.model import OcdKey
    p = project()
    p.add_article(OcdKey("", "LS", "W1"))
    assert "OAP-ART-NOKEY" in codes(p)
