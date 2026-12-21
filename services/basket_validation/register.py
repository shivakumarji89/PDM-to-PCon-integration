"""Master article register, batch definitions and durable job state for Basket processing.

The register is built once from the source OBX and keeps the *expected* article population. It never stores article
payloads - each record points at its position (``source_index``) in the immutable ``source/source.obx`` copy of the job.
State is persisted as JSON with atomic replace; a per-job OS file lock stops two processes from driving one job.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from services.basket_validation.obx_records import LAST_RESORT_FIELDS, STABLE_FIELDS, ObxRecord, UP_TO_DATE, field_key, read_records

SCHEMA_VERSION = 1

# article status
PENDING, IN_BATCH, RECOVERY, SUCCEEDED, FAILED, SKIPPED = "pending", "in_batch", "recovery", "succeeded", "failed", "skipped"
VERIFIED = (SUCCEEDED, SKIPPED)
# batch state
B_PENDING, B_RUNNING, B_DONE = "pending", "running", "done"
# job status
J_CREATED, J_RUNNING, J_CANCELLED, J_BLOCKED, J_COMPLETED, J_FAILED, J_INCOMPLETE = (
    "created", "running", "cancelled", "blocked", "completed", "failed", "incomplete")
UNFINISHED = (J_CREATED, J_RUNNING, J_CANCELLED, J_BLOCKED)
TRANSIENT, PERMANENT = "transient", "permanent"


class RegisterError(ValueError):
    """The source population cannot be registered unambiguously."""


class JobLockedError(RuntimeError):
    """Another process is already driving this job."""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class ArticleRecord:
    identity: str
    identity_kind: str                 # ofmlvarcode / varcode / article / basket
    base_artnr: str
    varcode: str
    basket_id: str
    item_type: str
    source_index: int
    source_state: str
    status: str = PENDING
    batch_id: str = ""
    worker_id: str = ""
    last_status: str = ""              # last Basket updateState seen (source state until a result arrives)
    attempts: int = 0
    first_error: str = ""
    last_error: str = ""
    error_kind: str = ""
    last_processed: str = ""
    output_ref: str = ""
    next_size: int = 0                 # recovery batch size to use on the next attempt
    recovered_by_worker3: bool = False
    skip_reason: str = ""
    returned_item_type: str = ""
    keys: dict[str, str] = field(default_factory=dict)   # normalised values of the identity fields used for matching
    history: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class BatchRecord:
    batch_id: str
    kind: str                          # normal / recovery
    identities: list[str]
    state: str = B_PENDING
    worker_id: str = ""
    input_ref: str = ""
    output_ref: str = ""
    output_sha256: str = ""
    message: str = ""
    result_status: str = ""
    started: str = ""
    finished: str = ""
    attempt_ids: list[str] = field(default_factory=list)


def choose_identity_fields(records: list[ObxRecord]) -> tuple[list[str], list[str]]:
    """Identity fields (strongest first) that are present AND unique for every source article, plus notes for the report.

    A field that repeats or is missing in the source cannot identify an article and is never used. The final article
    number / base number are used only when no stable field qualifies, and that is noted as a weak identity.
    """
    notes: list[str] = []

    def usable(name: str) -> bool:
        values = [field_key(r, name) for r in records]
        if not all(values):
            if any(values):
                notes.append(f"{name} is missing for {values.count('')} source article(s): not used for identity")
            return False
        if len(set(values)) != len(values):
            notes.append(f"{name} is not unique in the source ({len(values) - len(set(values))} article(s) repeat a value): not used for identity")
            return False
        return True

    fields = [name for name, _ in STABLE_FIELDS if usable(name)]
    if not fields:
        fields = [name for name, _ in LAST_RESORT_FIELDS if usable(name)][:1]
        if fields:
            notes.append(f"WEAK IDENTITY: only {fields[0]} identifies the source articles; pCon may rewrite it, so results can be unmatched")
    if not fields:
        raise RegisterError("No identity field (ofmlvarcode, varcode, basketId, final or base article number) is present and unique "
                            "for every source article, so results could not be matched unambiguously. " + "; ".join(notes))
    return fields, notes


def build_register(source_obx: Path, existing_skip_uptodate: bool = True) -> tuple[dict[str, ArticleRecord], list[str], list[str]]:
    """(articles by identity, identity fields in use, notes)."""
    records = read_records(source_obx)
    if not records:
        raise RegisterError("The source OBX contains no <bskArticle>.")
    fields, notes = choose_identity_fields(records)
    out: dict[str, ArticleRecord] = {}
    for rec in records:
        keys = {name: field_key(rec, name) for name in fields}
        identity = f"{fields[0]}:{keys[fields[0]]}"
        art = ArticleRecord(identity, fields[0], rec.base, rec.ofml_varcode or rec.varcode, rec.basket_id, rec.item_type,
                            rec.index, rec.update_state, last_status=rec.update_state, keys=keys)
        if existing_skip_uptodate and rec.update_state == UP_TO_DATE:
            art.status, art.skip_reason = SKIPPED, "Already UpToDate before processing"
        out[identity] = art
    return out, fields, notes


@dataclass
class JobState:
    job_id: str
    created: str
    status: str
    source_path: str
    source_sha256: str
    source_copy: str
    config: dict[str, Any]
    articles: dict[str, ArticleRecord]
    batches: list[BatchRecord] = field(default_factory=list)
    anomalies: list[dict[str, Any]] = field(default_factory=list)
    attempts_log: list[dict[str, Any]] = field(default_factory=list)
    capability_note: str = ""
    identity_fields: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    message: str = ""
    effective_sessions: int = 1
    final_validation: dict[str, Any] = field(default_factory=dict)
    updated: str = ""
    schema: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["articles"] = [asdict(a) for a in self.articles.values()]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobState":
        if data.get("schema") != SCHEMA_VERSION:
            raise RegisterError(f"Unsupported job state version {data.get('schema')!r}.")
        data = dict(data)
        data["articles"] = {a["identity"]: ArticleRecord(**a) for a in data["articles"]}
        data["batches"] = [BatchRecord(**b) for b in data.get("batches", [])]
        return cls(**data)


class JobStore:
    """``<base>/<job_id>/job.json`` with atomic writes, plus the job's folder layout."""

    def __init__(self, job_dir: Path) -> None:
        self.dir = Path(job_dir)

    @property
    def state_file(self) -> Path:
        return self.dir / "job.json"

    def worker_dir(self, worker_id: str) -> Path:
        return self.dir / "workers" / worker_id

    def batch_dir(self, batch_id: str) -> Path:
        return self.dir / "batches" / batch_id

    @property
    def log_dir(self) -> Path:
        return self.dir / "logs"

    def save(self, state: JobState) -> None:
        state.updated = now()
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_name(f"job.json.{uuid.uuid4().hex[:6]}.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state.to_dict(), indent=1))
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(self.state_file)

    def load(self) -> JobState:
        try:
            return JobState.from_dict(json.loads(self.state_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RegisterError(f"Job state {self.state_file} is unreadable: {exc}") from exc

    def log(self, name: str, text: str) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / f"{name}.log", "a", encoding="utf-8") as handle:
            handle.write(f"{now()} {text}\n")


class JobLock:
    """Exclusive OS-level lock on ``job.lock``; released automatically if the process dies."""

    def __init__(self, job_dir: Path) -> None:
        self.path = Path(job_dir) / "job.lock"
        self._handle = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise JobLockedError(f"Job folder {self.path.parent} is in use by another process.") from exc
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._handle.close()
            self._handle = None

    def __enter__(self) -> "JobLock":
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()
