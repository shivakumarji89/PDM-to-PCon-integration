

def test_mdb_prefix_resolves_items_without_notes_but_pdm_lengths_win():
    from services.article_identity import build_report, SOURCE_MDB_PREFIX, SOURCE_NOTES
    notes = {"NODLE100": None, "NODLE400": "8", "ABC12XY": "3"}
    rep = build_report(["NODLE100", "NODLE400", "ABC12XY"], notes, {}, {},
                       {"NODLE100": 8, "NODLE400": 8, "ABC12XY": 5})
    a, b, c = (rep.identities[k] for k in ("NODLE100", "NODLE400", "ABC12XY"))
    assert a.resolved and a.source == SOURCE_MDB_PREFIX and a.base_article == "NODLE100"
    assert b.source == SOURCE_NOTES
    assert c.source == SOURCE_NOTES and c.base_article == "ABC"
    assert not build_report(["NODLE100"], notes, {}, {}).identities["NODLE100"].resolved
