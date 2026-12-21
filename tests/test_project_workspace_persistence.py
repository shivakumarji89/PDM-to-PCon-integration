import json
from pathlib import Path

import pytest

from core.application_context import ApplicationContext
from models.article import Article
from models.mdb_export_session import MdbExportSession
from models.product import Product
from models.snapshot import Snapshot


def _snapshot(product_id, code, article_code):
    product = Product(id=product_id, code=code, name=f"Product {code}")
    return Snapshot(
        id=f"snapshot-{product_id}",
        product=product,
        articles=[Article(id=f"article-{product_id}", code=article_code)],
    )


def _context(session_dir):
    context = ApplicationContext()
    context.mdb_export_session_service.store_dir = Path(session_dir)
    return context


def test_project_round_trip_restores_pdm_mdb_snapshots_source_and_export_session(tmp_path):
    session_dir = tmp_path / "sessions"
    source = _context(session_dir)
    pdm = _snapshot("pdm-1", "PDM-PRODUCT", "PDM-ARTICLE")
    mdb = _snapshot("mdb-1", "MDB-PRODUCT", "MDB-ARTICLE")
    exported = _snapshot("export-1", "EXPORT-PRODUCT", "EXPORT-ARTICLE")
    qa = _snapshot("qa-1", "QA-PRODUCT", "QA-ARTICLE")
    source.register_pdm_snapshot(pdm)
    source.register_mdb_import_snapshot(mdb)
    source.register_mdb_export_snapshot(exported)
    source.register_qa_snapshot(qa)
    source.register_maintenance_repository_info({
        "name": "Tables Series",
        "path": str(tmp_path / "repository"),
        "ocd_path": str(tmp_path / "repository" / "pcr_data_com_ocd.mdb"),
        "is_template": False,
    })
    source.activate_snapshot_source("mdb_import")

    mdb_file = tmp_path / "pcr_data_com_ocd.mdb"
    mdb_file.touch()
    session = MdbExportSession(
        product_key="id:pdm-1",
        mdb_path=str(mdb_file),
        product_code="PDM-PRODUCT",
        package_id=11,
        comgroup_id=22,
        program_code="PROGRAM",
        series_id="SERIES",
        article_map={"PDM-ARTICLE": {
            "mdb_id": 333, "source_ids": ["article-pdm-1"],
            "source_codes": ["PDM-ARTICLE.01"],
        }},
        scheme_map={"PDM-ARTICLE": 444},
        workflow_status={"articles": {"status": "exported", "counts": {"inserted": 1}}},
    )
    source.mdb_export_session_service.save(session)

    project_path = source.project_service.save_project(
        tmp_path / "complete.mkproj", current_step="product", active_module="qa_validation"
    )
    document = json.loads(project_path.read_text(encoding="utf-8"))
    assert document["version"] == 3
    assert document["active_module"] == "qa_validation"
    assert document["snapshot_source"] == "mdb_import"
    assert document["pdm_snapshot"]["product"]["code"] == "PDM-PRODUCT"
    assert document["mdb_import_snapshot"]["product"]["code"] == "MDB-PRODUCT"
    assert document["mdb_export_snapshot"]["product"]["code"] == "EXPORT-PRODUCT"
    assert document["qa_snapshot"]["product"]["code"] == "QA-PRODUCT"
    assert document["mdb_export_session"]["mdb_path"] == str(mdb_file)
    assert document["mdb_export_session"]["article_map"]["PDM-ARTICLE"]["mdb_id"] == 333

    restored = _context(session_dir)
    project = restored.project_service.load_project(project_path)

    assert restored.pdm_snapshot.product.code == "PDM-PRODUCT"
    assert restored.mdb_import_snapshot.product.code == "MDB-PRODUCT"
    assert restored.mdb_export_snapshot.product.code == "EXPORT-PRODUCT"
    assert restored.qa_snapshot.product.code == "QA-PRODUCT"
    assert restored.snapshot_source == "mdb_import"
    assert restored.active_snapshot is restored.mdb_import_snapshot
    assert restored.maintenance_repository_info["path"] == str(tmp_path / "repository")
    recovered = restored.mdb_export_session_service.get_active(restored.pdm_snapshot)
    assert recovered.mdb_path == str(mdb_file)
    assert recovered.package_id == 11
    assert recovered.article_map["PDM-ARTICLE"]["mdb_id"] == 333
    assert recovered.scheme_map["PDM-ARTICLE"] == 444
    assert recovered.workflow_status["articles"]["counts"]["inserted"] == 1
    assert project.selected_product.code == "MDB-PRODUCT"
    assert project.active_module == "qa_validation"
    assert project.current_step.value == "product"


def test_project_round_trip_keeps_mdb_session_reference_when_file_is_missing(tmp_path):
    session_dir = tmp_path / "sessions"
    context = _context(session_dir)
    pdm = _snapshot("pdm-2", "PRODUCT-2", "BASE-2")
    context.register_pdm_snapshot(pdm)
    missing_mdb = tmp_path / "missing.mdb"
    context.mdb_export_session_service.save(MdbExportSession(
        product_key="id:pdm-2", mdb_path=str(missing_mdb), package_id=17,
        article_map={"BASE-2": {"mdb_id": 71}},
    ))
    path = context.project_service.save_project(tmp_path / "missing-link.mkproj")

    restored = _context(session_dir)
    restored.project_service.load_project(path)
    session = restored.mdb_export_session_service.load(restored.pdm_snapshot)
    assert session is not None
    assert session.mdb_path == str(missing_mdb)
    with pytest.raises(Exception, match="no longer exists"):
        restored.mdb_export_session_service.get_active(restored.pdm_snapshot)


def test_v1_project_still_loads_as_pdm_snapshot(tmp_path):
    context = _context(tmp_path / "sessions")
    snapshot = _snapshot("legacy-1", "LEGACY", "OLD-ARTICLE")
    path = tmp_path / "legacy.mkproj"
    path.write_text(json.dumps({
        "format": "mkproj",
        "version": 1,
        "name": "Legacy",
        "current_step": "articles",
        "snapshot": __import__(
            "services.snapshot_serialization", fromlist=["snapshot_to_dict"]
        ).snapshot_to_dict(snapshot),
    }), encoding="utf-8")

    project = context.project_service.load_project(path)
    assert project.name == "Legacy"
    assert context.pdm_snapshot.product.code == "LEGACY"
    assert context.snapshot_source == "pdm"
    assert context.active_snapshot is context.pdm_snapshot
    assert context.mdb_import_snapshot is None
