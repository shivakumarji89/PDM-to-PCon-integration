"""Persistent repository ↔ PDM links used by Maintenance.

The registry stores confirmed relationships so Maintenance can reopen a known
published repository without rediscovering the PDM relationship.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from services import mdb_read_cache
from services.base_service import BaseService


class MaintenanceRepositoryLinkService(BaseService):
    """Persist and query confirmed Repository ↔ PDM relationships."""

    VERSION = 1
    OCD_FILE = "pcr_data_com_ocd.mdb"
    _INSPECT_CACHE_KEY = "repository_inspection"

    @property
    def _path(self) -> Path:
        return Path(self.context.config.repository_connection_registry)

    @staticmethod
    def _key(repository_path: str | Path) -> str:
        return str(Path(repository_path).resolve()).casefold()

    def _read(self) -> dict[str, Any]:
        path = self._path
        if not path.is_file():
            return {"version": self.VERSION, "connections": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("connections"), dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {"version": self.VERSION, "connections": {}}

    def _write(self, document: dict[str, Any]) -> None:
        path = self._path
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(document, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(path)

    def list_connections(self) -> list[dict[str, Any]]:
        """Return established links, ordered by repository path."""
        values = list(self._read()["connections"].values())
        return sorted(
            values,
            key=lambda item: str(item.get("repository", {}).get("path", "")).casefold(),
        )

    def get(self, repository_path: str | Path) -> dict[str, Any] | None:
        return self._read()["connections"].get(self._key(repository_path))

    def locate_repository(self, repository_path: str | Path) -> dict[str, Any]:
        """Filesystem-only validation of a repository folder (never opens the MDB).

        Raises the same ``ValueError`` messages as :meth:`inspect_repository`. Safe on the UI thread.
        """
        folder = Path(repository_path)
        if not folder.is_dir():
            raise ValueError("Selected repository folder does not exist.")

        mdb_path = folder / self.OCD_FILE
        if not mdb_path.is_file():
            raise ValueError(
                f"Repository does not contain {self.OCD_FILE}."
            )
        return {
            "path": str(folder.resolve()),
            "name": folder.name,
            "ocd_path": str(mdb_path),
        }

    @staticmethod
    def describe_repository(location: dict[str, Any], package_row: dict[str, Any] | None) -> dict[str, Any]:
        """Combine :meth:`locate_repository` output with the first ``tCOMd_Package`` row."""
        row = package_row or {}
        version_parts = [
            row.get("reg_VersionMajor"),
            row.get("reg_VersionMinor"),
            row.get("reg_VersionBuild"),
        ]
        version = ".".join(str(value) for value in version_parts) if all(
            value is not None for value in version_parts
        ) else ""
        return {
            "path": location["path"],
            "name": location["name"],
            "code": str(row.get("reg_ProgramCode") or location["name"]),
            "version": version,
            "ocd_path": location["ocd_path"],
        }

    def inspect_repository_cached(self, repository_path: str | Path) -> dict[str, Any] | None:
        """:meth:`inspect_repository` from the read cache only; ``None`` when cold (no MDB opened)."""
        hit = mdb_read_cache.get(self.locate_repository(repository_path)["ocd_path"],
                                 self._INSPECT_CACHE_KEY)
        return None if hit is mdb_read_cache.MISS else dict(hit)

    def inspect_repository(self, repository_path: str | Path, *, refresh: bool = False,
                           package_row: dict[str, Any] | None = None,
                           signature: tuple[int, int] | None = None) -> dict[str, Any]:
        """Read only package identity needed to establish a link.

        The result is cached by MDB path and file identity (``refresh=True`` bypasses it), so repeated
        inspection of an unchanged repository does not spawn the MDB bridge again. A caller that has
        already read the first ``tCOMd_Package`` row passes it as ``package_row`` (with the file
        ``signature`` taken before that read) and no MDB is opened at all.
        """
        location = self.locate_repository(repository_path)
        mdb_path = location["ocd_path"]
        if package_row:
            info = self.describe_repository(location, package_row)
            mdb_read_cache.put(mdb_path, self._INSPECT_CACHE_KEY, dict(info), signature)
            return info
        if refresh:
            mdb_read_cache.invalidate(mdb_path)
        hit = mdb_read_cache.get(mdb_path, self._INSPECT_CACHE_KEY)
        if hit is not mdb_read_cache.MISS:
            return dict(hit)

        signature = mdb_read_cache.file_signature(mdb_path)
        # Overlapping requests for the same unchanged file share one MDB read.
        rows = mdb_read_cache.single_flight(
            mdb_path, "repository_inspection_rows", signature,
            lambda: self.context.mdb_service.read_table(
                mdb_path,
                "SELECT reg_ProgramCode, reg_VersionMajor, reg_VersionMinor, "
                "reg_VersionBuild FROM tCOMd_Package",
            ),
        )
        info = self.describe_repository(location, rows[0] if rows else None)
        if rows:  # an empty/failed read is not cached
            mdb_read_cache.put(mdb_path, self._INSPECT_CACHE_KEY, dict(info), signature)
        return info

    def establish(
        self,
        *,
        repository: dict[str, Any],
        pdm_candidate: Any,
    ) -> dict[str, Any]:
        """Persist a confirmed repository/product relationship."""
        document = self._read()
        connections = document["connections"]
        key = self._key(repository["path"])
        now = datetime.now(timezone.utc).isoformat()
        existing = connections.get(key, {})

        connection = {
            "repository": {
                "path": repository["path"],
                "name": repository["name"],
                "code": repository["code"],
                "category": str(getattr(pdm_candidate, "category", "") or ""),
                "version": repository.get("version", ""),
            },
            "pdm": {
                "product_id": str(getattr(pdm_candidate, "id", "") or ""),
                "product_name": str(getattr(pdm_candidate, "name", "") or ""),
                "product_code": str(getattr(pdm_candidate, "code", "") or ""),
                "category": str(getattr(pdm_candidate, "category", "") or ""),
                "range": str(getattr(pdm_candidate, "range_name", "") or ""),
                "catalogue": str(getattr(pdm_candidate, "description", "") or ""),
            },
            "connection": {
                "status": "established",
                "established_at": existing.get("connection", {}).get(
                    "established_at", now
                ),
                "last_used_at": now,
            },
        }
        connections[key] = connection
        self._write(document)
        return connection

    def touch(self, repository_path: str | Path) -> dict[str, Any] | None:
        """Mark an existing link as used."""
        document = self._read()
        connection = document["connections"].get(self._key(repository_path))
        if connection is None:
            return None
        connection.setdefault("connection", {})["last_used_at"] = (
            datetime.now(timezone.utc).isoformat()
        )
        self._write(document)
        return connection
