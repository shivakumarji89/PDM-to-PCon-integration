"""Three-worker Basket processing against FAKE executors / a fake step18 script.

These tests prove the Workbench-side orchestration (register, batches, recovery, checkpoints, reconciliation, validation).
They do NOT prove that real pCon.basket browser sessions can run in parallel - that needs the external automation (see
executors.AutomationExecutor.ISOLATION_REQUIREMENT).
"""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import shutil
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from services.basket_validation import processing, runner
from services.basket_validation.executors import AutomationExecutor, BatchOutcome
from services.basket_validation.obx_records import normalize_art_nr, read_records, write_batch_obx
from services.basket_validation.processing import ProcessingConfig, ProcessingJob, match_records, resolve_sessions
from services.basket_validation.register import (
    FAILED, JobLock, JobLockedError, JobStore, RECOVERY, RegisterError, SKIPPED, SUCCEEDED, build_register)

ALL_CHECKS = {k: True for k in runner.CHECK_LABELS}


def make_obx(path: Path, n: int, *, states: dict[int, str] | None = None, types: dict[int, str] | None = None) -> Path:
    root = ET.Element("cutBuffer")
    ET.SubElement(root, "state", {"sessionId": "s"})
    items = ET.SubElement(root, "items")
    changes = ET.Element("docCalculationChanges", {"ppName": "STDB2B_WBK"})
    for i in range(n):
        bid = f"00000000-0000-0000-0000-{i:012d}"
        a = ET.SubElement(items, "bskArticle", {"basketId": bid, "itemType": (types or {}).get(i, "BasketAggregate"),
                                                "updateState": (states or {}).get(i, "Migratable")})
        for kind, text in (("base", f"Base {i:03d}"), ("final", f"FIN{i:03d}"), ("ofmlvarcode", f"VC{i:03d}")):
            ET.SubElement(a, "artNr", {"type": kind}).text = text
        ET.SubElement(changes, "itemCalculationChanges", {"id": bid})
    root.append(changes)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


class FakeExecutor:
    """Programmable pCon stand-in. ``plan[varcode]`` is a list of behaviours consumed one per attempt (default: ok)."""

    def __init__(self, plan=None, isolation=False, delay=0.0, batch_status=runner.PASS):
        self.plan = {k: list(v) for k, v in (plan or {}).items()}
        self.supports_session_isolation, self.isolation_note = isolation, "fake"
        self.calls: list[tuple[str, str, list[str]]] = []
        self.inputs: list[Path] = []
        self.delay, self.batch_status = delay, batch_status
        self._lock, self.active, self.max_active = threading.Lock(), 0, 0
        self.fail_batches: list[BatchOutcome] = []        # outcomes to return (in order) instead of running

    def run_batch(self, request, on_progress, cancel):
        recs = read_records(request.input_obx)
        codes = [r.ofml_varcode for r in recs]
        with self._lock:
            self.calls.append((request.worker_id, request.batch_id, codes))
            self.inputs.append(request.input_obx)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            queued = self.fail_batches.pop(0) if self.fail_batches else None
        try:
            time.sleep(self.delay)
            if cancel is not None and cancel.is_set():
                return BatchOutcome("CANCELLED", "cancelled")
            if queued is not None:
                return queued
            root = ET.parse(request.input_obx).getroot()
            items = root.find("items")
            for art in list(items):
                code = next(n.text for n in art.findall("artNr") if n.get("type") == "ofmlvarcode")
                with self._lock:
                    steps = self.plan.get(code) or []
                    how = steps.pop(0) if steps else "ok"
                if how == "ok":
                    art.set("updateState", "UpToDate")
                elif how == "stay":
                    pass
                elif how == "invalid":
                    art.set("updateState", "Invalid")
                elif how == "drop":
                    items.remove(art)
                elif how == "dup":
                    art.set("updateState", "UpToDate")
                    items.append(__import__("copy").deepcopy(art))
                elif how == "renumber":                 # pCon normalises the article numbers; identity must still match
                    art.set("updateState", "UpToDate")
                    for n in art.findall("artNr"):
                        if n.get("type") in ("base", "final"):
                            n.text = n.text.lower() + " "
                elif how == "unexpected":
                    art.set("updateState", "UpToDate")
                    extra = __import__("copy").deepcopy(art)
                    for n in extra.findall("artNr"):
                        n.text = "STRANGER"
                    extra.set("basketId", "ffffffff-0000-0000-0000-000000000000")
                    items.append(extra)
            out = request.work_dir / f"{request.run_id}.obx"
            out.parent.mkdir(parents=True, exist_ok=True)
            ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
            checks = dict(ALL_CHECKS)
            return BatchOutcome(self.batch_status, "", out, checks=checks)
        finally:
            with self._lock:
                self.active -= 1


@pytest.fixture
def env(tmp_path):
    return tmp_path, tmp_path / "jobs"


def run_job(env, n=10, executor=None, config=None, states=None, types=None, cancel=None):
    tmp, base = env
    src = make_obx(tmp / "src.obx", n, states=states, types=types)
    executor = executor or FakeExecutor()
    job = ProcessingJob.create(src, base, executor, config or ProcessingConfig(batch_size=4), None)
    job.run(cancel)
    return job, executor, src


# ---------------------------------------------------------------- register / identity / batches
def test_master_register_keeps_expected_population_and_strongest_identity(env):
    tmp, _ = env
    src = make_obx(tmp / "s.obx", 5)
    reg, fields, notes = build_register(src)
    assert list(reg) == [f"ofmlvarcode:VC{i:03d}" for i in range(5)] and fields == ["ofmlvarcode", "basketId"] and notes == []
    first = reg["ofmlvarcode:VC000"]
    assert first.identity_kind == "ofmlvarcode" and first.base_artnr == "Base 000" and first.source_index == 0
    assert set(first.keys) == {"ofmlvarcode", "basketId"}
    assert not hasattr(first, "payload")                          # references the source, never copies article payloads


def _rewrite(path, fn):
    tree = ET.parse(path)
    for i, art in enumerate(tree.getroot().iter("bskArticle")):
        fn(i, art)
    tree.write(path)


def test_non_unique_varcode_is_not_an_identity_and_basketid_takes_over(env):
    # real data: fff.obx has 1272 distinct ofmlvarcodes for 1414 articles; basketId is the unique, pCon-stable key
    tmp, base = env
    src = make_obx(tmp / "s.obx", 6)
    _rewrite(src, lambda i, a: [setattr(n, "text", f"SHARED{i // 2}") for n in a.findall("artNr") if n.get("type") == "ofmlvarcode"])
    reg, fields, notes = build_register(src)
    assert fields == ["basketId"] and all(a.identity_kind == "basketId" for a in reg.values())
    assert any("ofmlvarcode is not unique" in n for n in notes)
    job = ProcessingJob.create(src, base, FakeExecutor(), ProcessingConfig(batch_size=3))
    job.run()
    assert job.state.status == "completed" and job.state.identity_fields == ["basketId"]
    assert "ofmlvarcode is not unique" in (job.store.dir / "report.md").read_text()


def test_final_number_rewritten_by_pcon_never_breaks_identity(env):
    # real data: pCon changed 'final' of 1060/1414 articles during update
    job, ex, _ = run_job(env, 4, FakeExecutor({"VC001": ["renumber"], "VC002": ["renumber"]}), ProcessingConfig(batch_size=4))
    assert job.state.status == "completed" and sum(a.attempts for a in job.state.articles.values()) == 4


def test_weak_identity_is_flagged_and_unidentifiable_sources_are_refused(env):
    tmp, _ = env
    src = make_obx(tmp / "weak.obx", 3)

    def strip(i, a):
        a.set("basketId", f"b{i}")
        for n in list(a.findall("artNr")):
            if n.get("type") == "ofmlvarcode":
                a.remove(n)
    _rewrite(src, strip)
    _rewrite(src, lambda i, a: a.attrib.pop("basketId"))
    _, fields, notes = build_register(src)
    assert fields == ["final"] and any("WEAK IDENTITY" in n for n in notes)
    _rewrite(src, lambda i, a: [setattr(n, "text", "SAME") for n in a.findall("artNr")])
    with pytest.raises(RegisterError, match="No identity field"):
        build_register(src)


def test_article_number_normalisation():
    assert normalize_art_nr(" fin 001 ") == "FIN001" == normalize_art_nr("FIN001")


def test_batches_are_created_staged_independently_and_map_back_to_identities(env):
    tmp, base = env
    src = make_obx(tmp / "src.obx", 10)
    before = runner.sha256_of(src)
    job = ProcessingJob.create(src, base, FakeExecutor(), ProcessingConfig(batch_size=4))
    batches = job.state.batches
    assert [len(b.identities) for b in batches] == [4, 4, 2] and len({b.batch_id for b in batches}) == 3
    seen = set()
    for b in batches:
        staged = read_records(b.input_ref)
        assert [r.ofml_varcode for r in staged] == [job.state.articles[i].varcode for i in b.identities]   # exactly its articles
        assert Path(b.input_ref).parent.name == b.batch_id and Path(b.input_ref) != src
        seen |= set(b.identities)
    assert seen == set(job.state.articles) and runner.sha256_of(src) == before
    assert job.state.source_sha256 == before and Path(job.state.source_copy).is_file()


def test_already_uptodate_articles_are_skipped_not_batched(env):
    job, ex, _ = run_job(env, 6, states={1: "UpToDate", 4: "UpToDate"})
    assert sum(len(c[2]) for c in ex.calls) == 4
    skipped = [a for a in job.state.articles.values() if a.status == SKIPPED]
    assert len(skipped) == 2 and skipped[0].skip_reason and job.state.status == "completed"
    assert job.report()["totals"]["already_uptodate_before_processing"] == 2


def test_batch_size_is_validated():
    for bad in (0, 5001):
        with pytest.raises(ValueError):
            ProcessingConfig(batch_size=bad)
    assert ProcessingConfig().batch_size == 5000 and ProcessingConfig(batch_size=5000).batch_size == 5000


def test_initial_batches_are_balanced_and_never_exceed_the_configured_limit(env):
    tmp, base = env
    cases = ((6000, [3000, 3000]), (9000, [4500, 4500]), (10000, [3334, 3333, 3333]),
             (15000, [5000, 5000, 5000]))
    for total, expected in cases:
        source = make_obx(tmp / f"balanced-{total}.obx", total)
        job = ProcessingJob.create(source, base / f"job-{total}", FakeExecutor(), ProcessingConfig(batch_size=5000))
        sizes = [len(batch.identities) for batch in job.state.batches]
        assert sizes == expected
        assert max(sizes) <= 5000


# ------------------------------------------------------------------ happy path / workers
def test_happy_path_completes_and_worker3_stays_idle(env):
    job, ex, _ = run_job(env, 10)
    assert job.state.status == "completed" and job.state.final_validation["passed"] is True
    assert {w for w, _, _ in ex.calls} == {"worker1"}               # one session: only worker1 ran, worker3 never started
    snap = job.snapshot()
    assert snap["workers"]["worker3"]["state"] == "Idle" and snap["counts"]["recovery_queue"] == 0
    assert snap["counts"]["verified"] == 10 and snap["progress"] == 1.0
    assert (job.store.dir / "report.json").is_file() and (job.store.dir / "report.md").is_file()


def test_concurrency_is_one_by_default_and_when_isolation_is_unverified():
    assert resolve_sessions(ProcessingConfig(), FakeExecutor(isolation=True)) == (1, "")
    n, note = resolve_sessions(ProcessingConfig(max_parallel_sessions=2), FakeExecutor(isolation=False))
    assert n == 1 and "cannot isolate" in note
    n, note = resolve_sessions(ProcessingConfig(max_parallel_sessions=2), FakeExecutor(isolation=True))
    assert n == 1 and "verified" in note
    assert resolve_sessions(ProcessingConfig(max_parallel_sessions=2, session_isolation_verified=True), FakeExecutor(isolation=True))[0] == 2
    assert AutomationExecutor.supports_session_isolation is False and "--profile-dir" in AutomationExecutor.ISOLATION_REQUIREMENT


def test_real_automation_executor_never_runs_parallel_even_if_asked():
    cfg = ProcessingConfig(max_parallel_sessions=3, session_isolation_verified=True)
    assert resolve_sessions(cfg, AutomationExecutor(runner.AutomationConfig()))[0] == 1


def test_two_normal_workers_run_concurrently_only_with_verified_isolation(env):
    cfg = ProcessingConfig(batch_size=2, max_parallel_sessions=2, session_isolation_verified=True)
    ex = FakeExecutor(isolation=True, delay=0.15)
    job, ex, _ = run_job(env, 8, ex, cfg)
    assert ex.max_active == 2 and {w for w, _, _ in ex.calls} == {"worker1", "worker2"}
    assert len({str(p) for p in ex.inputs}) == len(ex.inputs)                         # never the same staged input twice
    assert job.state.status == "completed"
    (env[0] / "b").mkdir()
    seq_job, seq_ex, _ = run_job((env[0] / "b", env[1] / "b"), 8, FakeExecutor(isolation=False, delay=0.01),
                                 ProcessingConfig(batch_size=2, max_parallel_sessions=2))
    assert seq_ex.max_active == 1 and "cannot isolate" in seq_job.state.capability_note


def test_workers_use_separate_work_dirs_and_logs(env):
    cfg = ProcessingConfig(batch_size=2, max_parallel_sessions=3, session_isolation_verified=True)
    ex = FakeExecutor({"VC001": ["stay"]}, isolation=True, delay=0.05)
    job, ex, _ = run_job(env, 6, ex, cfg)
    dirs = {w: job.store.worker_dir(w) for w in ("worker1", "worker2", "worker3")}
    assert len(set(dirs.values())) == 3
    for w in {c[0] for c in ex.calls}:
        assert (job.store.log_dir / f"{w}.log").is_file()
    outs = [Path(b.output_ref) for b in job.state.batches if b.output_ref]
    assert len(set(outs)) == len(outs)                                                   # one output file per batch


# ------------------------------------------------------------------------- recovery
def test_worker3_recovers_failed_articles_and_halves_batches(env):
    plan = {f"VC{i:03d}": ["stay"] for i in range(8)}                  # whole first batch fails once
    job, ex, _ = run_job(env, 8, FakeExecutor(plan), ProcessingConfig(batch_size=8))
    recovery = [c for c in ex.calls if c[0] == "worker3"]
    assert [c[1] for c in ex.calls][0] == "N0001" and [len(c[2]) for c in recovery] == [4, 4]   # 8 -> 4 + 4
    assert job.state.status == "completed"
    assert job.counts()["recovered_by_worker3"] == 8 and job.counts()["succeeded"] == 8
    a = job.state.articles["ofmlvarcode:VC000"]
    assert a.attempts == 2 and a.first_error and [h["result"] for h in a.history] == ["unresolved", "ok"]


def test_partial_failure_retries_only_failed_articles_then_individually(env):
    plan = {"VC001": ["stay", "stay", "ok"], "VC002": ["stay", "stay", "ok"]}
    job, ex, _ = run_job(env, 6, FakeExecutor(plan), ProcessingConfig(batch_size=6, max_attempts=3))
    recovery = [c[2] for c in ex.calls if c[0] == "worker3"]
    assert recovery[0] == ["VC001", "VC002"]                           # only the unresolved two, not the whole batch
    assert recovery[1:] == [["VC001"], ["VC002"]]                      # whole recovery batch failed -> split to singles
    assert job.state.status == "completed"
    assert all(len(c[2]) == 1 or c[0] != "worker3" for c in ex.calls[2:])


def test_successful_articles_are_never_repeated(env):
    plan = {"VC001": ["stay", "ok"]}
    job, ex, _ = run_job(env, 6, FakeExecutor(plan), ProcessingConfig(batch_size=6))
    sent = [code for _, _, codes in ex.calls for code in codes]
    assert sent.count("VC000") == 1 and sent.count("VC001") == 2


def test_retry_limit_is_enforced_and_history_is_kept(env):
    plan = {"VC002": ["stay"] * 10}
    job, ex, _ = run_job(env, 4, FakeExecutor(plan), ProcessingConfig(batch_size=4, max_attempts=3))
    a = job.state.articles["ofmlvarcode:VC002"]
    assert a.status == FAILED and a.attempts == 3 and len(a.history) == 3 and a.history[-1]["note"].startswith("retry limit")
    assert "Migratable" in a.first_error and a.error_kind == "transient"
    assert job.state.status == "failed" and job.final_validation()["passed"] is False
    assert sum(1 for c in ex.calls if "VC002" in c[2]) == 3
    assert job.report()["unverified_articles"][0]["identity"] == "ofmlvarcode:VC002"


MIGRATION = BatchOutcome(runner.FAIL, "failed checks: popup_captured_and_closed | final dialog is not an 'Update status' popup: "
                                      "'Article migration required\\nOne or more articles require migration'")


class _MigrationFor(FakeExecutor):
    """Any batch containing VC002 shows pCon's migration popup (as step18 reports it); other batches succeed."""

    def run_batch(self, request, p, c):
        if "VC002" in [r.ofml_varcode for r in read_records(request.input_obx)]:
            with self._lock:
                self.calls.append((request.worker_id, request.batch_id, [r.ofml_varcode for r in read_records(request.input_obx)]))
            return BatchOutcome(MIGRATION.status, MIGRATION.message)
        return super().run_batch(request, p, c)


def test_migration_popup_batches_are_bisected_down_to_the_one_permanent_article(env):
    job, ex, _ = run_job(env, 4, _MigrationFor(), ProcessingConfig(batch_size=4, max_attempts=9))
    bad = job.state.articles["ofmlvarcode:VC002"]
    assert bad.status == FAILED and bad.error_kind == "permanent" and "migration" in bad.history[-1]["note"]
    assert [len(c[2]) for c in ex.calls if "VC002" in c[2]] == [4, 2, 1]            # 4 -> 2 -> 1, then stops (not retried again)
    assert all(a.status == SUCCEEDED for i, a in job.state.articles.items() if i != bad.identity)
    assert job.state.status == "failed" and bad.attempts == 3 and "Article migration required" in bad.first_error and bad.first_error.startswith("The automation returned no OBX export")


def test_unknown_updatable_and_migratable_states_are_retried_not_permanent(env):
    for state in ("Unknown", "Updatable", "Migratable"):
        assert processing.classify_failure(f"Basket status is {state!r}", state, 1) == "transient"
    assert processing.classify_failure("timeout", "", 1) == "transient"
    assert processing.classify_failure("Article migration required", "", 5) == "transient"       # may be just one of five
    assert processing.classify_failure("Article migration required", "", 1) == "permanent"


def test_unspecific_text_is_never_permanent(env):
    job, ex, _ = run_job(env, 3, FakeExecutor({"VC001": ["invalid", "stay", "ok"]}), ProcessingConfig(batch_size=3, max_attempts=4))
    a = job.state.articles["ofmlvarcode:VC001"]
    assert a.error_kind == "" and a.status == SUCCEEDED and a.attempts == 3        # 'Invalid' status is retried like any other


# ----------------------------------------------------------- returned OBX reconciliation
def test_missing_returned_record_goes_to_recovery(env):
    job, ex, _ = run_job(env, 4, FakeExecutor({"VC001": ["drop"]}), ProcessingConfig(batch_size=4))
    a = job.state.articles["ofmlvarcode:VC001"]
    assert a.history[0]["reason"] == "Article missing from the returned OBX." and a.status == SUCCEEDED and a.recovered_by_worker3


def test_duplicate_returned_records_are_never_success(env):
    job, ex, _ = run_job(env, 3, FakeExecutor({"VC001": ["dup"]}), ProcessingConfig(batch_size=3))
    a = job.state.articles["ofmlvarcode:VC001"]
    assert "2 returned records" in a.history[0]["reason"] and a.history[0]["result"] == "unresolved"
    assert any(x["kind"] == "duplicate" and x["resolved"] for x in job.state.anomalies)       # explained by the clean retry
    assert job.state.status == "completed"


def test_unexpected_returned_records_are_kept_and_block_success(env):
    job, ex, _ = run_job(env, 3, FakeExecutor({"VC001": ["unexpected"]}), ProcessingConfig(batch_size=3))
    unexpected = [x for x in job.state.anomalies if x["kind"] == "unexpected"]
    assert unexpected and "STRANGER" in unexpected[0]["detail"]
    assert all(a.status == SUCCEEDED for a in job.state.articles.values())
    assert job.state.status == "incomplete" and "unexplained" in job.state.final_validation["problems"][0]


def test_ambiguous_identity_matching():
    from services.basket_validation.register import ArticleRecord
    from services.basket_validation.obx_records import ObxRecord
    mk = lambda i, bid: ArticleRecord(f"id{i}", "base", "SAME", "", bid, "BasketArticle", i, "Migratable", keys={"base": "SAME", "basketId": bid})
    # two expected articles share a base number; a record carrying only that number is ambiguous, never guessed
    m = match_records([mk(1, "a"), mk(2, "b")], [ObxRecord(0, base="same", update_state="UpToDate")], ["base"])
    assert set(m.ambiguous) == {"id1", "id2"} and not m.matched and not m.unexpected
    # two identity fields pointing at different articles contradict each other -> ambiguous for both
    m = match_records([mk(1, "a"), mk(2, "b")], [ObxRecord(0, base="same", basket_id="a", update_state="UpToDate")], ["basketId", "base"])
    assert set(m.ambiguous) == {"id1", "id2"} and not m.matched


def test_identity_drift_is_matched_on_the_stable_field_and_reported():
    from services.basket_validation.register import ArticleRecord
    from services.basket_validation.obx_records import ObxRecord
    art = ArticleRecord("ofmlvarcode:X", "ofmlvarcode", "B", "X", "bid", "BasketArticle", 0, "Migratable", keys={"ofmlvarcode": "X", "basketId": "bid"})
    m = match_records([art], [ObxRecord(0, ofml_varcode="CHANGED", basket_id="BID", update_state="UpToDate")])
    assert list(m.matched) == [art.identity] and "ofmlvarcode differs" in m.drift[0]


def test_pcon_renumbering_does_not_break_identity_matching(env):
    job, ex, _ = run_job(env, 3, FakeExecutor({"VC000": ["renumber"]}), ProcessingConfig(batch_size=3))
    assert job.state.articles["ofmlvarcode:VC000"].attempts == 1 and job.state.status == "completed"


@pytest.mark.parametrize("item_type", ["BasketArticle", "BasketAggregate"])
def test_both_item_types_are_valid_uptodate_results_and_never_converted(env, item_type):
    job, ex, src = run_job(env, 3, types={0: item_type, 1: item_type, 2: item_type})
    assert job.state.status == "completed"
    assert {a.item_type for a in job.state.articles.values()} == {item_type}
    assert {a.returned_item_type for a in job.state.articles.values()} == {item_type}
    assert {r.item_type for r in read_records(job.state.batches[0].output_ref)} == {item_type}


def test_batch_with_unvalidated_export_is_not_trusted(env):
    ex = FakeExecutor(batch_status=runner.FAIL)
    ex.fail_batches = []
    job, ex, _ = run_job(env, 2, _NoExportValid(ex), ProcessingConfig(batch_size=2, max_attempts=1))
    assert job.state.status == "failed" and "did not validate" in job.state.articles["ofmlvarcode:VC000"].last_error


class _NoExportValid:
    def __init__(self, inner):
        self.inner, self.supports_session_isolation, self.isolation_note = inner, False, ""

    def run_batch(self, request, p, c):
        out = self.inner.run_batch(request, p, c)
        out.checks["export_valid"] = False
        return out


# --------------------------------------------------------- checkpoint / restart / cancel
def test_checkpoint_is_persisted_after_each_batch_and_resume_skips_verified(env):
    tmp, base = env
    src = make_obx(tmp / "src.obx", 9)
    cancel = threading.Event()

    class StopAfterTwo(FakeExecutor):
        def run_batch(self, request, p, c):
            out = super().run_batch(request, p, c)
            if len(self.calls) == 2:
                cancel.set()
            return out

    job = ProcessingJob.create(src, base, StopAfterTwo(), ProcessingConfig(batch_size=3))
    job.run(cancel)
    assert job.state.status == "cancelled"
    done = {a.identity for a in job.state.articles.values() if a.status == SUCCEEDED}
    on_disk = JobStore(job.store.dir).load()
    assert on_disk.status == "cancelled" and {a.identity for a in on_disk.articles.values() if a.status == SUCCEEDED} == done and len(done) == 6
    assert processing.find_unfinished_jobs(base) == [job.store.dir]

    fresh = FakeExecutor()
    resumed = ProcessingJob.resume(job.store.dir, fresh)
    resumed.run()
    sent = [c for _, _, codes in fresh.calls for c in codes]
    assert sorted(sent) == ["VC006", "VC007", "VC008"]                      # only the unfinished batch
    assert resumed.state.status == "completed" and processing.find_unfinished_jobs(base) == []
    with pytest.raises(RegisterError):
        ProcessingJob.resume(job.store.dir, fresh)                           # finished jobs are not resumable


def test_cancel_is_safe_for_state_and_originals(env):
    cancel = threading.Event()
    cancel.set()
    tmp, base = env
    src = make_obx(tmp / "src.obx", 6)
    digest = runner.sha256_of(src)
    job = ProcessingJob.create(src, base, FakeExecutor(), ProcessingConfig(batch_size=3))
    job.run(cancel)
    assert job.state.status == "cancelled" and runner.sha256_of(src) == digest
    assert all(a.status == "pending" and a.attempts == 0 for a in job.state.articles.values())
    assert JobStore(job.store.dir).load().status == "cancelled"
    assert not list(job.store.dir.rglob("*.tmp"))


def test_in_flight_cancel_returns_batch_to_pending_without_counting_an_attempt(env):
    cancel = threading.Event()

    class Slow(FakeExecutor):
        def run_batch(self, request, p, c):
            threading.Timer(0.05, cancel.set).start()
            return super().run_batch(request, p, c)

    job, ex, _ = run_job(env, 4, Slow(delay=0.3), ProcessingConfig(batch_size=2), cancel=cancel)
    assert job.state.status == "cancelled" and all(a.attempts == 0 for a in job.state.articles.values())
    assert [b.state for b in job.state.batches] == ["pending", "pending"]


def test_restart_reconciles_finished_output_that_was_never_checkpointed(env):
    tmp, base = env
    src = make_obx(tmp / "src.obx", 4)
    job = ProcessingJob.create(src, base, FakeExecutor(), ProcessingConfig(batch_size=4))
    batch = job.state.batches[0]
    batch.state, batch.worker_id = "running", "worker1"                          # crashed mid-run ...
    shutil.copy(batch.input_ref, job.store.batch_dir(batch.batch_id) / "output.obx")   # ... after exporting
    root = ET.parse(job.store.batch_dir(batch.batch_id) / "output.obx")
    for a in root.getroot().iter("bskArticle"):
        a.set("updateState", "UpToDate")
    root.write(job.store.batch_dir(batch.batch_id) / "output.obx")
    job.store.save(job.state)
    ex = FakeExecutor()
    resumed = ProcessingJob.resume(job.store.dir, ex)
    resumed.run()
    assert ex.calls == [] and resumed.state.status == "completed"                  # nothing re-run


def test_interrupted_batch_without_output_runs_again(env):
    tmp, base = env
    job = ProcessingJob.create(make_obx(tmp / "src.obx", 4), base, FakeExecutor(), ProcessingConfig(batch_size=4))
    job.state.batches[0].state, job.state.status = "running", "running"
    job.store.save(job.state)
    ex = FakeExecutor()
    ProcessingJob.resume(job.store.dir, ex).run()
    assert len(ex.calls) == 1


def test_only_one_process_can_drive_a_job(env):
    tmp, base = env
    job = ProcessingJob.create(make_obx(tmp / "src.obx", 2), base, FakeExecutor(), ProcessingConfig(batch_size=2))
    with JobLock(job.store.dir):
        with pytest.raises(JobLockedError):
            JobLock(job.store.dir).acquire()
        with pytest.raises(JobLockedError):
            job.run()
    job.run()


def test_blocking_failure_pauses_job_without_burning_attempts(env):
    ex = FakeExecutor()
    ex.fail_batches = [BatchOutcome(runner.ERROR, "pCon.basket CE is not logged in", blocking=True)]
    job, ex, _ = run_job(env, 4, ex, ProcessingConfig(batch_size=2))
    assert job.state.status == "blocked" and "not logged in" in job.state.message
    assert all(a.attempts == 0 for a in job.state.articles.values()) and len(ex.calls) == 1
    assert processing.find_unfinished_jobs(env[1]) == [job.store.dir]


# --------------------------------------------------------------------- integrity / validation
def test_source_tamper_is_detected_on_resume(env):
    tmp, base = env
    job = ProcessingJob.create(make_obx(tmp / "src.obx", 2), base, FakeExecutor(), ProcessingConfig(batch_size=2))
    Path(job.state.source_copy).write_text("tampered")
    with pytest.raises(RegisterError, match="SHA-256"):
        ProcessingJob.resume(job.store.dir, FakeExecutor()).run()
    assert JobStore(job.store.dir).load().status == "failed"


def test_output_tamper_fails_final_validation(env):
    job, ex, _ = run_job(env, 3)
    Path(job.state.batches[0].output_ref).write_text("changed")
    result = job.final_validation()
    assert result["passed"] is False and "output of batch N0001" in " ".join(result["problems"])


def test_final_validation_requires_every_article_uptodate(env):
    job, _, _ = run_job(env, 3)
    assert job.final_validation()["passed"] is True
    art = job.state.articles["ofmlvarcode:VC001"]
    art.last_status = "Migratable"
    assert job.final_validation()["passed"] is False
    art.last_status, art.status = "UpToDate", RECOVERY
    assert any("no result yet" in p for p in job.final_validation()["problems"])


def test_report_contains_required_sections(env):
    job, _, src = run_job(env, 6, FakeExecutor({"VC001": ["stay"]}), ProcessingConfig(batch_size=3), states={0: "UpToDate"})
    r = json.loads((job.store.dir / "report.json").read_text())
    assert r["totals"] == {"expected": 6, "successfully_updated": 4, "already_uptodate_before_processing": 1,
                           "recovered_by_worker3": 1, "failed": 0, "pending": 0, "skipped": 1}
    assert r["batches"]["normal"] == 2 and r["batches"]["recovery"] == 1 and r["batches"]["attempts"] == 3
    assert r["files"]["source_original"] == str(src) and r["final_validation"]["passed"] is True and "worker3" in r["workers"]


# -------------------------------------------------- through the real runner (fake step18)
FAKE_STEP18 = '''
import json, sys, shutil
from pathlib import Path
import xml.etree.ElementTree as ET
src, out = Path(sys.argv[1]), Path(sys.argv[sys.argv.index("--run-root") + 1]); out.mkdir(parents=True, exist_ok=True)
results = []
for f in sorted(src.glob("*.obx")):
    print(f"[{f.stem}] phase: export")
    tree = ET.parse(f)
    for a in tree.getroot().iter("bskArticle"):
        a.set("updateState", "UpToDate")
    exp = out / "batch_runs" / f.stem / "export.obx"; exp.parent.mkdir(parents=True, exist_ok=True)
    tree.write(exp, encoding="utf-8", xml_declaration=True)
    results.append({"filename": f.name, "status": "PASS", "checks": {k: True for k in %r}, "errors": [],
                    "evidence_dir": str(exp.parent), "export_file": str(exp), "seconds_total": 1})
(out / "step18_batch_report.json").write_text(json.dumps({"results": results}))
''' % list(runner.CHECK_LABELS)


def test_end_to_end_through_existing_runner_with_fake_automation(env):
    tmp, base = env
    root = tmp / "auto"
    root.mkdir()
    (root / runner.SCRIPT_NAME).write_text(FAKE_STEP18, encoding="utf-8")
    cfg = runner.AutomationConfig(automation_root=root, python_exe=Path(sys.executable), runs_dir=tmp / "runs", update_date="11/16/2026")
    src = make_obx(tmp / "src.obx", 5)
    job = ProcessingJob.create(src, base, AutomationExecutor(cfg), ProcessingConfig(batch_size=2, max_parallel_sessions=2))
    job.run()
    assert job.state.status == "completed" and job.state.effective_sessions == 1 and "cannot isolate" in job.state.capability_note
    assert all(Path(b.output_ref).is_file() for b in job.state.batches)
    assert (job.store.worker_dir("worker1") / "automation").is_dir()


def test_existing_runner_result_defaults_remain_compatible():
    r = runner.ValidationResult(runner.PASS, "ok")
    assert r.blocking is False and r.passed


def test_processing_dialog_shows_workers_and_idle_worker3(env, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.dialogs.basket_processing_dialog import BasketProcessingDialog
    tmp, base = env
    src = make_obx(tmp / "src.obx", 6)
    dialog = BasketProcessingDialog(src, executor=FakeExecutor(), jobs_base=base, autostart=False)
    assert dialog.batch_spin.minimum() == 10 and dialog.batch_spin.maximum() == 5000 and dialog.batch_spin.value() == 5000
    assert not dialog.batch_spin.isEnabled()
    dialog.start()
    assert dialog.wait(30000)
    for _ in range(30):
        app.processEvents()
    assert dialog.snapshot["status"] == "completed" and "Idle" in dialog.worker_labels["worker3"].text()
    assert "PASS" in dialog.validation_label.text() and dialog.report_button.isEnabled() and dialog.logs_button.isEnabled()
    dialog.close()


# ============================================================ external automation contract (verified against the real step18)
# The 11 keys written by C:\pcon_automation\step18_batch_obx.py (`checks = {...}`), as seen in its step18_batch_report.json.
REAL_STEP18_CHECK_KEYS = [
    "import_count_and_numbers", "all_selected", "checkboxes_unchecked_verified", "update_clicked_once", "popup_captured_and_closed",
    "popup_updated_equals_selected", "export_valid", "export_count_and_numbers", "export_descriptions_mfr_series_match",
    "export_price_date_all_updated", "cleanup"]


def test_check_labels_match_the_real_step18_report_keys():
    assert list(runner.CHECK_LABELS) == REAL_STEP18_CHECK_KEYS


FAKE_STEP18_REAL_SHAPE = '''
import json, sys
from pathlib import Path
import xml.etree.ElementTree as ET
src, out = Path(sys.argv[1]), Path(sys.argv[sys.argv.index("--run-root") + 1])
(out / "batch_exports").mkdir(parents=True, exist_ok=True)
mode = {mode!r}
results = []
for f in sorted(src.glob("*.obx")):
    if mode == "abort":                      # step18: BatchAbort -> logs, writes a report WITHOUT this file, exits 0
        print("ERROR BATCH ABORTED: not authenticated in headless profile"); continue
    tree = ET.parse(f)
    r = {{"filename": f.name, "status": "FAIL", "checks": {{k: False for k in {keys!r}}}, "errors": [], "update_clicked": False,
         "evidence_dir": str(out / "batch_runs" / f.stem), "export_file": None, "seconds_total": 1}}
    if mode == "network":                    # step18: generic Exception inside the file -> FAIL, error text in r["errors"]
        r["errors"] = ["unexpected Error: Page.goto: net::ERR_NAME_NOT_RESOLVED at https://basket.pcon-solutions.com/"]
        r["status_reason"] = "failed checks: import_count_and_numbers | " + r["errors"][0]
    else:
        arts = list(tree.getroot().iter("bskArticle"))
        for k, a in enumerate(arts):         # partial update: the first article stays Migratable, the rest become UpToDate
            a.set("updateState", "Migratable" if (mode == "partial" and k == 0) else "UpToDate")
            if k == 1: a.set("itemType", "BasketArticle")   # pCon converts BasketAggregate -> BasketArticle (seen in real data)
        exp = out / "batch_exports" / (f.stem + "_updated.obx")          # real naming, absolute path
        tree.write(exp, encoding="utf-8", xml_declaration=True)
        r["checks"] = {{k: True for k in {keys!r}}}
        r["export_file"] = str(exp)
        if mode == "partial":
            r["checks"]["popup_updated_equals_selected"] = False; r["status"] = "FAIL"; r["status_reason"] = "failed checks: popup_updated_equals_selected"
        else:
            r["status"] = "PASS"; r["status_reason"] = "all checks passed"
    results.append(r)
(out / "step18_batch_report.json").write_text(json.dumps({{"results": results}}))
'''


def _auto(tmp, mode):
    root = tmp / f"auto_{mode}"
    root.mkdir()
    (root / runner.SCRIPT_NAME).write_text(FAKE_STEP18_REAL_SHAPE.format(mode=mode, keys=REAL_STEP18_CHECK_KEYS), encoding="utf-8")
    return AutomationExecutor(runner.AutomationConfig(automation_root=root, python_exe=Path(sys.executable), runs_dir=tmp / f"runs_{mode}", update_date="11/16/2026"))


def test_executor_reads_the_real_report_shape_and_keeps_partial_results(env):
    tmp, base = env
    job = ProcessingJob.create(make_obx(tmp / "s.obx", 4), base, _auto(tmp, "partial"), ProcessingConfig(batch_size=4, max_attempts=1))
    job.run()
    a0, a1 = job.state.articles["ofmlvarcode:VC000"], job.state.articles["ofmlvarcode:VC001"]
    assert a0.status == FAILED and "Migratable" in a0.last_error                           # not updated in a FAIL batch with a valid export
    assert a1.status == SUCCEEDED and a1.returned_item_type == "BasketArticle" and a1.item_type == "BasketAggregate"
    assert job.report()["item_type_changed_by_pcon"] == 1 and job.state.status == "failed"
    assert Path(job.state.batches[0].output_ref).name == "output.obx"


def test_not_authenticated_blocks_without_consuming_attempts(env):
    tmp, base = env
    job = ProcessingJob.create(make_obx(tmp / "s.obx", 4), base, _auto(tmp, "abort"), ProcessingConfig(batch_size=2))
    job.run()
    assert job.state.status == "blocked" and "not logged in" in job.state.message
    assert all(a.attempts == 0 and a.status == "pending" for a in job.state.articles.values())


def test_network_error_reported_per_file_blocks_without_consuming_attempts(env):
    tmp, base = env
    job = ProcessingJob.create(make_obx(tmp / "s.obx", 4), base, _auto(tmp, "network"), ProcessingConfig(batch_size=2))
    job.run()
    assert job.state.status == "blocked" and "could not be reached" in job.state.message
    assert all(a.attempts == 0 for a in job.state.articles.values()) and len(job.state.attempts_log) == 0


def test_relative_export_path_is_resolved_against_the_automation_directory(tmp_path):
    from services.basket_validation.executors import _locate
    root = tmp_path / "auto"
    (root / "x").mkdir(parents=True)
    (root / "x" / "e.obx").write_text("<a/>")
    assert _locate(str(Path("x") / "e.obx"), tmp_path / "run", root) == root / "x" / "e.obx"
    assert _locate("nope.obx", tmp_path / "run", root) is None


# ======================================================================= interruption / crash recovery (real processes)
CHILD = r'''
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import xml.etree.ElementTree as ET
from services.basket_validation.executors import BatchOutcome
from services.basket_validation.obx_records import read_records
from services.basket_validation.processing import ProcessingConfig, ProcessingJob
from services.basket_validation.register import JobLock
mode, src, base = sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])

class Ex:
    supports_session_isolation, isolation_note = False, ""
    calls = 0
    def run_batch(self, request, progress, cancel):
        Ex.calls += 1
        if mode == "die_in_executor" and Ex.calls == 2:
            os._exit(7)                                   # application closed during execution of batch 2
        root = ET.parse(request.input_obx).getroot()
        for a in root.iter("bskArticle"):
            a.set("updateState", "UpToDate")
        out = request.work_dir / (request.run_id + ".obx"); out.parent.mkdir(parents=True, exist_ok=True)
        ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
        return BatchOutcome("PASS", "", out, checks={"export_valid": True})

class Job(ProcessingJob):
    def _apply(self, worker, batch, outcome):
        if mode == "die_before_apply" and Path(str(outcome.output_obx or "")).is_file():
            os._exit(7)                                   # output copied to the job, process dies before reconciliation/checkpoint
        super()._apply(worker, batch, outcome)

if mode == "hold_lock":
    job = Job.create(src, base, Ex(), ProcessingConfig(batch_size=2))
    with JobLock(job.store.dir):
        print("LOCKED", job.store.dir, flush=True)
        time.sleep(30)
else:
    job = Job.create(src, base, Ex(), ProcessingConfig(batch_size=2))
    print("JOB", job.store.dir, flush=True)
    job.run()
'''


def _child(tmp, mode, src, base, wait=True):
    import subprocess
    script = tmp / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    repo = str(Path(__file__).resolve().parents[1])
    proc = subprocess.Popen([sys.executable, str(script), repo, mode, str(src), str(base)], stdout=subprocess.PIPE, text=True)
    return proc


def _job_dir_from(proc, marker):
    for line in proc.stdout:
        if line.startswith(marker):
            return Path(line.split(" ", 1)[1].strip())
    raise AssertionError("child did not report a job folder")


def test_process_killed_mid_batch_resumes_without_repeating_verified_articles(env):
    tmp, base = env
    src = make_obx(tmp / "s.obx", 6)
    proc = _child(tmp, "die_in_executor", src, base)
    job_dir = _job_dir_from(proc, "JOB")
    assert proc.wait(60) == 7
    state = JobStore(job_dir).load()
    assert state.status == "running" and [b.state for b in state.batches] == ["done", "running", "pending"]   # the checkpoint left by the crash
    verified = {a.identity for a in state.articles.values() if a.status == SUCCEEDED}
    assert len(verified) == 2
    ex = FakeExecutor()
    resumed = ProcessingJob.resume(job_dir, ex)
    resumed.run()
    sent = [c for _, _, codes in ex.calls for c in codes]
    assert sorted(sent) == ["VC002", "VC003", "VC004", "VC005"] and resumed.state.status == "completed"
    assert {a.identity for a in resumed.state.articles.values() if a.attempts == 1} == set(resumed.state.articles)


def test_output_exists_but_process_dies_before_reconciliation(env):
    tmp, base = env
    src = make_obx(tmp / "s.obx", 4)
    proc = _child(tmp, "die_before_apply", src, base)
    job_dir = _job_dir_from(proc, "JOB")
    assert proc.wait(60) == 7
    state = JobStore(job_dir).load()
    assert state.batches[0].state == "running" and all(a.attempts == 0 for a in state.articles.values())     # nothing checkpointed
    assert (job_dir / "batches" / "N0001" / "output.obx").is_file()                                          # ...but the export is on disk
    ex = FakeExecutor()
    resumed = ProcessingJob.resume(job_dir, ex)
    resumed.run()
    assert [c[1] for c in ex.calls] == ["N0002"]                                                             # N0001 reconciled, not re-run
    assert resumed.state.status == "completed" and resumed.state.articles["ofmlvarcode:VC000"].history[0]["result"] == "ok"


def test_another_process_cannot_resume_a_job_that_is_running(env):
    tmp, base = env
    src = make_obx(tmp / "s.obx", 4)
    proc = _child(tmp, "hold_lock", src, base)
    try:
        job_dir = _job_dir_from(proc, "LOCKED")
        job = ProcessingJob.resume(job_dir, FakeExecutor())
        with pytest.raises(JobLockedError):
            job.run()
        assert JobStore(job_dir).load().status == "created"                                                  # nothing was modified
    finally:
        proc.kill()
        proc.wait()
    ProcessingJob.resume(job_dir, FakeExecutor()).run()                                                      # the lock dies with its process


def test_source_changed_before_resume_is_refused_and_nothing_is_reprocessed(env):
    tmp, base = env
    src = make_obx(tmp / "s.obx", 4)
    cancel = threading.Event()
    cancel.set()
    job = ProcessingJob.create(src, base, FakeExecutor(), ProcessingConfig(batch_size=2))
    job.run(cancel)
    with open(job.state.source_copy, "ab") as handle:
        handle.write(b" ")                                                                                    # one byte
    ex = FakeExecutor()
    with pytest.raises(RegisterError, match="SHA-256"):
        ProcessingJob.resume(job.store.dir, ex).run()
    assert ex.calls == []
    src.write_text("changed original")                                                                        # the user's original may change; the job uses its copy
    assert JobStore(job.store.dir).load().source_sha256 == job.state.source_sha256


# ================================================= real pCon data (skipped when the files are not on this machine)
_REAL_SRC = Path.home() / "Desktop" / "fff.obx"
_REAL_OUT = Path.home() / "Downloads" / "Project_191226-223930.obx"
_REAL_MID = Path.home() / "Downloads" / "Project_191226-223230.obx"


@pytest.mark.skipif(os.environ.get("RUN_REAL_PCON_TESTS") != "1", reason="opt-in real pCon data test; set RUN_REAL_PCON_TESTS=1 to run")
@pytest.mark.skipif(not (_REAL_SRC.is_file() and _REAL_OUT.is_file() and _REAL_MID.is_file()), reason="real pCon round-trip files not available")
def test_real_1414_article_round_trip_reconciles_unambiguously(env):
    tmp, base = env
    job = ProcessingJob.create(_REAL_SRC, base, FakeExecutor(), ProcessingConfig(batch_size=50))
    assert job.state.identity_fields == ["basketId"] and len(job.state.articles) == 1414
    assert any("ofmlvarcode is not unique" in n for n in job.state.notes)
    arts = list(job.state.articles.values())
    for path, expect_uptodate in ((_REAL_OUT, 1414), (_REAL_MID, 1399)):
        m = match_records(arts, read_records(path), job.state.identity_fields)
        assert len(m.matched) == 1414 and not (m.duplicates or m.ambiguous or m.unexpected or m.drift)
        assert sum(r.update_state == "UpToDate" for r in m.matched.values()) == expect_uptodate
    # pCon rewrote final numbers and converted item types: matching must not care, and the types are reported, not converted
    m = match_records(arts, read_records(_REAL_OUT), job.state.identity_fields)
    assert sum(1 for a in arts if m.matched[a.identity].item_type != a.item_type) > 0


# ================================================================= safeguards found by the live run
def test_systematic_failure_stops_the_job_instead_of_burning_sessions(env):
    # live run: every batch of generated 'Migratable' articles failed step18's import check identically
    same = BatchOutcome(runner.FAIL, "imported articles do not match the source (count/order)")
    ex = FakeExecutor()
    ex.fail_batches = [same] * 10
    job, ex, _ = run_job(env, 12, ex, ProcessingConfig(batch_size=3, max_attempts=5))
    assert job.state.status == "blocked" and "same error" in job.state.message and len(ex.calls) == 3
    assert not any(a.status == FAILED for a in job.state.articles.values())            # nothing written off; resumable
    resumed = ProcessingJob.resume(job.store.dir, FakeExecutor())
    resumed.run()
    assert resumed.state.status == "completed"


def test_varied_or_partially_successful_failures_do_not_trip_the_breaker(env):
    job, ex, _ = run_job(env, 9, FakeExecutor({"VC000": ["stay"], "VC003": ["stay"], "VC006": ["stay"]}), ProcessingConfig(batch_size=3))
    assert job.state.status == "completed"


@pytest.mark.skipif(sys.platform != "win32", reason="process-tree termination is the Windows launcher case")
def test_cancel_terminates_the_whole_automation_process_tree(tmp_path):
    import subprocess
    marker = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"Path({str(marker)!r}).write_text(str(child.pid))\n"
        "print('[x] phase: open', flush=True)\n"
        "time.sleep(120)\n")
    root = tmp_path / "auto"
    root.mkdir()
    (root / runner.SCRIPT_NAME).write_text(script, encoding="utf-8")
    cfg = runner.AutomationConfig(automation_root=root, python_exe=Path(sys.executable), runs_dir=tmp_path / "runs", update_date="11/16/2026")
    obx = make_obx(tmp_path / "x.obx", 1)
    cancel = threading.Event()
    threading.Timer(1.5, cancel.set).start()
    result = runner.run_validation([obx], cfg, None, cancel)
    assert result.overall == "CANCELLED"
    pid = int(marker.read_text())
    time.sleep(0.5)
    listing = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    assert str(pid) not in listing                                   # the grandchild (Chrome's owner in real runs) is gone too
