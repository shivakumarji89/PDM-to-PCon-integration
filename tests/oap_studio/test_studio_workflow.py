"""Phases B-D and F: project/design persistence and editing, assets, validation and the generation workflow,
run end to end through the ``StudioSession`` controller (the same object the UI drives)."""
import hashlib
import json
import os
import shutil
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from models.oap_studio.design import (ActionKind, DesignError, ImageSize, SymbolSize, SymbolType)
from models.oap_studio.model import (ArticleUid, SourceKind, VarCodeType, uid_for)
from models.oap_studio.studio import StudioProject
from services.oap_studio import assets as asset_service
from services.oap_studio import design_actions as da
from services.oap_studio import design_edit as de
from services.oap_studio import generation, studio_store
from services.oap_studio.generation import EXPECTED_FILES, REPORT_JSON, generate_package
from services.oap_studio.session import SessionError
from tests.oap_studio.e2e_fixtures import (build_metatype, make_png, make_session, pick, project_with_design,
                                           write_png)
from tests.oap_studio.tables_fixtures import kitchen_sink


@pytest.fixture
def session(tmp_path):
    return project_with_design(make_session(tmp_path), tmp_path)


def tree_hash(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def package(session) -> Path:
    return Path(session.studio.settings.destination) / session.studio.package_name


# ============================================================================================ persistence
def test_bundle_round_trip_preserves_everything(tmp_path):
    p, d = kitchen_sink()
    studio = StudioProject(p, d)
    again = studio_store.from_dict(json.loads(json.dumps(studio_store.to_dict(studio))))
    assert studio_store.to_dict(again) == studio_store.to_dict(studio)
    from services.oap_studio.oap_tables import generate_tables
    assert generate_tables(p, d).files == generate_tables(again.project, again.design).files


def test_loaded_design_keeps_colliding_ids(tmp_path):
    p, d = kitchen_sink()
    again = studio_store.from_dict(studio_store.to_dict(StudioProject(p, d))).design
    with pytest.raises(DesignError):
        again.add_no_action("Nothing")                      # AC_NA_Nothing already exists after load
    with pytest.raises(DesignError):
        again.add_interactor("Nop", SymbolType.ADD, SymbolSize.SMALL)


def test_bundle_rejects_unknown_fields_and_bad_schema():
    with pytest.raises(studio_store.StudioFormatError):
        studio_store.from_dict({"bundle_schema": 1, "project": {}, "extra": 1})
    with pytest.raises(studio_store.StudioFormatError):
        studio_store.from_dict({"bundle_schema": 99})
    p, d = kitchen_sink()
    data = studio_store.to_dict(StudioProject(p, d))
    data["design"]["bogus"] = {}
    with pytest.raises(studio_store.StudioFormatError):
        studio_store.from_dict(data)


def test_save_open_cycle(session, tmp_path):
    session.save()
    reopened = make_session(tmp_path / "second").__class__(session.hub)
    reopened.open(session.path)
    assert studio_store.to_dict(reopened.studio) == studio_store.to_dict(session.studio)
    assert not reopened.dirty


def test_open_garbage_is_a_message_not_a_crash(tmp_path):
    bad = tmp_path / "bad.oapstudio"
    bad.write_text("{not json", encoding="utf-8")
    s = make_session(tmp_path)
    with pytest.raises(SessionError):
        s.open(bad)
    with pytest.raises(SessionError):
        s.open(tmp_path / "missing.oapstudio")


def test_save_as_copies_assets_and_clears_dirty(session, tmp_path):
    d = session.studio.design
    d.add_image_set("a", ImageSize("tile_small"))
    write_png(tmp_path / "s1.png", 50, 50)
    write_png(tmp_path / "s2.png", 100, 100)
    session.import_asset(("IMG_a", "", 1), str(tmp_path / "s1.png"))
    session.import_asset(("IMG_a", "", 2), str(tmp_path / "s2.png"))
    session.save_as(tmp_path / "moved")
    assert (tmp_path / "moved.assets" / "IMG_a").is_dir() and not session.dirty
    assert all(st.ok for st in session.slot_statuses())


# ============================================================================================ design editing
def test_remove_refuses_while_referenced_and_succeeds_after(tmp_path):
    p, d = kitchen_sink()
    with pytest.raises(DesignError, match="still used"):
        de.remove_action(d, "AC_NA_Nothing")
    with pytest.raises(DesignError, match="still assigned"):
        de.remove_interactor(d, "IA_Nop")
    de.unassign_interactor(d, "T1", "IA_Nop")
    de.unassign_interactor(d, "T2", "IA_Nop")
    de.remove_interactor(d, "IA_Nop")
    de.remove_action(d, "AC_NA_Nothing")
    assert "AC_NA_Nothing" not in d.actions and "IA_Nop" not in d.interactors
    d.add_no_action("Nothing")                              # id is free again


def test_remove_choice_removes_its_list_and_frees_ids(tmp_path):
    p, d = kitchen_sink()
    de.unassign_interactor(d, "T1", "IA_Pick")
    de.remove_interactor(d, "IA_Pick")
    de.remove_action(d, "AC_choice_Pick")
    assert "ACH_Pick" not in d.choices
    d.add_choice("Pick")


def test_move_and_reorder_interactors():
    p, d = kitchen_sink()
    first = d.type_interactors["T1"][0]
    de.move_interactor(d, "T1", first, 2)
    assert d.type_interactors["T1"][2] == first


def test_unused_elements_listing():
    p, d = kitchen_sink()
    d.add_text("lonely")
    assert "TXT_lonely" in de.unused_elements(d)["texts"]


@pytest.mark.parametrize("kind", [k for k in ActionKind if k is not ActionKind.METHOD_CALL])
def test_every_action_form_builds_a_valid_action(kind):
    d = kitchen_sink()[1]
    values = {}
    for spec in da.action_fields(kind, d):
        values[spec.key] = spec.default if spec.default != "" else ("x" if spec.required else "")
    values["name"] = "UiMade"
    if kind is ActionKind.PROP_EDIT:
        values["props"] = "Width"
    if kind is ActionKind.MESSAGE:
        values["text"] = "msg_ui"
    if kind is ActionKind.SHOW_MEDIA:
        values["media"] = "abc"
    action = da.build_action(d, kind, values)
    assert action.id in d.actions and action.kind is kind


def test_method_call_form_and_object():
    d = kitchen_sink()[1]
    a = da.build_action(d, ActionKind.METHOD_CALL, {"context": "::m::s::C", "method": "go", "arguments": "1, @X",
                                                    "object": "self", "call_type": "Instance", "basename": ""})
    assert a.kind is ActionKind.METHOD_CALL and a.id.startswith("AC_call_C_go")


def test_action_form_errors_are_design_errors():
    d = kitchen_sink()[1]
    with pytest.raises(DesignError):
        da.build_action(d, ActionKind.PROP_EDIT, {"name": "E", "title": "t", "props": "", "classes": "", "state": "None",
                                                  "object": "self", "condition": ""})
    with pytest.raises(DesignError):
        da.build_action(d, ActionKind.MESSAGE, {"name": "M2", "arg_type": "Method", "method": "", "condition": ""})
    with pytest.raises(DesignError):
        da.build_action(d, ActionKind.NO_ACTION, {"name": "bad name", "condition": ""})      # illegal character


def test_image_set_form_rules():
    d = kitchen_sink()[1]
    assert da.build_image_set(d, "img1", "tile_medium", "", "", ["", "en"], [1, 2]) == "IMG_img1"
    with pytest.raises(DesignError, match="DPR 1 and DPR 2"):
        da.build_image_set(d, "img2", "tile_medium", "", "", [""], [1])
    with pytest.raises(DesignError, match="integer"):
        da.build_image_set(d, "img3", "custom", "x", "y", [""], [1, 2])


def test_new_type_automatically_provisions_and_links_standard_design_scaffold(session):
    session.add_type("OAP_DeskAuto")
    design = session.studio.design

    expected_interactors = {
        "IA_DESKAUTO_ADD", "IA_DESKAUTO_DELETE",
        "IA_DESKAUTO_EDIT", "IA_DESKAUTO_MATERIAL",
    }
    assert expected_interactors.issubset(design.type_interactors["OAP_DeskAuto"])
    expected_actions = {
        "IA_DESKAUTO_ADD": "AC_CO_DESKAUTO_ADD",
        "IA_DESKAUTO_DELETE": "AC_DL_DESKAUTO_DELETE",
        "IA_DESKAUTO_EDIT": "AC_NA_DESKAUTO_EDIT",
        "IA_DESKAUTO_MATERIAL": "AC_choice_DESKAUTO_MATERIAL",
    }
    for interactor_id, action_id in expected_actions.items():
        assert action_id in design.actions
        assert action_id in design.interactors[interactor_id].actions
    assert de.record_lifecycle(design, "interactor", "IA_DESKAUTO_ADD") == "standard"
    assert de.record_lifecycle(design, "action", "AC_CO_DESKAUTO_ADD") == "standard"
    assert de.record_lifecycle(design, "createobj", "CO_DESKAUTO_ADD") == "standard"
    assert de.record_lifecycle(design, "actionchoice", "ACH_DESKAUTO_MATERIAL") == "standard"
    assert de.record_lifecycle(design, "actionlist", "ACL_DESKAUTO_MATERIAL") == "standard"
    assert de.record_lifecycle(design, "action", "AC_NA_DESKAUTO_MATERIAL_PLACEHOLDER") == "standard"

    # Re-running provisioning must not duplicate records or erase custom actions.
    custom = design.add_no_action("CUSTOM_KEEP")
    design.interactors["IA_DESKAUTO_ADD"].actions.append(custom.id)
    before = (set(design.interactors), set(design.actions), set(design.texts), set(design.images))
    session._provision_type_design(session.studio, "OAP_DeskAuto")
    after = (set(design.interactors), set(design.actions), set(design.texts), set(design.images))
    assert after == before
    assert custom.id in design.interactors["IA_DESKAUTO_ADD"].actions

def test_rename_type_moves_interactor_assignments(session):
    session.rename_type("T_Chair", "T_Seat")
    assert "T_Seat" in session.studio.design.type_interactors and "T_Chair" not in session.studio.design.type_interactors
    assert [t.name for t in session.studio.project.types] == ["T_Seat", "T_Desk"]
    with pytest.raises(SessionError):
        session.rename_type("T_Seat", "T_Desk")


def test_remove_type_and_article_clean_up_references(session):
    uid = session.studio.project.types[0].bindings[0].article
    session.remove_article(uid)
    assert not session.studio.project.types[0].bindings
    session.remove_type("T_Desk")
    assert "T_Desk" not in session.studio.design.type_interactors


def test_duplicate_article_is_skipped_not_added_twice(session):
    again = [pick(session.hub.ocd, "MK", "DM", "CHAIR1")]
    added, skipped = session.add_articles(again)
    assert added == [] and "already in the project" in skipped[0]


def test_same_article_in_two_types_is_allowed_when_variants_do_not_collide(session):
    uid = session.studio.project.types[0].bindings[0].article
    session.assign("T_Desk", uid, VarCodeType.PVC, "AB*")
    report = session.validate()
    assert "OAP-KEY-DUP" not in report.codes() and "OAP-VAR-MULTI-TYPE" in report.codes()
    assert report.can_generate


def test_same_article_same_variant_twice_is_blocked(session):
    uid = session.studio.project.types[0].bindings[0].article
    session.assign("T_Desk", uid)                           # None variant in two types
    report = session.validate()
    assert "OAP-KEY-DUP" in [f.code for f in report.findings] and not report.can_generate


def test_case_only_identity_conflict_is_blocked(session):
    from models.oap_studio.model import OcdKey
    session.studio.project.add_article(OcdKey("MK", "DM", "chair1"), "dup")
    report = session.validate()
    assert "OAP-KEY-CASE" in [f.code for f in report.findings] and not report.can_generate
    conflicts = session.article_conflicts()
    assert any(f.code == "OAP-KEY-CASE" for fs in conflicts.values() for f in fs)


def test_unicode_and_multilingual_text_survive_to_the_table(session):
    d = session.studio.design
    d.add_text("greet", {"en": "Hello", "de": "Größe Über 中文"})
    session.touch()
    g = session.generate()
    assert g.success
    text = (package(session) / "oap_text.csv").read_bytes().decode("utf-8")
    assert "Größe Über 中文" in text                  # NFC-normalised, UTF-8, intact


# ============================================================================================ mixed sources
def test_overlap_between_sources_blocks_until_the_user_decides(session):
    from models.oap_studio.model import AliasEntry
    # an OCD article whose number is covered by a metatype of the same range (alias declared by the user)
    ocd_art = pick(session.hub.ocd, "MK", "DX", "TABLE1")
    session.add_articles([ocd_art])
    session.add_alias(AliasEntry("MK", "DX", "hmx", "layout"))
    mt = build_metatype(articles=(("MT_Table", "TABLE1"),))
    session.hub.metatype = mt
    mt_art = pick(mt, "hmx", "layout", "MT_Table")
    session.add_articles([mt_art])
    blocked = session.validate()
    assert "OAP-SRC-OVERLAP" in blocked.codes()
    assert not blocked.can_generate
    ocd_uid, mt_uid = uid_for(ocd_art.key), uid_for(mt_art.key)
    session.resolve_overlap(ocd_uid, mt_uid, SourceKind.METATYPE)
    after = session.validate()
    assert "OAP-SRC-OVERLAP" not in [f.code for f in after.findings]
    assert "OAP-SRC-OVERLAP-RESOLVED" in [f.code for f in after.findings]


def test_source_identity_is_kept_in_the_tables(session):
    session.generate()
    pkg = package(session)
    assert "MK;DM;CHAIR1;None;;OAP_T_Chair" in (pkg / "oap_article2type.csv").read_text(encoding="utf-8")
    assert "hmx;layout;MT_Desk;None;;OAP_T_Desk" in (pkg / "oap_metatype2type.csv").read_text(encoding="utf-8")


def test_ocd_only_and_metatype_only_projects_generate(tmp_path):
    for ocd_only in (True, False):
        root = tmp_path / ("o" if ocd_only else "m")
        s = make_session(root)
        s.new_project("OnlyOne", "mk", "demo", ("en",))
        s.save_as(root / "p")
        art = pick(s.hub.ocd, "MK", "DM", "CHAIR1") if ocd_only else pick(s.hub.metatype, "hmx", "layout", "MT_Desk")
        (uid,), _ = s.add_articles([art])
        if ocd_only:
            s.add_type("T")
            s.assign("T", uid)
            type_name = "T"
        else:
            # Metatype article already has its automatically inferred OAP_Desk binding.
            type_name = "OAP_Desk"
        d = s.studio.design
        d.assign_interactor(type_name, d.add_interactor("A", SymbolType.ADD, SymbolSize.SMALL, [d.add_no_action("N")]))
        s.touch()
        s.set_destination(str(root / "out"))
        g = s.generate()
        assert g.success, g.message
        pkg = package(s)
        a2t = (pkg / "oap_article2type.csv").read_text(encoding="utf-8")
        m2t = (pkg / "oap_metatype2type.csv").read_text(encoding="utf-8")
        assert ("CHAIR1" in a2t) is ocd_only and ("MT_Desk" in m2t) is (not ocd_only)


def test_oam_mapping_end_to_end(tmp_path):
    s = make_session(tmp_path)
    s.new_project("Oam", "mk", "beta", ("en",))
    s.save_as(tmp_path / "p")
    s.add_type("T")
    s.set_oam_classes("T", ["::ofml::oi::OiOdbPlElement"])
    d = s.studio.design
    d.assign_interactor("T", d.add_interactor("A", SymbolType.ADD, SymbolSize.SMALL, [d.add_no_action("N")]))
    s.touch()
    s.set_destination(str(tmp_path / "out"))
    g = s.generate()
    assert g.success, g.message
    a2t = (package(s) / "oap_article2type.csv").read_text(encoding="utf-8")
    assert "MK;BETA;B1;None;;OAP_T" in a2t and "MK;BETA;B2;None;;OAP_T" in a2t and "GHOST" not in a2t
    assert "OAP-OAM-UNRESOLVED-ROW" in [f.code for f in g.findings]            # reported, not hidden


def test_unknown_oam_class_blocks_generation(tmp_path):
    s = make_session(tmp_path)
    s.new_project("Oam", "mk", "beta", ("en",))
    s.add_type("T")
    s.set_oam_classes("T", ["::no::such"])
    s.set_destination(str(tmp_path / "out"))
    g = s.generate()
    assert not g.success and g.stage == "validation"
    assert "OAP-OAM-EMPTY" in [f.code for f in g.findings]


# ============================================================================================ validation / blocked
def test_incomplete_project_is_blocked_with_actionable_findings(tmp_path):
    s = make_session(tmp_path)
    s.new_project("Empty", "mk", "demo", ("en",))
    s.set_destination(str(tmp_path / "out"))
    g = s.generate()
    assert not g.success and g.stage == "validation"
    codes = {f.code for f in g.findings if f.blocking}
    assert {"OAP-PROJECT-NOTYPE", "OAP-PROJECT-NOARTICLE"} <= codes
    assert not (tmp_path / "out" / "Empty").exists()                         # nothing written
    assert all(f.where for f in g.findings if f.blocking)                    # every blocking finding says where


def test_validation_findings_carry_table_row_and_field(session):
    d = session.studio.design
    ia = d.add_interactor("Lonely", SymbolType.ADD, SymbolSize.SMALL, [])
    d.assign_interactor("T_Chair", ia)                                        # interactor without an action
    report = session.validate()
    blocking = [f for f in report.blocking if any(w.startswith("table:") for w in f.where)]
    assert blocking and all(any(w.startswith("table:") for w in f.where) for f in blocking)
    assert not report.can_generate


def test_text_placeholder_warning_names_text_and_language(session):
    session.studio.design.add_text("only_en", {"en": "Hi"})
    f = [x for x in session.validate().findings if x.code == "OAP-TEXT-PLACEHOLDER"]
    assert f and "de" in f[0].message and f[0].where == ("text:TXT_only_en",)


def test_design_using_a_property_no_article_has_warns_but_does_not_block(session):
    d = session.studio.design
    ia = d.add_interactor("Setter", SymbolType.EDIT, SymbolSize.SMALL, [d.add_prop_change("SetX", "NoSuchProp", "1")])
    d.assign_interactor("T_Chair", ia)
    report = session.validate()
    assert "OAP-PROP-UNKNOWN" in [f.code for f in report.findings] and report.can_generate


def test_stale_source_article_is_a_warning_and_missing_blocks(session):
    from models.oap_studio.model import OcdKey
    art = session.studio.project.articles[session.studio.project.types[0].bindings[0].article]
    session.studio.project.articles[art.uid] = type(art)(art.uid, art.source, art.key, art.label, "f1:old",
                                                          art.covered_article_nrs)
    assert "OAP-ART-STALE" in [f.code for f in session.validate().findings]
    gone = session.studio.project.add_article(OcdKey("MK", "DM", "REMOVED"), "gone", "x")
    session.assign("T_Chair", gone.uid)
    report = session.validate()
    assert "OAP-ART-MISSING" in [f.code for f in report.findings] and not report.can_generate


# ============================================================================================ assets
def _image_design(session, size="tile_small", languages=("",)):
    d = session.studio.design
    iid = da.build_image_set(d, "pic", size, "", "", languages, (1, 2))
    ia, choice = d.add_choicelist_interactor("Pick", "Pick")
    d.add_choice_item(choice, d.add_no_action("Opt"), "Opt", iid)
    d.assign_interactor("T_Chair", ia)
    session.touch()
    return iid


def test_missing_images_block_generation_and_name_each_slot(session):
    _image_design(session, languages=("", "en"))
    g = session.generate()
    assert not g.success and g.stage == "validation"
    missing = [f for f in g.findings if f.code == "OAP-ASSET-MISSING"]
    assert len(missing) == 4 and all(f.blocking and f.where[0] == "image:IMG_pic" for f in missing)
    assert not package(session).exists()


def test_valid_images_are_imported_and_delivered(session, tmp_path):
    _image_design(session)
    write_png(tmp_path / "a1.png", 50, 50)
    write_png(tmp_path / "a2.png", 100, 100, color_type=6)                      # RGBA is allowed
    session.import_asset(("IMG_pic", "", 1), str(tmp_path / "a1.png"))
    session.import_asset(("IMG_pic", "", 2), str(tmp_path / "a2.png"))
    g = session.generate()
    assert g.success, g.message
    delivered = package(session) / "images" / "default"
    assert (delivered / "tile_small-dpr1" / "pic.png").read_bytes() == (tmp_path / "a1.png").read_bytes()
    assert (delivered / "tile_small-dpr2" / "pic.png").is_file()
    assert any(f.name == "images/default/tile_small-dpr1/pic.png" for f in g.files)
    assert (package(session) / "oap_image.csv").read_text(encoding="utf-8").count("images/default/") == 2


@pytest.mark.parametrize("kind,args,fragment", [
    ("wrong size", dict(width=60, height=50), "expected 50x50"),
    ("grayscale", dict(width=50, height=50, color_type=0), "grayscale"),
    ("palette", dict(width=50, height=50, color_type=3), "palette"),
    ("16 bit", dict(width=50, height=50, bit_depth=16), "16 bit"),
    ("interlaced", dict(width=50, height=50, interlace=1), "interlaced"),
])
def test_noncompliant_images_are_refused_on_import(session, tmp_path, kind, args, fragment):
    _image_design(session)
    path = tmp_path / "bad.png"
    path.write_bytes(make_png(args.pop("width"), args.pop("height"), **args))
    with pytest.raises(SessionError, match=fragment):
        session.import_asset(("IMG_pic", "", 1), str(path))
    assert ("IMG_pic", "", 1) not in session.studio.assets


def test_non_png_is_refused_and_conversion_makes_it_compliant(session, tmp_path):
    _image_design(session)
    PIL = pytest.importorskip("PIL.Image")
    src = tmp_path / "photo.jpg"
    PIL.new("RGB", (300, 120), (200, 10, 10)).save(src)
    with pytest.raises(SessionError, match="not a PNG"):
        session.import_asset(("IMG_pic", "", 1), str(src))
    notes = session.import_asset(("IMG_pic", "", 1), str(src), convert=True)
    assert any("aspect ratio" in n for n in notes)                               # stretching is announced
    entry = session.studio.assets[("IMG_pic", "", 1)]
    assert (entry.width, entry.height, entry.converted) == (50, 50, True)
    assert src.read_bytes()[:3] == b"\xff\xd8\xff"                               # original untouched
    session.import_asset_all_dprs("IMG_pic", "", str(src))
    assert [(e.width, e.height) for k, e in sorted(session.studio.assets.items())] == [(50, 50), (100, 100)]
    assert all(st.ok for st in session.slot_statuses())


def test_deleted_or_changed_asset_file_is_detected_before_generation(session, tmp_path):
    _image_design(session)
    for dpr, px in ((1, 50), (2, 100)):
        write_png(tmp_path / f"i{dpr}.png", px, px)
        session.import_asset(("IMG_pic", "", dpr), str(tmp_path / f"i{dpr}.png"))
    stored = session.assets_dir / session.studio.assets[("IMG_pic", "", 1)].path
    stored.write_bytes(make_png(50, 50, color_type=6))                           # changed after import
    assert "OAP-ASSET-INVALID" in [f.code for f in session.validate().findings]
    stored.unlink()
    assert "OAP-ASSET-FILE" in [f.code for f in session.validate().findings]
    assert not session.generate().success


def test_import_before_first_save_asks_to_save(tmp_path):
    s = make_session(tmp_path)
    s.new_project("Unsaved", "mk", "demo", ("en",))
    s.studio.design.add_image_set("a", ImageSize("tile_small"))
    write_png(tmp_path / "x.png", 50, 50)
    with pytest.raises(SessionError, match="Save the project first"):
        s.import_asset(("IMG_a", "", 1), str(tmp_path / "x.png"))


def test_orphan_asset_is_information_and_not_delivered(session, tmp_path):
    _image_design(session)
    for dpr, px in ((1, 50), (2, 100)):
        write_png(tmp_path / f"i{dpr}.png", px, px)
        session.import_asset(("IMG_pic", "", dpr), str(tmp_path / f"i{dpr}.png"))
    # remove the image set from the design (references first), keep the registered files
    d = session.studio.design
    d.choices["ACH_Pick"].items[0].image = ""
    de.remove_image_set(d, "IMG_pic")
    codes = [f.code for f in session.validate().findings]
    assert "OAP-ASSET-ORPHAN" in codes
    assert session.generate().success and not list(package(session).glob("images"))


def test_list_image_size_is_a_warning_not_an_error(session, tmp_path):
    d = session.studio.design
    iid = da.build_image_set(d, "lst", "list_default", "", "", [""], (1, 2))
    ia, choice = d.add_choicelist_interactor("L", "L")
    d.add_choice_item(choice, d.add_no_action("O"), "O", iid)
    d.assign_interactor("T_Chair", ia)
    write_png(tmp_path / "l1.png", 60, 20)
    write_png(tmp_path / "l2.png", 100, 36)
    session.import_asset(("IMG_lst", "", 1), str(tmp_path / "l1.png"))
    session.import_asset(("IMG_lst", "", 2), str(tmp_path / "l2.png"))
    report = session.validate()
    assert "OAP-ASSET-SIZE" in [f.code for f in report.findings] and report.can_generate


# ============================================================================================ generation
def test_successful_generation_package_is_complete(session):
    g = session.generate()
    assert g.success and g.stage == "done"
    pkg = package(session)
    assert all((pkg / n).is_file() for n in EXPECTED_FILES) and len(EXPECTED_FILES) == 23        # 22 tables + descriptor
    assert (pkg / "generation_report.json").is_file() and (pkg / "generation_report.txt").is_file()
    listed = {f.name: f.sha256 for f in g.files}
    for name in EXPECTED_FILES:
        assert listed[name] == hashlib.sha256((pkg / name).read_bytes()).hexdigest()
    report = json.loads((pkg / REPORT_JSON).read_text(encoding="utf-8"))
    assert report["success"] is True and {a["source"] for a in report["articles"]} == {"ocd", "metatype"}
    assert [t["table"] for t in report["tables"]][0] == "oap_version.csv"
    assert not list(pkg.parent.glob(".*tmp*")) and not list(pkg.parent.glob(".*bak*"))          # no leftovers


def test_repeated_generation_is_byte_identical(session):
    session.generate()
    first = tree_hash(package(session))
    session.generate(overwrite=True)
    assert tree_hash(package(session)) == first                               # tables, inp_descr and report alike


def test_two_independent_sessions_produce_identical_packages(tmp_path):
    hashes = []
    for name in ("a", "b"):
        root = tmp_path / name
        s = project_with_design(make_session(root), root)
        assert s.generate().success
        hashes.append(tree_hash(package(s)))
    assert hashes[0] == hashes[1]


def test_existing_destination_is_protected_until_confirmed(session):
    session.generate()
    marker = package(session) / "oap_version.csv"
    before = marker.read_bytes()
    (package(session) / "keep.txt").write_text("mine", encoding="utf-8")
    g = session.generate()
    assert not g.success and g.needs_overwrite_confirmation and g.stage == "destination"
    assert (package(session) / "keep.txt").read_text(encoding="utf-8") == "mine" and marker.read_bytes() == before
    assert session.generate(overwrite=True).success
    assert not (package(session) / "keep.txt").exists()                       # replaced as a whole, after confirmation


def test_overwrite_refuses_a_folder_that_is_not_an_oap_package(session):
    target = package(session)
    target.mkdir(parents=True)
    (target / "thesis.docx").write_text("precious", encoding="utf-8")
    g = session.generate(overwrite=True)
    assert not g.success and "not an OAP package" in g.message
    assert (target / "thesis.docx").read_text(encoding="utf-8") == "precious"


def test_a_file_in_the_way_is_refused(session):
    Path(session.studio.settings.destination).mkdir(parents=True)
    package(session).write_text("a file", encoding="utf-8")
    g = session.generate(overwrite=True)
    assert not g.success and "not a folder" in g.message


def test_empty_existing_folder_is_filled_without_confirmation(session):
    package(session).mkdir(parents=True)
    assert session.generate().success


def test_missing_destination_setting_is_reported(session):
    session.set_destination("")
    g = session.generate()
    assert not g.success and g.stage == "destination"


def test_failure_during_writing_leaves_no_partial_output(session, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(asset_service, "deliver", boom)
    g = session.generate()
    assert not g.success and g.stage == "write" and "disk full" in g.message
    assert not package(session).exists()
    assert not [p for p in Path(session.studio.settings.destination).iterdir()]          # temp folder removed


def test_failure_keeps_an_existing_package_intact_and_recovery_works(session, monkeypatch):
    session.generate()
    before = tree_hash(package(session))
    real = asset_service.deliver
    monkeypatch.setattr(asset_service, "deliver", lambda *a, **k: (_ for _ in ()).throw(OSError("no space")))
    g = session.generate(overwrite=True)
    assert not g.success and tree_hash(package(session)) == before
    monkeypatch.setattr(asset_service, "deliver", real)
    assert session.generate(overwrite=True).success                                     # recovery: next run succeeds


def test_verification_failure_is_not_reported_as_success(session, monkeypatch):
    real_write = Path.write_bytes

    def corrupt(self, data):
        return real_write(self, data[:-1] if self.name == "oap_type.csv" else data)
    monkeypatch.setattr(Path, "write_bytes", corrupt)
    g = session.generate()
    assert not g.success and "does not match" in g.message and not package(session).exists()


def test_unexpected_exception_cleans_up_and_propagates(session, monkeypatch):
    monkeypatch.setattr(asset_service, "deliver", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bug")))
    with pytest.raises(RuntimeError):
        session.generate()
    assert not [p for p in Path(session.studio.settings.destination).iterdir()]


def test_progress_is_reported_in_order(session):
    seen = []
    session.generate(progress=lambda i, n, m: seen.append((i, m)))
    assert [i for i, _ in seen] == list(range(len(seen))) and seen[0][1].startswith("Validating") and seen[-1][1] == "Done"


def test_sources_are_not_modified_by_validation_or_generation(tmp_path):
    s = project_with_design(make_session(tmp_path), tmp_path)
    before = tree_hash(tmp_path / "ocd")
    s.validate()
    assert s.generate().success
    assert tree_hash(tmp_path / "ocd") == before


def test_generation_report_lists_findings_by_where_and_is_json_clean(session):
    session.studio.design.add_text("t", {"en": "x"})
    g = session.generate()
    data = json.loads(g.to_json())
    assert data["findings"] and all("where" in f and "code" in f for f in data["findings"])
    assert "finished_at" not in g.to_json() and "T" not in data["input_fingerprint"]


def test_input_fingerprint_changes_with_the_design_not_with_the_destination(session):
    a = generation.input_fingerprint(session.studio)
    session.set_destination("elsewhere")
    assert generation.input_fingerprint(session.studio) == a
    session.studio.design.add_text("new")
    assert generation.input_fingerprint(session.studio) != a


def test_source_record_inventory_projects_live_records_and_relationships():
    from services.oap_studio.record_inventory import source_record_inventory

    project, design = kitchen_sink()
    studio = StudioProject(project, design)
    records = source_record_inventory(studio)
    by_table = {}
    for record in records:
        by_table.setdefault(record.table, []).append(record)

    assert by_table["type"]
    assert by_table["interactor"]
    assert by_table["action"]
    assert by_table["actionchoice"]
    assert by_table["actionlist"]
    assert by_table["object"]
    assert by_table["text"]

    # Interactor ownership and action assignment are derived from the same live registries.
    owned = [record for record in by_table["interactor"] if record.owners]
    assert owned
    action_refs = [ref for record in by_table["action"] for ref in record.references]
    assert any(ref.relation == "interactor" for ref in action_refs)

    # Generated child-table rows must expose their owning parent records too.
    action_lists = [ref for record in by_table["actionlist"] for ref in record.references]
    assert any(ref.source_id.startswith("ACH_") for ref in action_lists)
    property_rows = by_table.get("propeditprops", []) + by_table.get("propeditclasses", [])
    if property_rows:
        assert all(record.references for record in property_rows)
        assert all(any(ref.source_id.startswith("PE_") for ref in record.references)
                   for record in property_rows)

    # Inventory is a projection only: asking for it cannot mutate the export model.
    from services.oap_studio.oap_tables import generate_tables
    assert generate_tables(project, design).files == generate_tables(studio.project, studio.design).files


def test_reprovisioning_never_appends_standard_actions_to_customized_interactor(session):
    session.add_type("OAP_DeskCustom")
    design = session.studio.design
    interactor = design.interactors["IA_DESKCUSTOM_ADD"]
    standard_action = "AC_CO_DESKCUSTOM_ADD"
    interactor.actions.remove(standard_action)
    de.mark_customized(design, "interactor", interactor.id)

    session._provision_type_design(session.studio, "OAP_DeskCustom")

    assert standard_action not in interactor.actions
    assert de.record_lifecycle(design, "interactor", interactor.id) == "customized"


def test_validation_snapshot_fingerprint_changes_when_an_imported_image_changes(session, tmp_path):
    design = session.studio.design
    design.add_image_set("fingerprint", ImageSize("tile_small"))
    write_png(tmp_path / "fingerprint.png", 50, 50)
    session.import_asset(("IMG_fingerprint", "", 1), str(tmp_path / "fingerprint.png"))
    session.validate()
    before = session._last_validation_fingerprint
    entry = session.studio.assets[("IMG_fingerprint", "", 1)]
    asset_path = session.assets_dir / entry.path
    write_png(asset_path, 48, 48, color_type=6)
    assert session._validation_fingerprint(session.studio) != before


def test_reprovisioning_preserves_customized_empty_material_choice(session):
    session.add_type("OAP_DeskCustom")
    design = session.studio.design
    action = design.actions["AC_choice_DESKCUSTOM_MATERIAL"]
    choice = design.choices[action.parameter]
    de.remove_choice_item(design, choice.id, 0)
    de.mark_customized(design, "actionchoice", choice.id)
    de.mark_customized(design, "actionlist", choice.list_id)

    session._provision_type_design(session.studio, "OAP_DeskCustom")

    assert choice.items == []
    assert de.record_lifecycle(design, "actionchoice", choice.id) == "customized"
    assert de.record_lifecycle(design, "actionlist", choice.list_id) == "customized"


def test_service_level_edits_mark_records_customized_without_the_ui(session):
    session.add_type("OAP_Svc")
    d = session.studio.design
    ia = d.interactors["IA_SVC_ADD"]
    action_id = ia.actions[0]
    de.set_action_condition(d, action_id, "x = 1")
    assert de.record_lifecycle(d, "action", action_id) == "customized"
    de.set_interactor_condition(ia, "y = 1", d)
    de.remove_action_from_interactor(d.interactors["IA_SVC_DELETE"], d.interactors["IA_SVC_DELETE"].actions[0], d)
    assert de.record_lifecycle(d, "interactor", "IA_SVC_ADD") == "customized"
    assert de.record_lifecycle(d, "interactor", "IA_SVC_DELETE") == "customized"
    de.move_interactor(d, "OAP_Svc", "IA_SVC_ADD", 1)
    assert de.record_lifecycle(d, "type", "OAP_Svc") == "customized"
    with pytest.raises(de.DesignError):
        de.set_action_condition(d, "AC_missing", "z")


def test_cached_validation_is_not_reused_after_the_source_state_changes(session):
    report = session.validate()
    assert session.last_validation is report
    before = session._validation_fingerprint(session.studio)
    session.hub.ocd = type(session.hub.ocd).__new__(type(session.hub.ocd))     # a different loaded source object
    assert session._validation_fingerprint(session.studio) != before
