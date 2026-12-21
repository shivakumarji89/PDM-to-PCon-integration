"""Row selection must drive the QLineEdit-based base-length input (no QSpinBox API)."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit

from ui.pages import articles_page
from ui.pages.articles_page import ArticlesPage

SOURCE = Path(articles_page.__file__).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def _app():
    return QApplication.instance() or QApplication([])


class _Item:
    def __init__(self, record):
        self._record = record

    def data(self, role):
        return self._record if role == Qt.ItemDataRole.UserRole else None


def _page_stub(record):
    selection = SimpleNamespace(selectedRows=lambda: [SimpleNamespace(row=lambda: 0)])
    table = SimpleNamespace(selectionModel=lambda: selection, item=lambda r, c: _Item(record))
    return SimpleNamespace(_table=table, _base_len_spin=QLineEdit(), _populating=True)


def test_no_spinbox_api_is_used_on_base_length_input():
    assert "self._base_len_spin = QLineEdit(" in SOURCE
    assert not re.search(r"_base_len_spin\.(setValue|value|setRange|setMinimum|setMaximum)\(", SOURCE)


def test_base_row_selection_sets_longest_reduced_length(_app):
    members = [SimpleNamespace(reduced_article="ABC"), SimpleNamespace(reduced_article="ABCDE"),
               SimpleNamespace(reduced_article="")]
    stub = _page_stub(("__base__", None, members))
    ArticlesPage._on_row_selected(stub)
    assert stub._base_len_spin.text() == "5"


def test_member_row_selection_sets_its_reduced_length(_app):
    stub = _page_stub(("member", SimpleNamespace(reduced_article="ABCD")))
    ArticlesPage._on_row_selected(stub)
    assert stub._base_len_spin.text() == "4"
