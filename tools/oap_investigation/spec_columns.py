"""Column definitions of the 22 OAP 1.6 tables, read from Figure 1 of the official spec PDF (oap_1.6-en.pdf).

Font flags in the PDF: bold = primary key field, italic (Oblique) = NOT mandatory.
Corrections from the spec's detail tables (column 'Oblig.', section 4.8.8): ExtMedia has a Language field 2 (Figure 1 omits it);
Text/Image Language are optional key fields. PropEdit2 Properties/Classes: Figure 1 italic, table 4.8.3 'Oblig.'=X, prose: only one of the two may be empty.
K = key field, M = mandatory, O = optional (italic in the spec).   ('KO' = key field that is optional, e.g. Variant)
"""
SPEC = {
 "version": [("FormatVersion", "M")],
 "type": [("TypeID","K"),("GeneralInfo","O"),("PropChangeActions","O"),("ActiveAttAreas","O"),("PassiveAttAreas","O"),("Interactors","O")],
 "article2type": [("ManufacturerID","K"),("SeriesID","K"),("ArticleID","K"),("VarType","K"),("Variant","KO"),("TypeID","M")],
 "metatype2type": [("Manufacturer","K"),("Series","K"),("MetatypeID","K"),("VarType","K"),("Variant","KO"),("TypeID","M")],
 "numtripel": [("ID","K"),("X","M"),("Y","M"),("Z","M")],
 "interactor": [("Interactor","K"),("Condition","O"),("NeedsPlanMode","O"),("Actions","M"),("SymbolType","M"),("SymbolSize","M")],
 "symboldisplay": [("Interactor","K"),("HiddenMode","K"),("OffsetType","K"),("Offset","K"),("Direction","O"),("ViewAngle","O"),("OrientationX","O")],
 "action": [("Action","K"),("Condition","O"),("Type","M"),("Parameter","M"),("Objects","M")],
 "actionchoice": [("ID","K"),("Title","O"),("ViewType","M"),("Argument","M"),("ListID","M")],
 "actionlist": [("ID","K"),("Position","M"),("Condition","O"),("Actions","M"),("TextID","O"),("ImageID","O")],
 "propchange": [("ID","K"),("Type","M"),("Property","M"),("Value","M")],
 "propedit2": [("ID","K"),("Title","O"),("Properties","O"),("Classes","O")],
 "propeditprops": [("ID","K"),("Property","M"),("Condition","O"),("StateRestr","M")],
 "propeditclasses": [("ID","K"),("PropClass","M"),("Condition","O"),("StateRestr","M")],
 "dimchange": [("ID","K"),("Dimension","K"),("Condition","O"),("Separate","M"),("ThirdDim","M"),("Property","M"),("Multiplier","M"),("Precision","M")],
 "createobj": [("ID","K"),("Parent","O"),("ArtSpecMode","M"),("Package","O"),("Article","O"),("VarCode","M"),("PosRotMode","M"),("PosRotArg1","O"),("PosRotArg2","O"),("PosRotArg3","O")],
 "methodcall": [("ID","K"),("Type","M"),("Context","M"),("Method","M"),("Arguments","O")],
 "message": [("ID","K"),("ArgType","M"),("Argument","M")],
 "extmedia": [("ID","K"),("Language","KO"),("Type","M"),("Media","M")],
 "object": [("ID","K"),("Category","M"),("Argument1","O"),("Argument2","O"),("Argument3","O")],
 "text": [("ID","K"),("Language","KO"),("Text","M")],
 "image": [("ID","K"),("Language","KO"),("DPR","K"),("File","M")],
}
