"""MDB read cache: file-identity invalidation, per-repository isolation, explicit refresh, launch counts."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from services import mdb_odb_metadata as odb
from services import mdb_read_cache as cache
from services.maintenance_repository_link_service import MaintenanceRepositoryLinkService
from services.mdb_reverse_engineering_service import MdbReverseEngineeringService


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def _mdb(tmp_path, name="a", body=b"x"):
    folder = tmp_path / name
    folder.mkdir()
    path = folder / "pcr_data_com_ocd.mdb"
    path.write_bytes(body)
    return path


class CountingMdb:
    """read_tables stand-in that counts bridge launches."""

    def __init__(self, articles, types):
        self.launches = 0
        self.articles, self.types = articles, types

    def read_tables(self, _path, queries):
        self.launches += 1
        out = {}
        for name in queries:
            out[name] = self.articles if name == "odb_articles" else self.types
        return out

    def read_table(self, _path, _sql):
        self.launches += 1
        return [{"reg_ProgramCode": "P", "reg_VersionMajor": 1, "reg_VersionMinor": 2, "reg_VersionBuild": 3}]


ARTICLES = [{"com_ArticleCode": "A1", "com_PackageID": 5, "com_OfmlTypeID": 1,
             "com_ODBMF": "hmx", "com_ODBPK": "pk", "com_ODBName": "n"}]
TYPES = [{"com_OfmlTypeID": 1, "com_PackageID": 5, "com_OfmlTypeLabel": "ANY"}]


def test_second_read_of_unchanged_mdb_does_not_launch_the_bridge(tmp_path):
    path, svc = _mdb(tmp_path), CountingMdb(ARTICLES, TYPES)
    first = odb.read(svc, path, 5)
    assert odb.read(svc, path, 5) == first == {"A1": ("ANY", "hmx", "pk", "n")}
    assert svc.launches == 1


def test_modified_file_is_a_miss(tmp_path):
    path, svc = _mdb(tmp_path), CountingMdb(ARTICLES, TYPES)
    odb.read(svc, path, 5)
    path.write_bytes(b"changed-and-longer")
    assert odb.cached(path, 5) is cache.MISS
    odb.read(svc, path, 5)
    assert svc.launches == 2


def test_explicit_refresh_rereads_an_unchanged_file(tmp_path):
    path, svc = _mdb(tmp_path), CountingMdb(ARTICLES, TYPES)
    odb.read(svc, path, 5)
    odb.read(svc, path, 5, refresh=True)
    assert svc.launches == 2


def test_repositories_never_share_entries(tmp_path):
    a, b = _mdb(tmp_path, "a", b"same"), _mdb(tmp_path, "b", b"same")  # identical size and content
    svc = CountingMdb(ARTICLES, TYPES)
    odb.read(svc, a, 5)
    assert odb.cached(b, 5) is cache.MISS
    assert odb.cached(a, 6) is cache.MISS  # another package of the same file is not reused either


def test_inspect_repository_uses_supplied_package_row_without_reading(tmp_path):
    path = _mdb(tmp_path)
    svc = CountingMdb(ARTICLES, TYPES)
    service = MaintenanceRepositoryLinkService(SimpleNamespace(mdb_service=svc))
    info = service.inspect_repository(path.parent, package_row={
        "reg_ProgramCode": "PRG", "reg_VersionMajor": 1, "reg_VersionMinor": 2, "reg_VersionBuild": 3})
    assert (info["code"], info["version"]) == ("PRG", "1.2.3") and svc.launches == 0
    # cached for later callers (e.g. Establish Repository Link)
    assert service.inspect_repository(path.parent)["code"] == "PRG" and svc.launches == 0
    service.inspect_repository(path.parent, refresh=True)
    assert svc.launches == 1


def test_locate_repository_is_filesystem_only_and_keeps_error_messages(tmp_path):
    svc = CountingMdb(ARTICLES, TYPES)
    service = MaintenanceRepositoryLinkService(SimpleNamespace(mdb_service=svc))
    with pytest.raises(ValueError, match="does not exist"):
        service.locate_repository(tmp_path / "missing")
    with pytest.raises(ValueError, match="does not contain"):
        service.locate_repository(tmp_path)
    assert service.locate_repository(_mdb(tmp_path).parent)["name"] == "a" and svc.launches == 0


def test_structural_read_carries_extra_queries_in_the_first_batch_only(tmp_path):
    batches = []

    class Svc:
        def read_tables(self, _path, queries):
            batches.append(list(queries))
            return {name: [{"k": name}] for name in queries}

    service = MdbReverseEngineeringService(SimpleNamespace(mdb_service=Svc()))
    path = _mdb(tmp_path)
    data = service.read(path, include_prices=True, extra_queries={"odb_ofml_types": "SELECT 1"})
    assert data.extras == {"odb_ofml_types": [{"k": "__extra__:odb_ofml_types"}]}
    assert any(q.startswith("__extra__:") for q in batches[0])
    assert not any(q.startswith("__extra__:") for batch in batches[1:] for q in batch)
    assert "__extra__:odb_ofml_types" not in data.tables
    assert len(batches) == 5  # one light batch + the four heavy tables, as before


def test_articles_page_odb_lookup_resolves_permutation_through_base():
    from ui.pages.articles_page import ArticlesPage

    page = ArticlesPage.__new__(ArticlesPage)
    page._odb_metadata_by_code = {"BASE1": ("ODB", "hmx", "pk", "W_BASE1")}
    assert page._odb_values_for_code("BASE1-A", "BASE1") == ("ODB", "hmx", "pk", "W_BASE1")
    assert page._odb_values_for_code("BASE1", "") == ("ODB", "hmx", "pk", "W_BASE1")
    # No stored ODB row: no manufacturer/program, but the geometry name W_<base> is proposed.
    assert page._odb_values_for_code("OTHER", "OTHER") == ("", "", "", "W_OTHER")
