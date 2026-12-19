"""Write the gap-case input scripts (our own code, no proprietary content) into <golden_root>/cases/.

Usage: python make_gap_cases.py <golden_root>
"""
import json, os, sys

ROOT = sys.argv[1]
TREE = r"C:/HermanMillerOFMLSVN/Staging/HermanMiller/_repository/hmx/layout_studio"

HDR = '''requires_create_oap = "3.0.1"
oap_man = "man"
oap_series = "series"
data_man.set_default_epdf_prefix("_")
data_man.set_default_distri("ANY")
data_man.set_default_version("1")
'''
HDR_MT = HDR.replace('"man"', '"hmx"').replace('"series"', '"layout_studio"') + \
    'data_man.add_meta_series(MetaSeries("hmx", "layout_studio", "1", "ANY", False))\n'
BODY0 = '''def main():
    oap.set_available_languages(["en", "de"])
    oap_type = Type(oap, "T1")
    oap_type.add_article("MN", "SERIES", "123456")
'''
def ia(name="IA", pos=True):
    return f'''    ia = Interactor(oap, "{name}", Symbol(SymbolType.Add, SymbolSize.small))
    ia.add_action(oap.create_action_no_action("A_{name}"))
''' + ('    ia.set_position(0, 0, 1)\n' if pos else '') + '    oap_type.add_interactor(ia)\n'

cases = {}   # name -> (config text, extra files, case.json)

# ---- B1 PVC / Expr / None variant codes
cases["G01a_varcodes_articles"] = (HDR + '''def main():
    oap.set_available_languages(["en", "de"])
    t = Type(oap, "T_none")
    t.add_article("MN", "SERIES", "A1")
    t.add_article("MN", "SERIES", "A2", var_type=VarCodeType.None_, variant="")
    t.add_article("MN", "SERIES", "A3", var_type=VarCodeType.PVC, variant="ABC")
    t.add_article("MN", "SERIES", "A4", var_type=VarCodeType.PVC, variant="AB*")
    t.add_article("MN", "SERIES", "A5", var_type=VarCodeType.Expr, variant="GWidth == 1000")
    t.add_article("MN", "SERIES", "A6", var_type=VarCodeType.Expr, variant="")
    t.add_article("MN", "SERIES", "A3", var_type=VarCodeType.PVC, variant="XYZ")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_no_action("A_IA")); i.set_position(0, 0, 1)
    t.add_interactor(i)
    t2 = Type(oap, "T_pvc")
    t2.add_article("MN", "SERIES", "A1", var_type=VarCodeType.PVC, variant="P1")
    t2.add_interactor(i)
''', {}, None)
cases["G01b_varcodes_metatype"] = (HDR_MT + '''def main():
    oap.set_available_languages(["en", "de"])
    mts = data_man.get_package("hmx", "layout_studio").metatypes
    t = Type(oap, "T_mt")
    t.add_metatype(mts["MT_LS_Desk"])
    t.add_metatype(mts["MT_LS_Desk"], var_type=VarCodeType.PVC, variant="ABC")
    t.add_metatype(mts["MT_LS_Desk"], var_type=VarCodeType.Expr, variant="GWidth == 1000")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_no_action("A_IA")); i.set_position(0, 0, 1)
    t.add_interactor(i)
''', {}, {"man": "hmx", "series": "layout_studio", "tree": TREE})

# ---- B2 add_articles_by_oam
DBX = {"man": "hmx", "series": "layout_studio", "tree": TREE, "copy_extra": ["ANY/1/db"]}
cases["G02a_articles_by_oam"] = (HDR_MT + '''def main():
    oap.set_available_languages(["en", "de"])
    t = Type(oap, "T_oam")
    t.add_articles_by_oam("hmx", "layout_studio", "::ofml::oi::OiOdbPlElement")
    t2 = Type(oap, "T_oam2")
    t2.add_articles_by_oam("hmx", "layout_studio", "::ofml::oi::OiOdbPlElement")
    t.add_article("hmx", "layout_studio", "GE3WD")   # overlap with the oam set
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_no_action("A_IA")); i.set_position(0, 0, 1)
    t.add_interactor(i); t2.add_interactor(i)
''', {}, DBX)
cases["G02c_articles_by_oam_oam_class_column"] = (HDR_MT + '''def main():
    oap.set_available_languages(["en", "de"])
    t = Type(oap, "T_oam")
    t.add_articles_by_oam("hmx", "layout_studio", "::hmx::layout_studio::W_GEW")   # 3rd column of oam_article2ofml, not the OFML class
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_no_action("A_IA")); i.set_position(0, 0, 1)
    t.add_interactor(i)
''', {}, DBX)
cases["G02b_articles_by_oam_unknown_class"] = (HDR_MT + '''def main():
    oap.set_available_languages(["en", "de"])
    t = Type(oap, "T_oam")
    t.add_articles_by_oam("hmx", "layout_studio", "::hmx::layout_studio::DoesNotExist")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_no_action("A_IA")); i.set_position(0, 0, 1)
    t.add_interactor(i)
''', {}, DBX)

# ---- B3 set_position_expr / hidden mode / view angle
cases["G03_position_expr"] = (HDR + '''def main():
    oap.set_available_languages(["en", "de"])
    oap_type = Type(oap, "T1")
    oap_type.add_article("MN", "SERIES", "123456")
    ctx = OapMethodCallContext(oap, "::man::series::Pos", oap.default_objects["self"])
    a = Interactor(oap, "ExprLit", Symbol(SymbolType.Add, SymbolSize.small))
    a.add_action(oap.create_action_no_action("A1")); a.set_position_expr("[0,0,1]"); oap_type.add_interactor(a)
    b = Interactor(oap, "ExprCall", Symbol(SymbolType.Add, SymbolSize.small))
    b.add_action(oap.create_action_no_action("A2")); b.set_position_expr(ctx.getPos()); oap_type.add_interactor(b)
    c = Interactor(oap, "XyzCall", Symbol(SymbolType.Add, SymbolSize.small))
    c.add_action(oap.create_action_no_action("A3")); c.set_position(ctx.getX(), 0, 1); oap_type.add_interactor(c)
    d = Interactor(oap, "Hidden0", Symbol(SymbolType.Add, SymbolSize.small))
    d.add_action(oap.create_action_no_action("A4")); d.set_hidden_mode(0); d.set_position(0, 0, 1); oap_type.add_interactor(d)
    e = Interactor(oap, "TwoViews", Symbol(SymbolType.Add, SymbolSize.small))
    e.add_action(oap.create_action_no_action("A5")); e.set_position(0, 0, 1)
    e.symboldisplays[0].make_3d()
    oap_type.add_interactor(e)
''', {}, None)
# ---- B4 multilingual: same input oap_text.csv, three update modes
TXT_IN = ("TXT_Hello;en;Hello\nTXT_Hello;de;Hallo\nTXT_Hello;fr;Bonjour\n"
          "TXT_Partial;en;Only English\nTXT_Old;en;Obsolete text\nTXT_Old;de;Veralteter Text\n")
for mode in ("CreateMissing", "RemoveUnknown", "Full"):
    cases[f"G04_multilang_{mode}"] = (HDR + f'''def main():
    oap.set_available_languages(["en", "de", "en-US", "fr"], LanguageUpdateMode.{mode})
    oap_type = Type(oap, "T1")
    oap_type.add_article("MN", "SERIES", "123456")
    ia = oap.create_interactor_choicelist("Pick")
    acl = ia.get_actionlist("Pick")
    acl.add_item(oap.create_action_no_action("X1"), oap.get_or_create_text("Hello"))
    acl.add_item(oap.create_action_no_action("X2"), oap.get_or_create_text("Partial"))
    acl.add_item(oap.create_action_no_action("X3"), oap.get_or_create_text("Brand_new"))
    img = oap.get_or_create_image_set("flag", ImageSize.tile_medium, langs=oap.get_available_languages())
    acl.add_item(oap.create_action_no_action("X4"), image_set=img)
    ia.set_position(0, 0, 1)
    oap_type.add_interactor(ia)
''', {"oap_text.csv": TXT_IN}, None)
cases["G04_multilang_no_languages"] = (HDR + '''def main():
    oap_type = Type(oap, "T1")
    oap_type.add_article("MN", "SERIES", "123456")
    ia = oap.create_interactor_choicelist("Pick")
    ia.get_actionlist("Pick").add_item(oap.create_action_no_action("X1"), oap.get_or_create_text("Hello"))
    ia.set_position(0, 0, 1)
    oap_type.add_interactor(ia)
''', {}, None)

# ---- B5 ID collisions and special characters
def one(body):
    return HDR + "def main():\n    oap.set_available_languages([\"en\", \"de\"])\n" + body
cases["G05a_dup_interactor_name"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    a = Interactor(oap, "Dup", Symbol(SymbolType.Add, SymbolSize.small)); a.add_action(oap.create_action_no_action("A1")); t.add_interactor(a)
    b = Interactor(oap, "Dup", Symbol(SymbolType.Add, SymbolSize.small)); b.add_action(oap.create_action_no_action("A2")); t.add_interactor(b)
'''), {}, None)
cases["G05b_dup_action_name"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    a = Interactor(oap, "I1", Symbol(SymbolType.Add, SymbolSize.small)); a.add_action(oap.create_action_no_action("Same")); t.add_interactor(a)
    b = Interactor(oap, "I2", Symbol(SymbolType.Add, SymbolSize.small)); b.add_action(oap.create_action_no_action("Same")); t.add_interactor(b)
'''), {}, None)
cases["G05c_case_only_difference"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    a = Interactor(oap, "MyIA", Symbol(SymbolType.Add, SymbolSize.small)); a.add_action(oap.create_action_no_action("Act")); t.add_interactor(a)
    b = Interactor(oap, "myia", Symbol(SymbolType.Add, SymbolSize.small)); b.add_action(oap.create_action_no_action("act")); t.add_interactor(b)
    oap.get_or_create_text("Label"); oap.get_or_create_text("label")
'''), {}, None)
for i, nm in enumerate(["My IA", "Gr\u00f6\u00dfe", "a;b", "a/b", "quote\\\"d", "tab\\tname", "trailing "]):
    cases[f"G05d_special_{i}"] = (one(f'''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    a = Interactor(oap, "{nm}", Symbol(SymbolType.Add, SymbolSize.small)); a.add_action(oap.create_action_no_action("{nm}")); a.set_position(0, 0, 1); t.add_interactor(a)
    oap.get_or_create_text("{nm}")
'''), {}, None)
cases["G05d_special_unicode_escape"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    a = Interactor(oap, "Gr\\u00f6\\u00dfe", Symbol(SymbolType.Add, SymbolSize.small)); a.add_action(oap.create_action_no_action("x")); a.set_position(0, 0, 1); t.add_interactor(a)
    oap.get_or_create_text("Gr\\u00f6\\u00dfe")
'''), {"oap_text.csv": "TXT_Gr\u00f6\u00dfe;de;Gr\u00f6\u00dfe (aus Datei)\n"}, None)
cases["G05e_dup_type_name"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    u = Type(oap, "T1"); u.add_article("MN", "SERIES", "2")
'''), {}, None)
cases["G05f_article_in_two_types"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    u = Type(oap, "T2"); u.add_article("MN", "SERIES", "1")
'''), {}, None)
cases["G05g_same_article_twice"] = (one('''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1"); t.add_article("MN", "SERIES", "1")
'''), {}, None)
cases["G05h_shared_interactor_two_types"] = (one('''    a = Interactor(oap, "Shared", Symbol(SymbolType.Add, SymbolSize.small)); a.add_action(oap.create_action_no_action("A1")); a.set_position(0, 0, 1)
    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1"); t.add_interactor(a)
    u = Type(oap, "T2"); u.add_article("MN", "SERIES", "2"); u.add_interactor(a)
    u.add_interactor(a)
'''), {}, None)
cases["G05i_ocd_and_metatype_same_type"] = (HDR_MT + '''def main():
    oap.set_available_languages(["en", "de"])
    mts = data_man.get_package("hmx", "layout_studio").metatypes
    t = Type(oap, "Mixed")
    t.add_article("hmx", "layout_studio", "GE3WD")
    t.add_metatype(mts["MT_LS_Desk"])
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_no_action("A_IA")); i.set_position(0, 0, 1)
    t.add_interactor(i)
''', {}, {"man": "hmx", "series": "layout_studio", "tree": TREE})

# ---- B6 negative validation
def neg(name, body, extra_hdr=None, files=None, meta=None):
    cases[f"N{name}"] = ((extra_hdr or HDR) + "def main():\n    oap.set_available_languages([\"en\", \"de\"])\n" + body, files or {}, meta)
neg("21_variant_with_var_type_none", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1", var_type=VarCodeType.None_, variant="IGNORED")
''')
neg("01_type_without_article", '''    t = Type(oap, "T1")
''' + "    i = Interactor(oap, 'IA', Symbol(SymbolType.Add, SymbolSize.small)); i.add_action(oap.create_action_no_action('A')); t.add_interactor(i)\n")
neg("02_type_without_interactor", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
''')
neg("03_interactor_without_action", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small)); t.add_interactor(i)
''')
neg("04_two_interactive_actions", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    i = Interactor(oap, "IA", Symbol(SymbolType.Edit, SymbolSize.small))
    i.add_action(oap.create_action_propedit("PE1", "Title", ["Width"], []))
    i.add_action(oap.create_action_choicelist("CH1", title="T"))
    i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("05_message_on_non_attention", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    m = oap.create_message_from_text("m", oap.get_or_create_text("hi"))
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small)); i.add_action(oap.create_action_message("Msg", m))
    i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("06_dimchange_with_other_action", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    i = Interactor(oap, "IA", Symbol(SymbolType.StartDimChange, SymbolSize.small))
    i.add_action(oap.create_action_dimchange("DC", DimChangeDimension.X, "Width", "0.001", "0.001"))
    i.add_action(oap.create_action_no_action("Other"))
    i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("07_same_action_twice", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    a = oap.create_action_no_action("A")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small)); i.add_action(a); i.add_action(a)
    i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("08_invalid_condition_expression", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    a = oap.create_action_no_action("A"); a.condition = "GWidth ==== ((("
    i.add_action(a); i.condition = "Foo ++ ;"; i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("09_empty_choicelist", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    ia = oap.create_interactor_choicelist("Empty"); ia.set_position(0, 0, 1); t.add_interactor(ia)
''')
neg("10_empty_article_number", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "")
''')
neg("11_unknown_metatype", '''    mts = data_man.get_package("hmx", "layout_studio").metatypes
    t = Type(oap, "T1"); t.add_metatype(mts["MT_DOES_NOT_EXIST"])
''', HDR_MT, None, {"man": "hmx", "series": "layout_studio", "tree": TREE})
cases["N12_missing_requires_version"] = (HDR.replace('requires_create_oap = "3.0.1"\n', '') + BODY0 + ia(), {}, None)
cases["N13_future_requires_version"] = (HDR.replace('"3.0.1"', '"9.9.9"') + BODY0 + ia(), {}, None)
cases["N14_missing_oap_man"] = (HDR.replace('oap_man = "man"\n', '') + BODY0 + ia(), {}, None)
cases["N15_syntax_error"] = (HDR + "def main(:\n    pass\n", {}, None)
cases["N16_no_main"] = (HDR, {}, None)
neg("17_propedit_not_last", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    i = Interactor(oap, "IA", Symbol(SymbolType.Edit, SymbolSize.small))
    i.add_action(oap.create_action_propedit("PE1", "Title", ["Width"], []))
    i.add_action(oap.create_action_no_action("After"))
    i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("18_unknown_object_reference", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    i = Interactor(oap, "IA", Symbol(SymbolType.Add, SymbolSize.small))
    i.add_action(oap.create_action_delete("Del", oap.default_objects["does_not_exist"]))
    i.set_position(0, 0, 1); t.add_interactor(i)
''')
neg("19_image_file_missing", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    ia = oap.create_interactor_choicelist("L")
    ia.get_actionlist("L").add_item(oap.create_action_no_action("X"), image_set=oap.get_or_create_image_set("no_such_image", ImageSize.tile_medium))
    ia.set_position(0, 0, 1); t.add_interactor(ia)
''')
neg("20_text_file_bad_language", '''    t = Type(oap, "T1"); t.add_article("MN", "SERIES", "1")
    ia = oap.create_interactor_choicelist("L")
    ia.get_actionlist("L").add_item(oap.create_action_no_action("X"), oap.get_or_create_text("Hello"))
    ia.set_position(0, 0, 1); t.add_interactor(ia)
''', None, {"oap_text.csv": "TXT_Hello;xx-ZZ;Nope\nbroken line without separators\nTXT_Hello;en\n"})

for name, (cfg, files, meta) in cases.items():
    d = os.path.join(ROOT, "cases", name)
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "config_oap.py"), "w", encoding="utf-8", newline="\n").write(cfg)
    for f, c in files.items():
        open(os.path.join(d, f), "w", encoding="utf-8", newline="\n").write(c)
    if meta:
        json.dump(meta, open(os.path.join(d, "case.json"), "w"))
print(len(cases), "cases written")
