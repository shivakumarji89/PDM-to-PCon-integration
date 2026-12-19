"""Synthetic (own) designs for the table engine tests: no golden data needed."""
from __future__ import annotations

from models.oap_studio.design import (ImageSize, OapDesign, PropEditClass, PropEditProp, SymbolSize, SymbolType,
                                      symbol)
from models.oap_studio.model import (LanguageSettings, MetatypeKey, OapProject, OcdKey, VarCodeType)
from services.oap_studio.oap_tables import generate_tables

S, M_, L_ = SymbolSize.SMALL, SymbolSize.MEDIUM, SymbolSize.LARGE


def base_project(languages=("en", "de"), mode="CreateMissing") -> OapProject:
    return OapProject("t", "t", "man", "series", languages=LanguageSettings(tuple(languages), mode))


def one_type(p: OapProject, name="T1", nr="1000", var=VarCodeType.NONE, variant=""):
    art = p.add_article(OcdKey("MN", "SERIES", nr))
    if not any(t.name == name for t in p.types):
        p.add_type(name)
    p.bind(name, art.uid, var, variant)
    return art


def kitchen_sink() -> tuple[OapProject, OapDesign]:
    """Every action kind, every parameter table, texts in two languages, images, objects, 3D symbol."""
    p = base_project()
    one_type(p, "T1", "1000")
    one_type(p, "T1", "1001", VarCodeType.PVC, "AB*")
    p.add_type("T2")
    p.bind("T2", p.add_article(MetatypeKey("hmx", "layout_studio", "MT_X")).uid, VarCodeType.EXPR, "GWidth == 1000")
    d = OapDesign()
    call = d.method_call("::man::series::Grp", "getWidth")
    cls = d.method_call("::man::series::Grp", "scale", (symbol("Factor"), 2.5), call_type="Class")
    d.add_method_call_object("widthobj", call)

    ia_nop = d.add_interactor("Nop", SymbolType.MATERIAL, S, [d.add_no_action("Nothing")])
    ia_prop = d.add_interactor("Prop", SymbolType.EDIT, S, [d.add_prop_change("SetBlue", "Color", symbol("Blue"))],
                               "GWidth > 100")
    ia_pe = d.add_propedit_interactor("Edit", "Dialog Title".replace(" ", "_"),
                                      [PropEditProp("Width"), PropEditProp("Depth", "GDepth > 0", "Visible")],
                                      [PropEditClass("Dimensions", "", "VisibleEditable")])
    ia_co = d.add_interactor("Create", SymbolType.ADD, L_, [d.add_create_obj(
        "Sibling", "parent", package="::man::series", article="2000", arg1="OB_self", arg2="ApRight")])
    ia_media = d.add_interactor("Media", SymbolType.VIDEO, L_, [d.add_show_media("Clip", "YouTube", "abc123")])
    ia_choice, choice = d.add_choicelist_interactor("Pick", "Pick")
    sub = d.add_nested_choice(choice, "Sub", "Sub", "Sub")
    d.add_choice_item(sub, d.add_no_action("SubA"), "SubA", d.add_image_set("a", ImageSize("tile_small"), ("", "en")),
                      "GWidth == 1000")
    d.add_choice_item(choice, d.add_prop_change("Red", "Color", symbol("Red")), "Red")
    ia_call = d.add_interactor("Call", SymbolType.EDIT, M_, [call.action_id, cls.action_id])
    ia_msg = d.add_message_interactor("Note", "msg_Note")
    ia_dyn = d.add_dynamic_message_interactor("NoteDyn", call)
    dim = d.add_dim_change("Resize", "X", "Width", "0.001", "0.001")
    d.add_dim_change_entry(dim, "Z", "Depth", "0.002", "0.001", "GDepth > 0")
    ia_dim = d.add_interactor("Dim", SymbolType.START_DIM_CHANGE, L_, [dim])
    ia_del = d.add_interactor("Remove", SymbolType.DELETE, S, [d.add_delete_obj("Remove", ["self"])])
    ia_sel = d.add_interactor("Go", SymbolType.EDIT, S, [d.add_select_obj("GoParent", "parent")])
    ia_3d = d.add_interactor("View3d", SymbolType.EDIT, S, [d.add_no_action("V3")])
    d.set_position(ia_3d, 0.1, 1.0, 0.5)
    d.make_3d(ia_3d.symbol_displays[0], "FrontView", "120")
    d.set_translation("TXT_msg_Note", "de", "Gro\u0308\u00dfe Notiz")     # decomposed umlaut: must become NFC
    d.set_translation("TXT_Red", "en", "Red")
    for ia in (ia_nop, ia_prop, ia_pe, ia_co, ia_media, ia_choice, ia_call, ia_msg, ia_dyn, ia_dim, ia_del, ia_sel, ia_3d):
        d.assign_interactor("T1", ia)
    d.assign_interactor("T2", ia_nop)
    return p, d


def kitchen_tables():
    p, d = kitchen_sink()
    return generate_tables(p, d)


def minimal() -> tuple[OapProject, OapDesign]:
    p = base_project()
    one_type(p)
    d = OapDesign()
    d.assign_interactor("T1", d.add_interactor("A", SymbolType.ADD, S, [d.add_no_action("N")]))
    return p, d
