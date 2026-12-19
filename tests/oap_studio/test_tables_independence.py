"""Runtime independence: the table engine needs neither Create OAP, ebmkdb, a database nor the network."""
import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINE = sorted((ROOT / "services" / "oap_studio" / "oap_tables").glob("*.py")) + [ROOT / "models" / "oap_studio" / "design.py"]
FORBIDDEN_ROOTS = {"create_oap", "pyodbc", "subprocess", "socket", "urllib", "http", "requests", "ctypes", "winreg",
                   "sqlite3", "shutil"}
FORBIDDEN_PREFIXES = ("services.pdm", "services.metatype", "services.ocd_engine", "services.xocd", "core.pdm",
                      "repositories", "ui.", "PySide", "PyQt")


def imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


@pytest.mark.parametrize("path", ENGINE, ids=lambda p: p.name)
def test_no_forbidden_imports(path):
    for name in imports(path):
        assert name.split(".")[0] not in FORBIDDEN_ROOTS, f"{path.name} imports {name}"
        assert not name.startswith(FORBIDDEN_PREFIXES), f"{path.name} imports {name}"
        assert "ebmkdb" not in name.lower() and "pdm" not in name.lower().split(".")[-1]


@pytest.mark.parametrize("path", ENGINE, ids=lambda p: p.name)
def test_no_process_or_environment_access(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"system", "popen", "environ", "getenv", "startfile"}, f"{path.name}: .{node.attr}"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"eval", "exec", "__import__", "compile"}, path.name


def test_importing_the_engine_loads_no_create_oap_database_or_ui_module():
    """The repo's ``services/__init__`` itself imports the PDM service, so the baseline of importing ``services``
    alone is subtracted: what the engine adds on top must be free of Create OAP, database and UI modules."""
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import services;"
            "base=set(sys.modules); import services.oap_studio.oap_tables, models.oap_studio.design;"
            "new=sorted(m for m in set(sys.modules)-base);"
            "bad=[m for m in new if m.split('.')[0] in {'create_oap','pyodbc','PySide6','PyQt5','PyQt6','subprocess'} "
            "or m.startswith(('services.pdm','services.metatype','services.ocd_engine','services.xocd','ui.'))];"
            "print(','.join(bad)); sys.exit(1 if bad else 0)")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stdout + done.stderr


def test_engine_writes_nothing_unless_asked(tmp_path, monkeypatch):
    from services.oap_studio.oap_tables import generate_tables
    from tests.oap_studio.tables_fixtures import kitchen_sink
    monkeypatch.chdir(tmp_path)
    generate_tables(*kitchen_sink())
    assert list(tmp_path.iterdir()) == []
