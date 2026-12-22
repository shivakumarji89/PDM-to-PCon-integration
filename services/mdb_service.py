"""MDB (Microsoft Access) read/write service.

Writing an ``.mdb`` requires the ACE OLEDB provider, which on this machine is
installed for 32-bit only. The application runs under 64-bit Python (no ACE
provider), so all database work is delegated to a 32-bit PowerShell bridge
(``resources/mdb_bridge.ps1``) that opens the file via ADODB and applies a JSON
batch of operations in a single session.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from services.base_service import BaseService

_log = logging.getLogger(__name__)

#: 32-bit Windows PowerShell - the only host with a working ACE OLEDB provider.
_PS32 = r"C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe"

#: Bridge script, resolved relative to the repository root.
_BRIDGE = Path(__file__).resolve().parent.parent / "resources" / "mdb_bridge.ps1"


#: Lightweight provider probe, run in the same 32-bit host as the bridge. It
#: instantiates the ACE OLEDB data-source COM object (no MDB file is opened), which
#: fails when the provider is missing, mis-registered or of the wrong bitness.
_PROVIDER_PROGID = "Microsoft.ACE.OLEDB.16.0"
_PROBE_SCRIPT = (
    "$t=[Type]::GetTypeFromProgID('" + _PROVIDER_PROGID + "');"
    "if(-not $t){exit 3};"
    "try{$o=[Activator]::CreateInstance($t);"
    "[void][Runtime.InteropServices.Marshal]::ReleaseComObject($o)}catch{exit 4};"
    "exit 0"
)
_PROBE_TIMEOUT_SECONDS = 60
#: Upper bounds that only guard against a hung PowerShell/ADODB child (a read normally takes seconds, a
#: large export minutes). subprocess.run kills the child on expiry, so the worker never hangs forever.
_READ_TIMEOUT_SECONDS = 600
_WRITE_TIMEOUT_SECONDS = 3600

PROVIDER_MISSING_TITLE = "MDB Reader Dependency Missing"
PROVIDER_MISSING_MESSAGE = (
    f"{PROVIDER_MISSING_TITLE}\n\n"
    "Microsoft Access Database Engine (ACE OLEDB 16.0, 32-bit) is required to read "
    "MDB files using this application.\n\n"
    "The required provider was not detected or could not be initialized in the "
    "32-bit PowerShell environment.\n\n"
    "Please contact your IT support to install or configure the compatible database engine."
)


class MDBProviderUnavailableError(RuntimeError):
    """The ACE OLEDB provider cannot be used; ``str(error)`` is user-facing."""

    def __init__(self, reason: str = "") -> None:
        super().__init__(PROVIDER_MISSING_MESSAGE)
        self.reason = reason


@dataclass
class MDBOpResult:
    """Outcome of a single bridge operation."""

    op: str
    ok: bool
    error: str | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    inserted: int = 0
    updated: int = 0
    generated_ids: dict[str, int] = field(default_factory=dict)


@dataclass
class MDBBatchResult:
    """Outcome of a whole bridge batch."""

    ok: bool
    results: list[MDBOpResult] = field(default_factory=list)
    #: Bridge-side stage timing (parse/open/ops/commit ms, keyed vs SQL statement counts) plus
    #: ``process_ms``, the wall time of the whole PowerShell child. Empty for old bridges/failures.
    timing: dict[str, Any] = field(default_factory=dict)

    def first_error(self) -> str | None:
        for r in self.results:
            if not r.ok:
                if r.op == "provider":
                    return r.error  # already a complete, user-facing message
                return f"{r.op}({r.error})"
        return None


class MDBService(BaseService):
    """Interface to MDB (Access) operations via the 32-bit ADODB bridge."""

    # -- Environment -----------------------------------------------------

    @staticmethod
    def is_available() -> bool:
        """True when the 32-bit PowerShell host and bridge script both exist."""
        return os.path.isfile(_PS32) and _BRIDGE.is_file()

    #: Successful probe result, cached for the process (a failure is re-probed
    #: so installing the provider takes effect without restarting the app).
    _provider_ok: bool = False

    def check_provider(self) -> tuple[bool, str]:
        """Return ``(usable, reason)`` for the ACE provider in the bridge's host.

        Verifies that the provider COM class can actually be created by the same
        32-bit PowerShell used for MDB reads. No MDB file is opened.
        """
        if MDBService._provider_ok:
            return True, ""
        if not os.path.isfile(_PS32):
            return False, "32-bit Windows PowerShell was not found."
        if not _BRIDGE.is_file():
            return False, "MDB bridge script was not found."
        try:
            proc = subprocess.run(
                [_PS32, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _PROBE_SCRIPT],
                capture_output=True, text=True, timeout=_PROBE_TIMEOUT_SECONDS,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (OSError, subprocess.SubprocessError) as error:
            return False, f"Provider probe could not run: {error}"
        if proc.returncode == 0:
            MDBService._provider_ok = True
            return True, ""
        detail = {3: "provider is not registered", 4: "provider could not be initialized"}.get(
            proc.returncode, f"probe exited with code {proc.returncode}"
        )
        return False, f"{_PROVIDER_PROGID}: {detail}."

    def require_provider(self) -> None:
        """Raise :class:`MDBProviderUnavailableError` when the provider is unusable."""
        ok, reason = self.check_provider()
        if not ok:
            _log.warning("MDB provider unavailable: %s", reason)  # IT diagnostic; the UI shows the plain message
            raise MDBProviderUnavailableError(reason)

    # -- File-level helpers (no ACE provider needed) ---------------------

    @staticmethod
    def copy_template(template_path: str | Path, dest_path: str | Path) -> None:
        """Copy a template ``.mdb`` to the destination, creating parent dirs."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(template_path, dest)

    # -- Batch execution -------------------------------------------------

    def execute_batch(self, mdb_path: str | Path, ops: list[dict[str, Any]], transaction: bool = False) -> MDBBatchResult:
        """Run a list of operations against ``mdb_path`` in one ADODB session.

        Each op is a dict: ``delete``/``insert``/``update``/``query`` (see
        ``resources/mdb_bridge.ps1`` for the accepted shapes). When
        ``transaction`` is set the whole batch is wrapped in one ADODB
        transaction (committed only if every op succeeds), so a partial failure
        leaves the file unchanged. Insert operations may name an AutoNumber
        ``identity`` column containing symbolic tokens; ``{"$ref": token}``
        values resolve to earlier inserts' generated IDs in that transaction.
        Query-only batches open the connection read-only.
        """
        if not self.is_available():
            return MDBBatchResult(
                ok=False,
                results=[MDBOpResult(op="env", ok=False, error="32-bit PowerShell/ACE bridge unavailable")],
            )
        # Same preflight as read_tables, but as a failed result (callers already
        # handle ``batch.ok``), so no bridge operation runs without a usable provider.
        provider_ok, provider_reason = self.check_provider()
        if not provider_ok:
            _log.warning("MDB provider unavailable: %s", provider_reason)  # IT diagnostic only
            return MDBBatchResult(
                ok=False,
                results=[MDBOpResult(op="provider", ok=False, error=PROVIDER_MISSING_MESSAGE)],
            )

        payload = {"mdb": str(Path(mdb_path)), "ops": ops, "transaction": bool(transaction)}
        read_only = all(op.get("op") == "query" for op in ops)
        timeout = _READ_TIMEOUT_SECONDS if read_only else _WRITE_TIMEOUT_SECONDS
        tmp_path = Path(tempfile.mkdtemp(prefix="mdb_bridge_"))
        in_path = tmp_path / "in.json"
        out_path = tmp_path / "out.json"
        try:
            in_path.write_text(json.dumps(payload), encoding="utf-8")

            started = time.perf_counter()
            try:
                proc = subprocess.run(
                    [
                        _PS32, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(_BRIDGE), "-InputPath", str(in_path),
                        "-OutputPath", str(out_path),
                    ],
                    capture_output=True, text=True, timeout=timeout,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
            except subprocess.TimeoutExpired:
                return MDBBatchResult(
                    ok=False,
                    results=[MDBOpResult(op="bridge", ok=False,
                                         error=f"MDB bridge timed out after {timeout} s and was stopped.")],
                )

            # The PowerShell/ADODB process can keep the output file handle
            # alive briefly after exiting. Read the file before cleanup and let
            # the OS/process finish independently of TemporaryDirectory teardown.
            if not out_path.is_file():
                err = (proc.stderr or proc.stdout or "no bridge output").strip()
                return MDBBatchResult(
                    ok=False,
                    results=[MDBOpResult(op="bridge", ok=False, error=err[:500])],
                )

            data = json.loads(out_path.read_text(encoding="utf-8-sig"))

            results = [
                MDBOpResult(
                    op=item.get("op", ""),
                    ok=bool(item.get("ok")),
                    error=item.get("error"),
                    rows=item.get("rows") or [],
                    inserted=int(item.get("inserted") or 0),
                    updated=int(item.get("updated") or 0),
                    generated_ids={k: int(v) for k, v in (item.get("generated_ids") or {}).items()},
                )
                for item in (data.get("results") or [])
            ]
            timing = dict(data.get("timing") or {})
            timing["process_ms"] = int((time.perf_counter() - started) * 1000)
            return MDBBatchResult(ok=bool(data.get("ok")), results=results, timing=timing)
        finally:
            # Best-effort cleanup. Windows may briefly retain ADODB/PowerShell
            # handles to out.json; failure to delete the temp file must not
            # interfere with the actual MDB result.
            try:
                shutil.rmtree(tmp_path, ignore_errors=True)
            except OSError:
                pass

    # -- Convenience wrappers -------------------------------------------

    def read_table(self, mdb_path: str | Path, sql: str) -> list[dict[str, Any]]:
        """Run a single SELECT and return its rows."""
        batch = self.execute_batch(mdb_path, [{"op": "query", "sql": sql}])
        if not batch.ok or not batch.results:
            return []
        return batch.results[0].rows

    def read_tables(self, mdb_path: str | Path, sql_by_name: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
        """Run multiple SELECTs in one MDB/ADODB session.

        This is substantially faster than calling ``read_table`` repeatedly,
        because the 32-bit PowerShell/ACE bridge is started only once.
        """
        if not sql_by_name:
            return {}
        # Fail once, clearly, before any table query rather than once per table.
        self.require_provider()
        ops = [{"op": "query", "sql": sql} for sql in sql_by_name.values()]
        batch = self.execute_batch(mdb_path, ops)
        names = list(sql_by_name)
        if not batch.results:
            raise RuntimeError(
                f"MDB batch read returned no results for {Path(mdb_path).name}."
            )

        # Do not silently convert a failed table query into an empty table.
        # Empty and failed are materially different during repository import.
        failures = []
        for index, name in enumerate(names):
            if index >= len(batch.results):
                failures.append(f"{name}: no bridge result returned")
                continue
            result = batch.results[index]
            if not result.ok:
                failures.append(f"{name}: {result.error or 'query failed'}")

        if failures:
            raise RuntimeError(
                f"MDB read failed for {Path(mdb_path).name}: "
                + "; ".join(failures)
            )

        return {
            name: batch.results[index].rows
            for index, name in enumerate(names)
        }

    def read_schema(self, mdb_path: str | Path) -> dict[str, list[dict[str, Any]]]:
        """Read Access table, column, index, primary-key and foreign-key metadata.

        Uses ADO OpenSchema through the same 32-bit bridge as normal MDB reads.
        The returned rowsets preserve provider column names so callers can inspect
        the exact constraints instead of inferring relationships from column names.
        """
        schema_ids = {
            "tables": 20,       # adSchemaTables
            "columns": 4,       # adSchemaColumns
            "indexes": 12,      # adSchemaIndexes
            "foreign_keys": 27, # adSchemaForeignKeys
            "primary_keys": 28, # adSchemaPrimaryKeys
        }
        ops = [{"op": "schema", "schema_id": schema_id} for schema_id in schema_ids.values()]
        batch = self.execute_batch(mdb_path, ops)
        if not batch.ok:
            raise RuntimeError(batch.first_error() or "MDB schema inspection failed.")
        if len(batch.results) != len(schema_ids):
            raise RuntimeError("MDB schema inspection returned an incomplete result.")
        output = {}
        for name, result in zip(schema_ids, batch.results):
            if not result.ok:
                raise RuntimeError(f"MDB {name} metadata query failed: {result.error or 'unknown error'}")
            output[name] = result.rows
        return output

    def clear_tables(self, mdb_path: str | Path, tables: list[str]) -> MDBBatchResult:
        """DELETE all rows from each named table."""
        return self.execute_batch(mdb_path, [{"op": "delete", "table": t} for t in tables])

    def insert_rows(self, mdb_path: str | Path, table: str, rows: list[dict[str, Any]]) -> MDBBatchResult:
        """Insert rows into a single table."""
        return self.execute_batch(mdb_path, [{"op": "insert", "table": table, "rows": rows}])
