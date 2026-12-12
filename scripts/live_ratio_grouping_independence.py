"""Reserved metadata groups must not change with the Class Creation grouping basis (real ratio.mkproj)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.application_context import ApplicationContext
from services.mdb_grouping_metadata_export_service import MdbGroupingMetadataExportService as S

ctx = ApplicationContext(); ctx.mdb_export_session_service.store_dir = Path(sys.argv[2])
ctx.project_service.load_project(sys.argv[1]); snap = ctx.active_snapshot
entries = ctx.xocd_export_service.base_code_entries(snap)
svc = S(ctx); out = {}
for basis in ("range", "base_article", "article_set"):
    snap.class_grouping_basis = basis
    out[basis] = svc._groups(snap, entries)
print({b: {k: v for k, v in g.items()} for b, g in out.items()})
print("identical across bases:", out["range"] == out["base_article"] == out["article_set"])
print("base codes:", len({b for _, b in entries}))
