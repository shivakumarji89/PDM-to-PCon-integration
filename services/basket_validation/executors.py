"""Worker execution interface for batch processing.

The scheduler (``processing.py``) only knows :class:`BatchExecutor`. :class:`AutomationExecutor` adapts the existing
``step18_batch_obx.py`` runner (``runner.run_validation``) to it, unchanged: same command line, same source protection,
same report contract (11 checks).

Session isolation
-----------------
``step18_batch_obx.py`` is invoked as ``<python> step18_batch_obx.py <input_dir> <MM/DD/YYYY> --run-root <dir>``. That
command line has no argument that selects a browser profile / session, so concurrent runs would share the automation's one
browser profile (the runner already reports "profile in use" for that case). The Workbench therefore declares
``supports_session_isolation = False`` for it, and the scheduler never runs more than one session at a time with it.
Enabling parallelism needs an external change first - see ``AutomationExecutor.ISOLATION_REQUIREMENT``.
"""
from __future__ import annotations

import dataclasses
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from services.basket_validation import runner
from services.basket_validation.runner import AutomationConfig, BasketValidationUnavailable


@dataclass(frozen=True)
class BatchRequest:
    job_id: str
    batch_id: str
    worker_id: str                 # "worker1" / "worker2" / "worker3"
    run_id: str                    # unique per execution attempt
    input_obx: Path                # staged, exclusive to this batch
    work_dir: Path                 # exclusive to this worker (logs, evidence, browser-session settings live below it)


@dataclass
class BatchOutcome:
    status: str                    # runner.PASS / FAIL / NOT_VERIFIED / ERROR / CANCELLED
    message: str = ""
    output_obx: Path | None = None
    evidence_dir: Path | None = None
    checks: dict[str, bool] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    blocking: bool = False         # login / network / profile / cannot start: article retries cannot help
    originals_unchanged: bool | None = None

    @property
    def cancelled(self) -> bool:
        return self.status == "CANCELLED"

    @property
    def export_valid(self) -> bool:
        return bool(self.checks.get("export_valid"))


class BatchExecutor(Protocol):
    supports_session_isolation: bool
    isolation_note: str

    def run_batch(self, request: BatchRequest, on_progress: Callable[[str, str | None], None] | None,
                  cancel: threading.Event | None) -> BatchOutcome: ...


class AutomationExecutor:
    """Runs one staged batch OBX through the existing standalone automation (one automation process per call)."""

    supports_session_isolation = False
    ISOLATION_REQUIREMENT = (
        "step18_batch_obx.py has no command-line argument for a browser profile/session (only <input_dir>, <date> and "
        "--run-root), so parallel runs would share one pCon.basket browser profile. Before concurrency can be enabled the "
        "external automation must accept a per-run profile directory (for example a --profile-dir argument), and this "
        "executor must pass it.")
    isolation_note = ISOLATION_REQUIREMENT

    def __init__(self, config: AutomationConfig | None = None) -> None:
        self.config = config or AutomationConfig.from_environment()

    def run_batch(self, request: BatchRequest, on_progress=None, cancel=None) -> BatchOutcome:
        cfg = dataclasses.replace(self.config, runs_dir=request.work_dir / "automation")
        try:
            result = runner.run_validation([request.input_obx], cfg, on_progress, cancel)
        except BasketValidationUnavailable as exc:
            return BatchOutcome(runner.ERROR, str(exc), blocking=True)
        file = result.files[0] if result.files else None
        outcome = BatchOutcome(status=file.status if file and result.overall != "CANCELLED" else result.overall,
                               # the file's own status_reason carries step18's failed checks AND its error text (e.g. which check
                               # stopped the file, or the migration popup); the run-level message is only "Not passed - ..."
                               message=((file.reason if file and file.status != runner.PASS and not result.blocking else "") or result.message
                                        or (file.reason if file else "")),
                               evidence_dir=Path(result.run_dir) if result.run_dir else None,
                               checks=dict(file.checks) if file else {}, errors=list(file.errors) if file else [],
                               blocking=result.blocking, originals_unchanged=result.originals_unchanged)
        if file and not outcome.blocking:
            # step18 catches per-file Playwright/network errors and reports them in the file's errors, not on the console
            friendly = runner._friendly_failure("\n".join([file.reason, *file.errors]))  # noqa: SLF001
            if friendly:
                outcome.blocking, outcome.message = True, friendly
        if result.originals_unchanged is False:
            outcome.status, outcome.blocking = runner.ERROR, True
        if file and file.export_file and result.run_dir:
            outcome.output_obx = _locate(file.export_file, Path(result.run_dir), Path(cfg.automation_root))
        return outcome


def _locate(export_file: str, run_dir: Path, automation_root: Path) -> Path | None:
    """step18 reports ``export_file`` as ``str(<run-root>/batch_exports/<stem>_updated.obx)``: absolute whenever the run root is.

    A relative value is resolved against the run folder and the automation's working directory (the subprocess cwd).
    """
    raw = Path(export_file)
    candidates = [raw] if raw.is_absolute() else [automation_root / raw, run_dir / "run" / raw, run_dir / raw]
    return next((c for c in candidates if c.is_file()), None)


def copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    shutil.copy2(source, tmp)
    tmp.replace(target)
