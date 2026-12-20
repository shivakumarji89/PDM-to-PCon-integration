from types import SimpleNamespace

from services.oap_studio.oap_tables.schema import SCHEMAS, TABLE_ORDER
from services.oap_studio.relationship_graph import build_relationship_graph


def _tables(**rows):
    outputs = {}
    for table in TABLE_ORDER:
        outputs[table] = SimpleNamespace(rows=rows.get(table, ()))
    return outputs


def test_relationship_graph_links_type_interactor_action_and_parameter():
    outputs = _tables(
        type=[("OAP_DESK", "", "", "", "", "IA_DESK_ADD")],
        article2type=[("HM", "RATIO", "A1", "", "", "OAP_DESK")],
        interactor=[("IA_DESK_ADD", "", "", "AC_CO_DESK_ADD", "Add", "Large")],
        action=[("AC_CO_DESK_ADD", "", "CreateObj", "CO_DESK_ADD", "")],
        createobj=[("CO_DESK_ADD", "OB_parent", "Self", "", "", "", "DataDefined", "", "", "")],
        object=[("OB_parent", "Builtin", "", "", "")],
    )

    graph = build_relationship_graph(outputs)
    interactor = graph.find("interactor", ("IA_DESK_ADD",))
    action = graph.find("action", ("AC_CO_DESK_ADD",))
    parameter = graph.find("createobj", ("CO_DESK_ADD",))
    type_row = graph.find("type", ("OAP_DESK",))

    assert interactor is not None and action is not None and parameter is not None and type_row is not None
    assert any(edge.target == action and edge.kind == "interactor-action" for edge in graph.outgoing(interactor))
    assert any(edge.target == parameter and edge.kind == "action-parameter" for edge in graph.outgoing(action))
    assert any(edge.target == type_row and edge.kind == "article-type"
               for edge in graph.outgoing(graph.find("article2type", ("HM", "RATIO", "A1", "", ""))))


def test_relationship_graph_exposes_incoming_and_outgoing_navigation():
    outputs = _tables(
        actionchoice=[("ACH_MATERIAL", "TXT_TITLE", "Tile", "", "ACL_MATERIAL")],
        actionlist=[("ACL_MATERIAL", "1", "", "AC_SELECT", "TXT_ITEM", "IMG_ITEM")],
        action=[("AC_SELECT", "", "SelectObj", "", "OB_self")],
        text=[("TXT_TITLE", "", "Title"), ("TXT_ITEM", "", "Item")],
        image=[("IMG_ITEM", "", "1", "images/item.png")],
    )

    graph = build_relationship_graph(outputs)
    choice = graph.find("actionchoice", ("ACH_MATERIAL",))
    action_list = graph.find("actionlist", ("ACL_MATERIAL", "1"))
    action = graph.find("action", ("AC_SELECT",))
    title = graph.find("text", ("TXT_TITLE", ""))

    assert choice is not None and action_list is not None and action is not None and title is not None
    assert any(edge.target == action_list for edge in graph.outgoing(choice))
    assert any(edge.target == action for edge in graph.outgoing(action_list))
    assert any(edge.source == choice for edge in graph.incoming(action_list))
    assert any(edge.target == title for edge in graph.outgoing(choice))


def test_relationship_graph_keeps_unresolved_free_form_values_unlinked():
    outputs = _tables(
        interactor=[("IA_UNKNOWN", "", "", "AC_NOT_PRESENT", "Add", "Large")],
    )
    graph = build_relationship_graph(outputs)
    interactor = graph.find("interactor", ("IA_UNKNOWN",))
    assert interactor is not None
    assert graph.outgoing(interactor) == ()


def test_relationship_graph_splits_all_list_valued_reference_columns():
    outputs = _tables(
        type=[("OAP_DESK", "", "", "", "", "IA_ONE,IA_TWO")],
        interactor=[
            ("IA_ONE", "", "", "AC_ONE", "Add", "Small"),
            ("IA_TWO", "", "", "AC_TWO", "Add", "Small"),
        ],
        action=[
            ("AC_ONE", "", "SelectObj", "", "OB_self,OB_parent"),
            ("AC_TWO", "", "SelectObj", "", "OB_top"),
        ],
        object=[
            ("OB_self", "Self", "", "", ""),
            ("OB_parent", "ParentArticle", "", "", ""),
            ("OB_top", "TopArticle", "", "", ""),
        ],
    )
    graph = build_relationship_graph(outputs)
    type_row = graph.find("type", ("OAP_DESK",))
    first_interactor = graph.find("interactor", ("IA_ONE",))
    second_interactor = graph.find("interactor", ("IA_TWO",))
    first_action = graph.find("action", ("AC_ONE",))
    assert type_row is not None and first_interactor is not None and second_interactor is not None
    assert first_action is not None
    assert {edge.target for edge in graph.outgoing(type_row)} == {first_interactor, second_interactor}
    assert len(graph.outgoing(first_action)) == 2


def test_relationship_graph_links_property_editor_to_both_child_tables():
    outputs = _tables(
        propedit2=[("PE_DESK", "TXT_TITLE", "PE_PR_DESK", "PE_CL_DESK")],
        propeditprops=[("PE_PR_DESK", "Width", "", "VisibleEditable")],
        propeditclasses=[("PE_CL_DESK", "DESK", "", "Visible")],
        text=[("TXT_TITLE", "", "Edit desk")],
    )
    graph = build_relationship_graph(outputs)
    parent = graph.find("propedit2", ("PE_DESK",))
    props = graph.find("propeditprops", ("PE_PR_DESK", "Width"))
    classes = graph.find("propeditclasses", ("PE_CL_DESK", "DESK"))
    assert parent is not None and props is not None and classes is not None
    assert {props, classes} <= {edge.target for edge in graph.outgoing(parent)}


def test_relationship_graph_links_symbol_offsets_and_create_object_position_objects():
    outputs = _tables(
        symboldisplay=[("IA_ONE", "", "Tripel", "NT_OFFSET", "NT_DIRECTION", "", "NT_ORIENTATION")],
        interactor=[("IA_ONE", "", "", "AC_ONE", "Add", "Small")],
        numtripel=[
            ("NT_OFFSET", "0", "0", "0"),
            ("NT_DIRECTION", "0", "0", "1"),
            ("NT_ORIENTATION", "1", "0", "0"),
        ],
        createobj=[("CO_ONE", "OB_parent", "Explicit", "::m::s", "A1", "", "DataDefined",
                    "OB_self", "ApRight", "")],
        object=[("OB_parent", "ParentArticle", "", "", ""), ("OB_self", "Self", "", "", "")],
    )
    graph = build_relationship_graph(outputs)
    symbol = graph.find("symboldisplay", ("IA_ONE", "", "Tripel", "NT_OFFSET"))
    create = graph.find("createobj", ("CO_ONE",))
    offset = graph.find("numtripel", ("NT_OFFSET",))
    direction = graph.find("numtripel", ("NT_DIRECTION",))
    orientation = graph.find("numtripel", ("NT_ORIENTATION",))
    self_object = graph.find("object", ("OB_self",))
    parent_object = graph.find("object", ("OB_parent",))
    assert symbol and create and offset and direction and orientation and self_object and parent_object
    assert {edge.target for edge in graph.outgoing(symbol)} >= {offset, direction, orientation}
    assert {edge.target for edge in graph.outgoing(create)} >= {parent_object, self_object}
