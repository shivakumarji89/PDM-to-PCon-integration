"""Three-worker Basket processing: master register, batches, recovery worker, checkpoints, final validation.

Worker 1 and Worker 2 process normal batches, Worker 3 is reserved for recovery (failed / rejected / unresolved articles) and
is idle while the recovery queue is empty. How many sessions may run at the same time is decided by
:func:`resolve_sessions`: it is **1** unless the executor declares browser-session isolation *and* the user has set
``session_isolation_verified``. With the existing ``step18_batch_obx.py`` automation isolation is not available (see
``executors.AutomationExecutor.ISOLATION_REQUIREMENT``), so the Workbench runs one session at a time and says why.

Success is never assumed: an article is verified only when it is matched unambiguously in a returned OBX whose
``updateState`` is ``UpToDate``. The job is COMPLETED only when final validation confirms that for every expected article.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from services.basket_validation import runner
from services.basket_validation.executors import BatchExecutor, BatchOutcome, BatchRequest, copy_atomic
from services.basket_validation.obx_records import ObxRecord, ObxRecordError, UP_TO_DATE, field_key, read_records, write_batch_obx
from services.basket_validation.register import (
    B_DONE, B_PENDING, B_RUNNING, FAILED, IN_BATCH, J_BLOCKED, J_CANCELLED, J_COMPLETED, J_CREATED, J_FAILED, J_INCOMPLETE,
    J_RUNNING, PENDING, PERMANENT, RECOVERY, SKIPPED, SUCCEEDED, TRANSIENT, UNFINISHED, VERIFIED, ArticleRecord, BatchRecord,
    JobLock, JobState, JobStore, RegisterError, build_register, now)

WORKERS = ("worker1", "worker2", "worker3")
NORMAL_WORKERS, RECOVERY_WORKER = ("worker1", "worker2"), "worker3"
MIN_BATCH, MAX_BATCH, DEFAULT_BATCH = 1, 5000, 5000
UI_MIN_BATCH = 10                                       # range offered in the UI; recovery goes down to 1
MAX_SESSIONS = len(WORKERS)
RECOVERED_OUTPUT = "RECOVERED_OUTPUT"

ENV_BATCH, ENV_ATTEMPTS, ENV_SESSIONS, ENV_ISOLATION = (
    "MK_BASKET_BATCH_SIZE", "MK_BASKET_MAX_ATTEMPTS", "MK_BASKET_PARALLEL_SESSIONS", "MK_BASKET_SESSION_ISOLATION_VERIFIED")

# Basket statuses seen in real pCon exports of Workbench-generated articles: Migratable (as generated), Unknown, Updatable
# (left behind by a partial update) and UpToDate. All but UpToDate are "not updated yet" and are retried.
#
# The only failure with documented evidence of being non-retryable: step18 cannot answer pCon's "Article migration required"
# popup (see C:\pcon_automation\step18_batch_report.json, Konzert_Storage_Overhead_No_UpDown_Lighting_Euro: "final dialog is
# not an 'Update status' popup: 'Article migration required ...'"). A batch shows it when *any* article needs migration, so the
# batch is split to isolate the article; a single-article batch that still shows it is permanent for this automation.
MIGRATION_POPUP = "article migration required"


@dataclass(frozen=True)
class ProcessingConfig:
    batch_size: int = DEFAULT_BATCH
    max_attempts: int = 3                       # total attempts per article, the first normal attempt included
    max_parallel_sessions: int = 1              # requested; the effective value comes from resolve_sessions()
    session_isolation_verified: bool = False    # set only after isolation of automation sessions was verified
    systematic_failure_batches: int = 3         # stop after this many consecutive batches fail identically with 0 verified (0 = never)

    def __post_init__(self) -> None:
        if not MIN_BATCH <= self.batch_size <= MAX_BATCH:
            raise ValueError(f"Batch size must be between {MIN_BATCH} and {MAX_BATCH} (UI range {UI_MIN_BATCH}-{MAX_BATCH}).")
        if self.max_attempts < 1:
            raise ValueError("Maximum attempts must be at least 1.")
        if not 1 <= self.max_parallel_sessions <= MAX_SESSIONS:
            raise ValueError(f"Parallel sessions must be between 1 and {MAX_SESSIONS}.")

    @classmethod
    def from_environment(cls) -> "ProcessingConfig":
        env = os.environ
        return cls(batch_size=int(env.get(ENV_BATCH) or DEFAULT_BATCH), max_attempts=int(env.get(ENV_ATTEMPTS) or 3),
                   max_parallel_sessions=int(env.get(ENV_SESSIONS) or 1),
                   session_isolation_verified=(env.get(ENV_ISOLATION) or "").strip().lower() in ("1", "true", "yes"))


def resolve_sessions(config: ProcessingConfig, executor: BatchExecutor) -> tuple[int, str]:
    """Effective number of simultaneous automation sessions and, when it is below the request, the reason."""
    if config.max_parallel_sessions <= 1:
        return 1, ""
    if not getattr(executor, "supports_session_isolation", False):
        return 1, ("Running one session at a time: parallel sessions were requested but this automation cannot isolate "
                   "browser sessions. " + getattr(executor, "isolation_note", ""))
    if not config.session_isolation_verified:
        return 1, (f"Running one session at a time: set {ENV_ISOLATION}=1 (session_isolation_verified) only after the "
                   "isolation of independent automation sessions has been verified.")
    return config.max_parallel_sessions, ""


def jobs_dir(automation: runner.AutomationConfig) -> Path:
    return automation.runs_base / "jobs"


def find_unfinished_jobs(base: Path) -> list[Path]:
    """Job folders that were started but not finished, newest first."""
    found = []
    for state_file in Path(base).glob("*/job.json"):
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("status") in UNFINISHED:
            found.append((data.get("updated") or data.get("created") or "", state_file.parent))
    return [p for _, p in sorted(found, reverse=True)]


# ------------------------------------------------------------------------------------------------ matching
@dataclass
class MatchResult:
    matched: dict[str, ObxRecord]
    duplicates: dict[str, list[ObxRecord]]
    ambiguous: dict[str, str]                    # identity -> reason
    unexpected: list[ObxRecord]
    drift: list[str]                             # informational: a record matched on one identity field while another changed


def match_records(expected: list[ArticleRecord], returned: list[ObxRecord], fields: list[str] | None = None) -> MatchResult:
    """Match returned records to the expected articles using the job's identity fields (never the rewritten final number).

    A record is assigned only when every identity field it carries that matches anything points at the same single article.
    Records pointing at several articles, or at different articles through different fields, make *all* of those articles
    ambiguous; records matching nothing are unexpected. Nothing is guessed.
    """
    fields = fields or (list(expected[0].keys) if expected else [])
    tables: dict[str, dict[str, list[str]]] = {f: defaultdict(list) for f in fields}
    for art in expected:
        for f in fields:
            tables[f][art.keys[f]].append(art.identity)
    assigned: dict[str, list[ObxRecord]] = defaultdict(list)
    ambiguous: dict[str, str] = {}
    unexpected: list[ObxRecord] = []
    drift: list[str] = []
    for rec in returned:
        hits = {f: set(tables[f][k]) for f in fields if (k := field_key(rec, f)) and k in tables[f]}
        candidates = set().union(*hits.values()) if hits else set()
        if not candidates:
            unexpected.append(rec)
        elif len(candidates) > 1:
            why = "; ".join(f"{f} -> {len(v)} article(s)" for f, v in hits.items())
            for identity in candidates:
                ambiguous[identity] = f"returned record #{rec.index + 1} matches {len(candidates)} expected articles ({why})"
        else:
            assigned[next(iter(candidates))].append(rec)
            missed = [f for f in fields if field_key(rec, f) and f not in hits]
            if missed:
                drift.append(f"record #{rec.index + 1}: matched via {', '.join(hits)}, but {', '.join(missed)} differs from the source")
    duplicates = {i: recs for i, recs in assigned.items() if len(recs) > 1}
    matched = {i: r[0] for i, r in assigned.items() if len(r) == 1 and i not in ambiguous}
    return MatchResult(matched, duplicates, ambiguous, unexpected, drift)


def classify_failure(reason: str, basket_state: str = "", batch_size: int = 0) -> str:
    """PERMANENT only on documented evidence (see MIGRATION_POPUP); everything else is retried up to the retry limit."""
    if batch_size == 1 and MIGRATION_POPUP in (reason or "").lower():
        return PERMANENT
    return TRANSIENT


# -------------------------------------------------------------------------------------------------- the job
Event = Callable[[dict], None]


class ProcessingJob:
    def __init__(self, store: JobStore, state: JobState, executor: BatchExecutor, config: ProcessingConfig,
                 on_event: Event | None = None) -> None:
        self.store, self.state, self.executor, self.config = store, state, executor, config
        self.on_event = on_event
        self._lock = threading.RLock()
        self._worker_state: dict[str, dict] = {w: {"state": "Idle", "batch": "", "articles": 0} for w in WORKERS}
        self._worker_totals = {w: Counter() for w in WORKERS}
        self._blocked = ""
        self._streak: tuple[str, int] = ("", 0)
        sessions, note = resolve_sessions(config, executor)
        state.effective_sessions, state.capability_note = sessions, note

    # ---------------------------------------------------------------- create / resume
    @classmethod
    def create(cls, source_obx: Path, base_dir: Path, executor: BatchExecutor, config: ProcessingConfig | None = None,
               on_event: Event | None = None) -> "ProcessingJob":
        config = config or ProcessingConfig()
        source = Path(source_obx)
        if source.suffix.lower() != ".obx" or not source.is_file():
            raise RegisterError(f"OBX file not found: {source}")
        job_id = f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
        store = JobStore(Path(base_dir) / job_id)
        digest = runner.sha256_of(source)
        copy = store.dir / "source" / "source.obx"
        copy_atomic(source, copy)
        if runner.sha256_of(copy) != digest:
            raise RegisterError("The source OBX changed while it was being copied; try again.")
        articles, identity_fields, notes = build_register(copy)
        state = JobState(job_id, now(), J_CREATED, str(source), digest, str(copy), asdict(config), articles,
                         identity_fields=identity_fields, notes=notes)
        job = cls(store, state, executor, config, on_event)
        pending = [a for a in articles.values() if a.status == PENDING]
        # Use the minimum number of batches within the configured ceiling, then balance their sizes.
        # Example: 10,000 articles -> 3,334 / 3,333 / 3,333.
        batch_count = (len(pending) + config.batch_size - 1) // config.batch_size
        base_size, remainder = divmod(len(pending), batch_count) if batch_count else (0, 0)
        start = 0
        for n in range(batch_count):
            size = base_size + (1 if n < remainder else 0)
            chunk = pending[start:start + size]
            state.batches.append(BatchRecord(f"N{n + 1:04d}", "normal", [a.identity for a in chunk]))
            start += size
        job._stage_all_normal()
        store.save(state)
        store.log("events", f"job {job_id} created: {len(articles)} articles, {len(state.batches)} normal batches, "
                            f"{sum(1 for a in articles.values() if a.status == SKIPPED)} already UpToDate")
        return job

    @classmethod
    def resume(cls, job_dir: Path, executor: BatchExecutor, config: ProcessingConfig | None = None,
               on_event: Event | None = None) -> "ProcessingJob":
        store = JobStore(job_dir)
        state = store.load()
        if state.status not in UNFINISHED:
            raise RegisterError(f"Job {state.job_id} is {state.status}; only unfinished jobs can be resumed.")
        saved = ProcessingConfig(**state.config)
        return cls(store, state, executor, config or saved, on_event)

    def _stage_all_normal(self) -> None:
        for batch in self.state.batches:
            if batch.kind == "normal" and not batch.input_ref:
                self._stage(batch)

    def _stage(self, batch: BatchRecord) -> None:
        target = self.store.batch_dir(batch.batch_id) / "input.obx"
        idx = [self.state.articles[i].source_index for i in batch.identities]
        write_batch_obx(self.state.source_copy, idx, target)
        batch.input_ref = str(target)

    # ------------------------------------------------------------------------------- run
    def run(self, cancel: threading.Event | None = None) -> JobState:
        cancel = cancel or threading.Event()
        with JobLock(self.store.dir):
            with self._lock:
                self._verify_source()
                self._reconcile_interrupted()
                self.state.status, self.state.message = J_RUNNING, ""
                self._checkpoint()
            self._loop(cancel)
            with self._lock:
                self._finish(cancel)
        return self.state

    def _verify_source(self) -> None:
        copy = Path(self.state.source_copy)
        if not copy.is_file() or runner.sha256_of(copy) != self.state.source_sha256:
            self.state.status = J_FAILED
            self.state.message = f"Source OBX copy {copy} is missing or changed (SHA-256 mismatch); the job cannot continue."
            self._checkpoint()
            raise RegisterError(self.state.message)

    def _reconcile_interrupted(self) -> None:
        """Batches left RUNNING by a crash/cancel: take a finished output over, otherwise run them again."""
        for batch in self.state.batches:
            if batch.state != B_RUNNING:
                continue
            out = self.store.batch_dir(batch.batch_id) / "output.obx"
            if out.is_file():
                batch.output_ref, batch.output_sha256 = str(out), runner.sha256_of(out)
                self._apply(batch.worker_id or RECOVERY_WORKER, batch,
                            BatchOutcome(RECOVERED_OUTPUT, "Output found after an interrupted run; no automation report.", out))
                self.store.log("events", f"{batch.batch_id}: reconciled existing output after restart")
            else:
                batch.state, batch.worker_id = B_PENDING, ""
                self.store.log("events", f"{batch.batch_id}: interrupted, will run again")

    def _loop(self, cancel: threading.Event) -> None:
        running: dict = {}
        slots = {w: None for w in WORKERS}
        with ThreadPoolExecutor(max_workers=len(WORKERS), thread_name_prefix="basket-worker") as pool:
            while True:
                if not cancel.is_set() and not self._blocked:
                    for worker in WORKERS:
                        if slots[worker] is None and len(running) < self.state.effective_sessions:
                            with self._lock:
                                batch = self._take(worker)
                            if batch is not None:
                                slots[worker] = batch
                                running[pool.submit(self._execute, worker, batch, cancel)] = (worker, batch)
                if not running:
                    break
                done, _ = wait(running, timeout=0.25, return_when=FIRST_COMPLETED)
                for future in done:
                    worker, batch = running.pop(future)
                    slots[worker] = None
                    outcome = future.result()
                    with self._lock:
                        self._worker_state[worker] = {"state": "Idle", "batch": "", "articles": 0}
                        self._apply(worker, batch, outcome)
                        self._checkpoint()

    # ------------------------------------------------------------------ scheduling
    def _take(self, worker: str) -> BatchRecord | None:
        if worker in NORMAL_WORKERS:
            batch = next((b for b in self.state.batches if b.kind == "normal" and b.state == B_PENDING), None)
        else:
            batch = next((b for b in self.state.batches if b.kind == "recovery" and b.state == B_PENDING), None) \
                or self._new_recovery_batch()
        if batch is None:
            return None
        batch.state, batch.worker_id, batch.started = B_RUNNING, worker, now()
        for identity in batch.identities:
            self.state.articles[identity].status = IN_BATCH
            self.state.articles[identity].batch_id, self.state.articles[identity].worker_id = batch.batch_id, worker
        self._worker_state[worker] = {"state": "Running", "batch": batch.batch_id, "articles": len(batch.identities)}
        self._checkpoint()
        return batch

    def _new_recovery_batch(self) -> BatchRecord | None:
        queue = [a for a in self.state.articles.values() if a.status == RECOVERY]
        if not queue:
            return None
        queue.sort(key=lambda a: (a.next_size or 1, a.source_index))
        size = max(1, min(queue[0].next_size or 1, self.config.batch_size))
        chosen = queue[:size]
        number = sum(1 for b in self.state.batches if b.kind == "recovery") + 1
        batch = BatchRecord(f"R{number:04d}", "recovery", [a.identity for a in chosen])
        self._stage(batch)
        self.state.batches.append(batch)
        return batch

    def _execute(self, worker: str, batch: BatchRecord, cancel: threading.Event) -> BatchOutcome:
        """Runs in a pool thread; touches only this worker's folders and the batch's own files."""
        run_id = f"{batch.batch_id}-{uuid.uuid4().hex[:6]}"
        request = BatchRequest(self.state.job_id, batch.batch_id, worker, run_id, Path(batch.input_ref),
                               self.store.worker_dir(worker))
        request.work_dir.mkdir(parents=True, exist_ok=True)
        self._emit()
        self.store.log(worker, f"{run_id}: start {len(batch.identities)} article(s)")
        try:
            outcome = self.executor.run_batch(request, lambda m, p=None: self.store.log(worker, f"{run_id}: {m}"), cancel)
        except Exception as exc:  # noqa: BLE001 - recorded as a transient failure of this batch
            outcome = BatchOutcome(runner.ERROR, f"Executor raised {exc!r}")
        if outcome.output_obx is not None and Path(outcome.output_obx).is_file():
            target = self.store.batch_dir(batch.batch_id) / "output.obx"
            copy_atomic(Path(outcome.output_obx), target)
            outcome.output_obx = target
        self.store.log(worker, f"{run_id}: {outcome.status} {outcome.message}")
        with self._lock:
            batch.attempt_ids.append(run_id)
        return outcome

    # --------------------------------------------------------------- reconciliation
    def _apply(self, worker: str, batch: BatchRecord, outcome: BatchOutcome) -> None:
        st = self.state
        articles = [st.articles[i] for i in batch.identities]
        if outcome.cancelled or outcome.blocking:
            batch.state, batch.worker_id = B_PENDING, ""
            for art in articles:
                art.status = RECOVERY if batch.kind == "recovery" else PENDING
            if outcome.blocking:
                self._blocked = outcome.message or "The automation cannot run."
                self.store.log("events", f"{batch.batch_id}: BLOCKED - {self._blocked}")
            return
        ts = now()
        batch.state, batch.finished, batch.result_status, batch.message = B_DONE, ts, outcome.status, outcome.message
        returned: list[ObxRecord] | None = None
        read_error = ""
        out = Path(outcome.output_obx) if outcome.output_obx else None
        if out is not None and out.is_file():
            batch.output_ref, batch.output_sha256 = str(out), runner.sha256_of(out)
            try:
                returned = read_records(out)
            except ObxRecordError as exc:
                read_error = str(exc)
        trusted = outcome.status in (runner.PASS, RECOVERED_OUTPUT) or outcome.export_valid
        detail = outcome.message or "; ".join(outcome.errors) or outcome.status
        batch_reason = ""
        if returned is None:
            batch_reason = read_error or f"The automation returned no OBX export ({detail})."
        elif not trusted:
            batch_reason = f"The automation did not validate its export ({outcome.status}: {detail})."
        match = match_records(articles, returned, st.identity_fields) if returned is not None and not batch_reason else None
        if match is not None:
            self._record_anomalies(batch, match, ts)
            st.notes.extend(f"{batch.batch_id}: identity drift - {d}" for d in match.drift[:5])
        st.attempts_log.append({"batch": batch.batch_id, "kind": batch.kind, "worker": worker, "at": ts, "articles": len(articles),
                                "status": outcome.status, "message": outcome.message, "checks": outcome.checks})
        self._worker_totals[worker]["batches"] += 1

        unresolved: list[tuple[ArticleRecord, str, str]] = []
        for art in articles:
            art.attempts += 1
            art.last_processed, art.output_ref = ts, batch.output_ref
            reason, basket_state = batch_reason, ""
            if match is not None:
                reason, basket_state = self._article_verdict(art, match)
            entry = {"attempt": art.attempts, "batch": batch.batch_id, "worker": worker, "at": ts,
                     "basket_status": art.last_status, "result": "ok" if not reason else "unresolved", "reason": reason}
            art.history.append(entry)
            if not reason:
                art.status, art.last_error, art.error_kind = SUCCEEDED, "", ""
                art.recovered_by_worker3 = art.recovered_by_worker3 or batch.kind == "recovery"
                self._worker_totals[worker]["verified"] += 1
                for anomaly in st.anomalies:
                    if anomaly.get("identity") == art.identity:
                        anomaly["resolved"] = True
            else:
                art.first_error = art.first_error or reason
                art.last_error = reason
                art.error_kind = classify_failure(reason, basket_state, len(articles))
                unresolved.append((art, reason, art.error_kind))
                self._worker_totals[worker]["unresolved"] += 1
        self._track_systematic_failure(batch, unresolved, len(articles))
        # whole batch unresolved -> halve; part unresolved -> retry just those together (always smaller)
        n, u = len(articles), len(unresolved)
        next_size = max(1, n // 2) if u == n else max(1, u)
        for art, reason, kind in unresolved:
            art.next_size = next_size
            if kind == PERMANENT:
                art.status = FAILED
                art.history[-1]["result"] = "failed"
                art.history[-1]["note"] = ("permanent: a single-article batch still needs pCon's article migration, which the "
                                           "step18 automation cannot confirm - not retried")
            elif art.attempts >= self.config.max_attempts:
                art.status = FAILED
                art.history[-1]["result"] = "failed"
                art.history[-1]["note"] = f"retry limit ({self.config.max_attempts}) reached"
            else:
                art.status = RECOVERY
        self.store.log("events", f"{batch.batch_id} ({worker}): {n - u}/{n} verified UpToDate, {u} unresolved")

    def _track_systematic_failure(self, batch: BatchRecord, unresolved: list, n: int) -> None:
        """Identical failures of consecutive batches with nothing verified point at the automation/input, not at articles:
        stop (resumable) instead of spending a real pCon session on every retry."""
        limit = self.config.systematic_failure_batches
        if len(unresolved) < n or not unresolved:
            self._streak = ("", 0)
            return
        signature = re.sub(r"[\d.]+s?\b", "#", unresolved[0][1])[:160]
        count = self._streak[1] + 1 if signature == self._streak[0] else 1
        self._streak = (signature, count)
        if limit and count >= limit and not self._blocked:
            self._blocked = (f"Stopped after {count} consecutive batches failed with the same error and no article verified "
                             f"(last: {batch.batch_id}). This points at the automation or the input, not at single articles: "
                             f"{unresolved[0][1]}")
            self.store.log("events", f"SYSTEMATIC FAILURE - {self._blocked}")

    @staticmethod
    def _article_verdict(art: ArticleRecord, match: MatchResult) -> tuple[str, str]:
        """(failure reason or "", basket state). Updates the article's last known Basket status."""
        if art.identity in match.ambiguous:
            return f"Ambiguous identity: {match.ambiguous[art.identity]}", ""
        if art.identity in match.duplicates:
            states = sorted({r.update_state or "empty" for r in match.duplicates[art.identity]})
            return f"{len(match.duplicates[art.identity])} returned records for one article (statuses: {', '.join(states)})", ""
        rec = match.matched.get(art.identity)
        if rec is None:
            return "Article missing from the returned OBX.", ""
        art.last_status, art.returned_item_type = rec.update_state, rec.item_type
        if rec.update_state == UP_TO_DATE:
            return "", rec.update_state
        return f"Basket status is {rec.update_state or 'empty'!r}, expected 'UpToDate'.", rec.update_state

    def _record_anomalies(self, batch: BatchRecord, match: MatchResult, ts: str) -> None:
        for identity, records in match.duplicates.items():
            self.state.anomalies.append({"batch": batch.batch_id, "kind": "duplicate", "identity": identity, "at": ts, "resolved": False,
                                         "detail": f"{len(records)} returned records"})
        for identity, reason in match.ambiguous.items():
            self.state.anomalies.append({"batch": batch.batch_id, "kind": "ambiguous", "identity": identity, "at": ts, "resolved": False,
                                         "detail": reason})
        for rec in match.unexpected:
            self.state.anomalies.append({"batch": batch.batch_id, "kind": "unexpected", "identity": "", "at": ts, "resolved": False,
                                         "detail": f"returned record #{rec.index + 1} base={rec.base!r} varcode={rec.ofml_varcode or rec.varcode!r} "
                                                   f"matches no expected article of this batch"})

    # -------------------------------------------------------------------- finishing
    def _finish(self, cancel: threading.Event) -> None:
        st = self.state
        unfinished = any(a.status in (PENDING, IN_BATCH, RECOVERY) for a in st.articles.values())
        if self._blocked and unfinished:
            st.status, st.message = J_BLOCKED, self._blocked
        elif cancel.is_set() and unfinished:
            st.status, st.message = J_CANCELLED, "Cancelled; checkpoint saved. Resume to continue with the unfinished work."
        else:
            st.final_validation = self.final_validation()
            if st.final_validation["passed"]:
                st.status, st.message = J_COMPLETED, "Every expected article is verified UpToDate."
            else:
                failed = any(a.status == FAILED for a in st.articles.values())
                st.status = J_FAILED if failed else J_INCOMPLETE
                st.message = "Not complete: " + "; ".join(st.final_validation["problems"][:3])
        self._checkpoint()
        self.write_report()

    def final_validation(self) -> dict:
        st = self.state
        problems: list[str] = []
        by_status = Counter(a.status for a in st.articles.values())
        not_ok = [a for a in st.articles.values() if a.status not in VERIFIED or a.last_status != UP_TO_DATE]
        if not_ok:
            problems.append(f"{len(not_ok)} of {len(st.articles)} expected article(s) are not verified UpToDate "
                            f"({', '.join(f'{k}={v}' for k, v in sorted(by_status.items()) if k not in VERIFIED)})")
        missing = [a for a in st.articles.values() if a.status in (PENDING, IN_BATCH, RECOVERY)]
        if missing:
            problems.append(f"{len(missing)} expected article(s) have no result yet")
        open_anomalies = [a for a in st.anomalies if not a.get("resolved")]
        if open_anomalies:
            kinds = Counter(a["kind"] for a in open_anomalies)
            problems.append("unexplained returned-record anomalies: " + ", ".join(f"{k}={v}" for k, v in sorted(kinds.items())))
        copy = Path(st.source_copy)
        if not copy.is_file() or runner.sha256_of(copy) != st.source_sha256:
            problems.append("source OBX copy is missing or changed (SHA-256 mismatch)")
        for batch in st.batches:
            if batch.output_ref and (not Path(batch.output_ref).is_file() or runner.sha256_of(Path(batch.output_ref)) != batch.output_sha256):
                problems.append(f"output of batch {batch.batch_id} is missing or changed (SHA-256 mismatch)")
        return {"passed": not problems, "problems": problems, "checked": now(), "expected": len(st.articles),
                "verified": sum(1 for a in st.articles.values() if a.status in VERIFIED and a.last_status == UP_TO_DATE)}

    # ----------------------------------------------------------------- reporting
    def counts(self) -> dict:
        arts = list(self.state.articles.values())
        c = Counter(a.status for a in arts)
        normal = [b for b in self.state.batches if b.kind == "normal"]
        recovery = [b for b in self.state.batches if b.kind == "recovery"]
        return {"total": len(arts), "succeeded": c[SUCCEEDED], "skipped": c[SKIPPED], "failed": c[FAILED], "recovery_queue": c[RECOVERY],
                "pending": c[PENDING] + c[IN_BATCH], "recovered_by_worker3": sum(1 for a in arts if a.recovered_by_worker3),
                "verified": c[SUCCEEDED] + c[SKIPPED], "normal_batches": len(normal),
                "normal_batches_done": sum(1 for b in normal if b.state == B_DONE), "recovery_batches": len(recovery),
                "attempts": len(self.state.attempts_log)}

    def snapshot(self) -> dict:
        with self._lock:
            c = self.counts()
            workers = {}
            for w in WORKERS:
                info = dict(self._worker_state[w])
                if info["state"] == "Idle" and w == RECOVERY_WORKER and c["recovery_queue"]:
                    info["state"] = "Waiting for a free session"
                workers[w] = {**info, "batches_done": self._worker_totals[w]["batches"], "verified": self._worker_totals[w]["verified"]}
            return {"job_id": self.state.job_id, "status": self.state.status, "message": self.state.message, "batch_size": self.config.batch_size,
                    "sessions": self.state.effective_sessions, "capability_note": self.state.capability_note, "workers": workers,
                    "counts": c, "progress": (c["verified"] + c["failed"]) / c["total"] if c["total"] else 0.0,
                    "final_validation": dict(self.state.final_validation), "job_dir": str(self.store.dir)}

    def report(self) -> dict:
        st, c = self.state, self.counts()
        return {
            "job_id": st.job_id, "status": st.status, "message": st.message, "generated": now(),
            "totals": {"expected": c["total"], "successfully_updated": c["succeeded"] - c["recovered_by_worker3"],
                       "already_uptodate_before_processing": c["skipped"], "recovered_by_worker3": c["recovered_by_worker3"],
                       "failed": c["failed"], "pending": c["pending"] + c["recovery_queue"], "skipped": c["skipped"]},
            "skipped_reasons": dict(Counter(a.skip_reason for a in st.articles.values() if a.status == SKIPPED)),
            "batches": {"normal": c["normal_batches"], "recovery": c["recovery_batches"], "attempts": c["attempts"]},
            "workers": {w: dict(self._worker_totals[w]) for w in WORKERS},
            "sessions": {"effective": st.effective_sessions, "note": st.capability_note},
            "files": {"source_original": st.source_path, "source_sha256": st.source_sha256, "source_copy": st.source_copy,
                      "outputs": {b.batch_id: {"file": b.output_ref, "sha256": b.output_sha256} for b in st.batches if b.output_ref}},
            "final_validation": st.final_validation or {"passed": None, "problems": ["not run (job unfinished)"]},
            "identity": {"fields": st.identity_fields, "notes": st.notes},
            "returned_status_counts": dict(Counter(a.last_status or "(none)" for a in st.articles.values())),
            "item_type_changed_by_pcon": sum(1 for a in st.articles.values() if a.returned_item_type and a.returned_item_type != a.item_type),
            "anomalies": st.anomalies,
            "unverified_articles": [{"identity": a.identity, "base": a.base_artnr, "status": a.status, "attempts": a.attempts,
                                     "kind": a.error_kind, "first_error": a.first_error, "last_error": a.last_error,
                                     "history": a.history}
                                    for a in st.articles.values() if a.status not in VERIFIED],
            "attempt_log": st.attempts_log,
        }

    def write_report(self) -> Path:
        data = self.report()
        path = self.store.dir / "report.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
        tmp.replace(path)
        t, v = data["totals"], data["final_validation"]
        lines = [f"# Basket processing report - {self.state.job_id}", f"Status: **{data['status']}** - {data['message']}", "",
                 f"- Expected articles: {t['expected']}", f"- Successfully updated (normal workers): {t['successfully_updated']}",
                 f"- Already UpToDate before processing (skipped): {t['already_uptodate_before_processing']}",
                 f"- Recovered by Worker 3: {t['recovered_by_worker3']}", f"- Failed: {t['failed']}", f"- Pending: {t['pending']}",
                 f"- Normal batches: {data['batches']['normal']}, recovery batches: {data['batches']['recovery']}, "
                 f"attempts: {data['batches']['attempts']}", f"- Sessions at a time: {data['sessions']['effective']} {data['sessions']['note']}",
                 f"- Source: {data['files']['source_original']} (SHA-256 {data['files']['source_sha256']})",
                 f"- Identity fields: {', '.join(data['identity']['fields'])}",
                 f"- Item type changed by pCon (reported, never converted by the Workbench): {data['item_type_changed_by_pcon']}",
                 f"- Basket status of every article: {data['returned_status_counts']}",
                 f"- Final validation: {'PASS' if v.get('passed') else 'NOT PASSED'}"]
        lines += [f"  - note: {n}" for n in data["identity"]["notes"][:20]]
        lines += [f"  - {p}" for p in v.get("problems", [])]
        lines += ["", "## Worker summary"] + [f"- {w}: {dict(x)}" for w, x in data["workers"].items()]
        if data["unverified_articles"]:
            lines += ["", "## Articles not verified UpToDate"]
            lines += [f"- {a['identity']} [{a['status']}, {a['kind'] or 'n/a'}, {a['attempts']} attempt(s)]: {a['last_error']}"
                      for a in data["unverified_articles"]]
        (self.store.dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
        return path

    # ------------------------------------------------------------------- plumbing
    def _checkpoint(self) -> None:
        self.store.save(self.state)
        self._emit()

    def _emit(self) -> None:
        if self.on_event is not None:
            try:
                self.on_event(self.snapshot())
            except Exception:  # noqa: BLE001 - a UI callback must never break processing
                pass
