"""Our own translation of the golden configurations into ``OapProject`` + ``OapDesign`` fixtures.

The inputs are written by hand from the (own) ``config_oap.py`` files used to collect the references; they
contain no vendor data. Expected outputs live in ``$OAP_GOLDEN_DIR/out/<case>/`` (outside git).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from models.oap_studio.design import (ImageSize, OapDesign, SymbolSize, SymbolType, TextRow, symbol)
from models.oap_studio.model import (LanguageSettings, MetatypeKey, OapProject, OcdKey, VarCodeType)

A, E, M, L = SymbolType, SymbolType, SymbolType, SymbolSize
S_SMALL, S_MED, S_LARGE = SymbolSize.SMALL, SymbolSize.MEDIUM, SymbolSize.LARGE


@dataclass
class Case:
    project: OapProject
    design: OapDesign
    oam_resolver: Callable | None = None
    #: expected-output renames (golden id -> our id) for the documented legitimate differences
    rename: dict[str, str] = field(default_factory=dict)
    #: tables whose rows are not compared (documented reason)
    skip_tables: dict[str, str] = field(default_factory=dict)
    #: golden rows our engine deliberately does not produce (stem -> rows), with the reason in ``notes``
    drop_expected: dict[str, list] = field(default_factory=dict)
    #: issue codes the engine must report for this (spec-violating) reference configuration
    expected_issues: frozenset[str] = frozenset()
    notes: str = ""


def make_project(man="man", series="series", languages=("en", "de"), mode="CreateMissing") -> OapProject:
    return OapProject("golden", "golden", man, series, languages=LanguageSettings(tuple(languages), mode))


def ocd_type(p: OapProject, type_name="SE_Table", nr="123456", man="MN", series="SERIES") -> None:
    art = p.add_article(OcdKey(man, series, nr))
    p.add_type(type_name)
    p.bind(type_name, art.uid)


def mt_type(p: OapProject, type_name="LS_Desk", mt="MT_LS_Desk") -> None:
    art = p.add_article(MetatypeKey("hmx", "layout_studio", mt))
    p.add_type(type_name)
    p.bind(type_name, art.uid)


def simple(type_name="SE_Table") -> tuple[OapProject, OapDesign]:
    p = make_project()
    ocd_type(p, type_name)
    return p, OapDesign()


def pos(d: OapDesign, ia, x=0, y=0, z=1) -> None:
    d.set_position(ia, x, y, z)


# -- the 21 base runs ---------------------------------------------------------------------------------

def case_01() -> Case:
    p, d = simple()
    ia = d.add_interactor("DrawRed", E.MATERIAL, S_SMALL, [d.add_no_action("DoNothing")])
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_02() -> Case:
    p = make_project("hmx", "layout_studio")
    mt_type(p)
    d = OapDesign()
    ia = d.add_interactor("DrawRed", E.MATERIAL, S_SMALL, [d.add_no_action("DoNothing")])
    d.assign_interactor("LS_Desk", ia)
    return Case(p, d)


def case_04() -> Case:
    p, d = simple()
    ia = d.add_interactor("MakeBlue", A.DELETE, S_SMALL, [d.add_prop_change("MakeBlue", "Color", symbol("Blue"))])
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_05() -> Case:
    p = make_project(languages=("de", "en", "en-US", "es", "fr"), mode="RemoveUnknown")
    ocd_type(p)
    d = OapDesign()
    ia, ch = d.add_choicelist_interactor("MyActions")
    d.add_choice_item(ch, d.add_no_action("Act1"), "my_favourite_text")
    d.add_choice_item(ch, d.add_no_action("Act2"), "Width")
    d.add_choice_item(ch, d.add_no_action("Act3"), "800")
    d.set_language_mode("", "Full")
    d.existing_text_rows = [TextRow("TXT_Width", "de", "Breite"), TextRow("TXT_Width", "es", "Ancho"),
                            TextRow("TXT_Width", "fr", "Largeur"), TextRow("TXT_800", "en-US", "31.5 in"),
                            TextRow("TXT_obsolete", "de", "Veraltet")]
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_06() -> Case:
    p, d = simple()
    ia, ch = d.add_choicelist_interactor("MyActions")
    tile = ImageSize("tile_medium")
    d.add_choice_item(ch, d.add_no_action("ActImg1"), None, d.add_image_set("my_favourite_img", tile))
    d.add_choice_item(ch, d.add_no_action("ActImg2"), None, d.add_image_set("my_lang_img", tile, ("en", "de")))
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def _calls(d: OapDesign):
    class Ctx:
        def __init__(self, cls, obj="self", basename=None):
            self.cls, self.obj, self.basename = cls, obj, basename

        def call(self, method, *args, **kw):
            return d.method_call(self.cls, method, args, obj=self.obj, basename=self.basename, **kw)

    return Ctx


def case_07() -> Case:
    p, d = simple()
    C = _calls(d)
    go = C("::ofml::go::GoMetaType")
    mpg = C("::man::series::MyPlanningGroup", basename="MyPlanningGroup")
    gpg = C("::man::series::MyPlanningGroup", "parent", basename="getPlanningGroup")
    my = C("::man::series::MyClass")
    ia = d.add_interactor("ShowIfWide", E.EDIT, S_SMALL, condition=mpg.call("getWidth").expr() + " > 800")
    ia2 = d.add_interactor("ShowIfFatherWide", E.EDIT, S_SMALL, condition=gpg.call("getWidth").expr() + " > 800")
    a1 = go.call("getWidth").expr()
    a2 = go.call("getPropValue", symbol("Width")).expr()
    a3 = go.call("myStaticFunc", symbol("Arg1"), 400, call_type="Class").expr()
    ia.actions += [my.call("doSomething").action_id,
                   go.call("setPropValue", symbol("MyProp"), symbol("MyValue")).action_id,
                   my.call("myStaticFunc", symbol("Arg1"), call_type="Class").action_id]
    ia2.actions.append(d.add_no_action("Dummy").id)
    pos(d, ia)
    pos(d, ia2)
    dbg = d.add_message_interactor("Dbg", "msg_Dbg")
    dbg.condition = a1 + " > 0 and " + a2 + " != 0 and " + a3 + " == 1"
    d.assign_interactor("SE_Table", ia)
    d.assign_interactor("SE_Table", ia2)
    return Case(p, d)


def _sibling(d, name, package, article, ia_name=None):
    return d.add_create_obj(name, "parent", art_spec_mode="Explicit", package=package, article=article,
                            pos_rot_mode="DataDefined", arg1="OB_self", arg2="ApSE_R")


def case_08() -> Case:
    p, d = simple()
    ia = d.add_interactor("AddNeighborR", A.ADD, S_LARGE, [_sibling(d, "MyNewObject", "::man::series", "123456")])
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_08_mt() -> Case:
    p = make_project("hmx", "layout_studio")
    mt_type(p)
    d = OapDesign()
    ia = d.add_interactor("AddNeighborR", A.ADD, S_LARGE, [_sibling(d, "MyNewObject", "::hmx::layout_studio", "GEPBE")])
    pos(d, ia)
    ia2, ch = d.add_choicelist_interactor("AddNeighborList")
    for art in ("GEPBP", "GEPBE", "GEPSP", "GEPSE"):
        d.add_choice_item(ch, _sibling(d, "Add_" + art, "::hmx::layout_studio", art), art, condition="GWidth == 1000")
    pos(d, ia2)
    d.assign_interactor("LS_Desk", ia)
    d.assign_interactor("LS_Desk", ia2)
    return Case(p, d)


def case_10() -> Case:
    p, d = simple()
    ia_add = d.add_propedit_interactor("AddAttach", "Add", ["GSE_Attach"], [], symbol_type=A.ADD)
    ia_add.condition = "GSE_Attach == @SE_None"
    pos(d, ia_add)
    ia_edit = d.add_interactor("EditAttach", E.EDIT, S_SMALL, ["AC_PE_AddAttach"], "GSE_Attach != @SE_None")
    d.share_symbol_displays(ia_edit, ia_add)
    ia_edit.actions.append(d.add_prop_change("YourActionName", "Color", symbol("Blue")).id)
    d.assign_interactor("SE_Table", ia_add)
    d.assign_interactor("SE_Table", ia_edit)
    return Case(p, d, expected_issues=frozenset({"OAP-IA-PROPEDIT-LAST"}),
                notes="reference config violates 'PropEdit2 last' (tool prints a message, exit 0)")


def case_11() -> Case:
    p, d = simple()
    C = _calls(d)
    grp = C("::xoi::xOiJointPlGroup")
    ia = d.add_interactor("Colours", A.MATERIAL, S_SMALL)
    acts = [d.add_prop_change("MakeSelfBlue", "Color", symbol("Blue"), objects=["self"]),
            d.add_prop_change("MakeTopBlue", "Color", symbol("Blue"), objects=["top"])]
    first = grp.call("firstObj")
    d.add_method_call_object("first", first)
    acts.append(d.add_prop_change("MakeFirstBlue", "Color", symbol("Blue"), objects=["first"]))
    nb_l = grp.call("neighbor", first.expr(), symbol("L")).expr()
    nb_r = grp.call("neighbor", first.expr(), symbol("R")).expr()
    ia.actions += [a.id for a in acts]
    ia.condition = nb_l + " != 0 and " + nb_r + " != 0"
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    import hashlib

    def ours(*args):
        return hashlib.sha256(",".join(args).encode("utf-8")).hexdigest()[:16]
    r_args, l_args = (first.expr(), symbol("R")), (first.expr(), symbol("L"))
    return Case(p, d, rename={"3b18eb22f67ff760": ours(*r_args), "dc195fa5ce6e2afc": ours(*l_args)},
                notes="hash suffix of nested method calls: reference hash function is not reproducible")


def case_12() -> Case:
    p, d = simple()
    ia = d.add_interactor("Three", E.EDIT, S_SMALL, [d.add_no_action("Three_NA")])
    d.set_position(ia, 0.1, 1.0, 0.5)
    d.make_3d(ia.symbol_displays[0], "FrontView", "120", "X")
    back = d.add_symbol_display(ia, d.add_numtripel("Back", 0.1, 1.0, -0.5))
    d.make_3d(back, "RearView", "120", "X")
    ia2 = d.add_interactor("Three360", E.EDIT, S_SMALL, [d.add_no_action("Three360_NA")])
    d.set_position(ia2, 0, 0, 0)
    d.make_3d(ia2.symbol_displays[0], "TopView", "360", "X")
    d.assign_interactor("SE_Table", ia)
    d.assign_interactor("SE_Table", ia2)
    return Case(p, d)


def case_13() -> Case:
    p, d = simple()
    ia = d.add_interactor("SplitIA", E.EDIT, S_SMALL, [d.add_no_action("SplitIA_NA")])
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_14() -> Case:
    p, d = simple()
    ia = d.add_interactor("PlayVideo", A.VIDEO, S_LARGE, [d.add_show_media("PlayVideo", "YouTube", "dQw4w9WgXcQ")])
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_15() -> Case:
    p, d = simple()
    ac = d.add_dim_change("DimChange", "X", "Width", "0.001", "0.001")
    d.add_dim_change_entry(ac, "Z", "Depth", "0.001", "0.001")
    ia = d.add_interactor("DimChange", A.START_DIM_CHANGE, S_LARGE, [ac])
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_16() -> Case:
    from models.oap_studio.design import PropEditProp
    p, d = simple()
    props = ["Depth", "Width", "Height", "Color"]
    ia0 = d.add_propedit_interactor("Edit0", "Title_Properties", props)
    ia1 = d.add_propedit_interactor("Edit1", "Title_Properties", props, state_restr="None")
    ia2 = d.add_propedit_interactor("Edit2", "Title_Properties", [
        PropEditProp("Depth", "your condition"), PropEditProp("Width", "", "Visible"),
        PropEditProp("Height", "another condition"), PropEditProp("Color")])
    ia3 = d.add_propedit_interactor("Edit3", "Title_Classes", ["Depth"], ["Dimensions"], state_restr="VisibleEditable")
    for ia in (ia0, ia1, ia2, ia3):
        pos(d, ia)
        d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_17() -> Case:
    p, d = simple()
    C = _calls(d)
    my = C("::man::series::MyClass")
    ia = d.add_message_interactor("InteractorName", "msg_Text")
    ia_dyn = d.add_dynamic_message_interactor("InteractorDyn", my.call("getDynamicMessageText"))
    msg = d.add_message("myMsg", "Text", d.add_text("msg_MessageText"))
    ac = d.add_message_action("MyMessage", msg)
    # golden uses MSG_myMsg and MSG_MyMsg (case-only difference, ERROR under decision D5): second message is
    # created as myMsg2 and the expected rows are renamed accordingly
    msg2 = d.add_message("myMsg2", "Method", my.call("getMessage").action_id)
    ac2 = d.add_message_action("MyMessage2", msg2)
    ia3 = d.add_interactor("Manual", A.ATTENTION, S_MED, [ac])
    ia4 = d.add_interactor("Manual2", A.ATTENTION, S_MED, [ac2])
    for i in (ia, ia_dyn, ia3, ia4):
        pos(d, i)
        d.assign_interactor("SE_Table", i)
    return Case(p, d, rename={"MSG_MyMsg": "MSG_myMsg2"},
                skip_tables={"message": "order and banners depend on the case-only id MSG_MyMsg/MSG_myMsg"})


def _choice_case(view="", argument="", images=None, title_text="SetColor") -> Case:
    p, d = simple()
    ch = d.add_choice("SetColor", title_text, view_type=view, argument=argument)
    for color in ("red", "green", "blue"):
        action = d.add_prop_change(color, "GSE_ColorProp", symbol(color))
        img = d.add_image_set(color, images) if images else ""
        d.add_choice_item(ch, action, f"set_{color}", img)
    ia = d.add_interactor("Colors", A.ADD, S_LARGE, [d.choice_action_id(ch)])
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


def case_18a() -> Case:
    return _choice_case()      # automatic: List


def case_18b() -> Case:
    return _choice_case("", "", ImageSize("tile_medium"))      # automatic: Tile/medium from the image size


def case_18c() -> Case:
    return _choice_case("List", "", ImageSize("list_default"))


def case_18d() -> Case:
    return _choice_case("List", "", ImageSize.custom(50, 40))


def case_18e() -> Case:
    p, d = simple()
    ia, root = d.add_choicelist_interactor("Cascade", "Cascade")
    for main, subs in (("Shelf", ("Wood", "Fabric", "Metal")), ("Color", ("Red", "Green", "Blue"))):
        child = d.add_nested_choice(root, main, main, main)
        for sub in subs:
            d.add_choice_item(child, d.add_no_action(f"{main}_{sub}"), sub)
    pos(d, ia)
    d.assign_interactor("SE_Table", ia)
    return Case(p, d)


# -- gap cases ------------------------------------------------------------------------------------------

def _ia_a(d: OapDesign, name="IA", action="A_IA"):
    ia = d.add_interactor(name, A.ADD, S_SMALL, [d.add_no_action(action)])
    pos(d, ia)
    return ia


def case_g01a() -> Case:
    p = make_project()
    d = OapDesign()
    p.add_type("T_none")
    N, P, X = VarCodeType.NONE, VarCodeType.PVC, VarCodeType.EXPR
    for nr, vt, variant in (("A1", N, ""), ("A2", N, ""), ("A3", P, "ABC"), ("A4", P, "AB*"),
                            ("A5", X, "GWidth == 1000"), ("A6", X, ""), ("A3", P, "XYZ")):
        uid = (p.articles.get(__import__("models.oap_studio.model", fromlist=["uid_for"]).uid_for(OcdKey("MN", "SERIES", nr)))
               or p.add_article(OcdKey("MN", "SERIES", nr))).uid
        p.bind("T_none", uid, vt, variant)
    p.add_type("T_pvc")
    p.bind("T_pvc", p.articles[next(u for u, a in p.articles.items() if a.source_id == "A1")].uid, P, "P1")
    ia = _ia_a(d)
    d.assign_interactor("T_none", ia)
    d.assign_interactor("T_pvc", ia)
    return Case(p, d)


def case_g01b() -> Case:
    p = make_project("hmx", "layout_studio")
    art = p.add_article(MetatypeKey("hmx", "layout_studio", "MT_LS_Desk"))
    p.add_type("T_mt")
    p.bind("T_mt", art.uid)
    p.bind("T_mt", art.uid, VarCodeType.PVC, "ABC")
    d = OapDesign()
    d.assign_interactor("T_mt", _ia_a(d))
    return Case(p, d, drop_expected={"metatype2type": [("hmx", "layout_studio", "MT_LS_Desk", "Expr", "GWidth == 1000", "OAP_T_mt")]},
                notes="M1 blocks Expr and PVC variants of one article (OAP-VAR-MIX, decision D4); the Expr row is not produced")


def case_g03() -> Case:
    p = make_project()
    ocd_type(p, "T1")
    d = OapDesign()
    C = _calls(d)
    ctx = C("::man::series::Pos")
    a = d.add_interactor("ExprLit", A.ADD, S_SMALL, [d.add_no_action("A1")])
    d.set_position_expr(a, "[0,0,1]")
    b = d.add_interactor("ExprCall", A.ADD, S_SMALL, [d.add_no_action("A2")])
    d.set_position_expr(b, ctx.call("getPos").expr())
    c = d.add_interactor("XyzCall", A.ADD, S_SMALL, [d.add_no_action("A3")])
    d.numtripels["NT_XyzCall"] = type(next(iter(d.numtripels.values())))("NT_XyzCall", ctx.call("getX").expr(), "0", "1")
    dd = d.add_interactor("Hidden0", A.ADD, S_SMALL, [d.add_no_action("A4")])
    dd.symbol_displays[0].hidden_mode = "0"
    pos(d, dd)
    e = d.add_interactor("TwoViews", A.ADD, S_SMALL, [d.add_no_action("A5")])
    pos(d, e)
    d.make_3d(e.symbol_displays[0], "TopView", "360", "X")
    for ia in (a, b, c, dd, e):
        d.assign_interactor("T1", ia)
    return Case(p, d)


def case_g05h() -> Case:
    p = make_project()
    p.add_type("T1")
    p.add_type("T2")
    p.bind("T1", p.add_article(OcdKey("MN", "SERIES", "1")).uid)
    p.bind("T2", p.add_article(OcdKey("MN", "SERIES", "2")).uid)
    d = OapDesign()
    shared = _ia_a(d, "Shared", "A1")
    d.assign_interactor("T1", shared)
    d.assign_interactor("T2", shared)
    d.assign_interactor("T2", shared)
    return Case(p, d)


OAM_ARTICLES = ("GE3WD", "GE3WF", "GE3WS", "GEMTD", "GEMTP", "GEMTS", "GEPMF", "GEPMS", "GEPSS", "GESCRNNP",
                "GESCRNNS", "GESCRNNU", "GESG", "GEWC", "GEWDP", "GEWQ")


def case_g02a() -> Case:
    """add_articles_by_oam: the OCD articles of the OAM class come from an adapter; here from a fixed list."""
    p = make_project("hmx", "layout_studio")
    d = OapDesign()
    for name in ("T_oam", "T_oam2"):
        p.add_type(name).oam_classes.append("::ofml::oi::OiOdbPlElement")
    p.bind("T_oam", p.add_article(OcdKey("hmx", "layout_studio", "GE3WD")).uid)
    ia = _ia_a(d)
    d.assign_interactor("T_oam", ia)
    d.assign_interactor("T_oam2", ia)
    return Case(p, d, oam_resolver=lambda fq: [("HM", "LS", nr) for nr in OAM_ARTICLES],
                expected_issues=frozenset({"OAP-KEY-DUP"}),
                notes="the same OAM class in two types repeats every article key; the reference tool accepts it, we report OAP-KEY-DUP")


G04_EXISTING = [TextRow("TXT_Hello", "en", "Hello"), TextRow("TXT_Hello", "de", "Hallo"),
                TextRow("TXT_Hello", "fr", "Bonjour"), TextRow("TXT_Partial", "en", "Only English"),
                TextRow("TXT_Old", "en", "Obsolete text"), TextRow("TXT_Old", "de", "Veralteter Text")]


def _g04(mode: str) -> Case:
    p = make_project(languages=("en", "de", "en-US", "fr"), mode=mode)
    ocd_type(p, "T1", "123456")
    d = OapDesign()
    ia, ch = d.add_choicelist_interactor("Pick")
    for name, text in (("X1", "Hello"), ("X2", "Partial"), ("X3", "Brand_new")):
        d.add_choice_item(ch, d.add_no_action(name), text)
    d.add_choice_item(ch, d.add_no_action("X4"), None,
                      d.add_image_set("flag", ImageSize("tile_medium"), ("en", "de", "en-US", "fr")))
    pos(d, ia)
    d.existing_text_rows = list(G04_EXISTING)
    d.assign_interactor("T1", ia)
    return Case(p, d)


CASES: dict[str, Callable[[], Case]] = {
    "01_using_articles": case_01, "02_using_metatypes": case_02, "04_manual_ia": case_04,
    "05_handle_texts": case_05, "06_handle_images": case_06, "07_methodcalls": case_07, "08_siblings": case_08,
    "08_siblings_mt": case_08_mt, "10_reusing_existing_objects": case_10, "11_objects": case_11,
    "12_make3d": case_12, "13_split": case_13, "14_show_media": case_14, "15_dimchange": case_15,
    "16_propedit": case_16, "17_message": case_17, "18_choicelists_a_list": case_18a,
    "18_choicelists_b_tiles": case_18b, "18_choicelists_c_list_img": case_18c,
    "18_choicelists_d_custom": case_18d, "18_choicelists_e_cascade": case_18e,
}
GAP_CASES: dict[str, Callable[[], Case]] = {
    "G02a_articles_by_oam": case_g02a, "G04_multilang_CreateMissing": lambda: _g04("CreateMissing"),
    "G04_multilang_Full": lambda: _g04("Full"), "G04_multilang_RemoveUnknown": lambda: _g04("RemoveUnknown"),
    "G01a_varcodes_articles": case_g01a, "G01b_varcodes_metatype": case_g01b, "G03_position_expr": case_g03,
    "G05h_shared_interactor_two_types": case_g05h,
}
