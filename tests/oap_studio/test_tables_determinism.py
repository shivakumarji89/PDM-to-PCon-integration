"""Determinism and ordering: same input -> same bytes; insertion order must not leak into sorted tables."""
import random

from models.oap_studio.design import OapDesign, SymbolSize, SymbolType, symbol
from services.oap_studio.oap_tables import generate_tables
from tests.oap_studio.tables_fixtures import base_project, kitchen_sink, one_type


def test_two_runs_are_byte_identical():
    p, d = kitchen_sink()
    a, b = generate_tables(p, d), generate_tables(p, d)
    assert a.files == b.files


def test_two_independent_builds_are_byte_identical():
    a = generate_tables(*kitchen_sink())
    b = generate_tables(*kitchen_sink())
    assert a.files == b.files


def test_generation_does_not_mutate_the_inputs():
    p, d = kitchen_sink()
    import copy
    before_p, before_d = copy.deepcopy(p), copy.deepcopy(d)
    generate_tables(p, d)
    assert p.articles == before_p.articles and p.types == before_p.types
    assert d.interactors == before_d.interactors and d.texts == before_d.texts and d.actions == before_d.actions


def _build(order):
    p = base_project()
    one_type(p, "T1", "1")
    d = OapDesign()
    for name in order:
        ia = d.add_interactor(name, SymbolType.EDIT, SymbolSize.SMALL, [d.add_prop_change(name, "Color", symbol(name))])
        d.set_position(ia, 0, 0, 1)
        d.assign_interactor("T1", ia)
    return generate_tables(p, d)


def test_sorted_tables_do_not_depend_on_insertion_order():
    names = ["Zeta", "alpha", "Beta", "gamma", "Delta"]
    base = _build(names)
    for _ in range(5):
        shuffled = names[:]
        random.Random(len(shuffled) + _).shuffle(shuffled)
        other = _build(shuffled)
        for stem in ("interactor", "symboldisplay", "action", "numtripel", "propchange", "text"):
            assert other.files[f"oap_{stem}.csv"] == base.files[f"oap_{stem}.csv"], stem


def test_type_interactor_list_keeps_user_order():
    r = _build(["B", "A", "C"])
    assert r.rows("type")[0][5] == "IA_B,IA_A,IA_C"


def test_ordering_is_ascii_not_locale():
    r = _build(["b", "A", "c", "D"])
    assert [row[0] for row in r.rows("interactor")] == ["IA_A", "IA_D", "IA_b", "IA_c"]


def test_no_timestamps_or_environment_in_output():
    r = generate_tables(*kitchen_sink())
    blob = b"".join(r.files.values())
    import datetime
    assert str(datetime.date.today().year).encode() not in blob


def test_write_to_writes_exactly_the_23_files_atomically(tmp_path):
    r = generate_tables(*kitchen_sink())
    written = r.write_to(tmp_path / "out")
    assert len(written) == 23
    assert sorted(f.name for f in (tmp_path / "out").iterdir()) == sorted(r.files)
    for path in written:
        assert path.read_bytes() == r.files[path.name]
    r.write_to(tmp_path / "out")                       # overwrite is idempotent
    assert not [f for f in (tmp_path / "out").iterdir() if f.name.endswith(".tmp")]
