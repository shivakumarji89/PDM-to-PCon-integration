"""Read a saved ``.mkproj`` in a short-lived child process (no Qt, no UI imports).

Snapshot reconstruction is CPU-bound pure Python. In a QThread it shares the GIL with the
GUI thread, so the child process owns the whole read/deserialize step and sends the
picklable domain ``Project`` back over a one-way pipe. This module must stay importable
without PySide6: the ``spawn`` child imports it (and nothing from ``ui``).
"""
from __future__ import annotations

import multiprocessing
import time
from typing import Callable


class ProjectOpenCancelled(RuntimeError):
    """The user cancelled while the project was being read."""


def _child_main(path: str, sender) -> None:
    try:
        from services.project_service import ProjectService

        sender.send((True, ProjectService(None).read_project(path)))
    except BaseException as error:  # noqa: BLE001 - report every child failure to the parent
        try:
            sender.send((False, f"{type(error).__name__}: {error}"))
        except Exception:  # noqa: BLE001
            pass
    finally:
        sender.close()


def read_project_isolated(path: str, is_cancelled: Callable[[], bool] = lambda: False,
                          poll_seconds: float = 0.1, timeout: float | None = None):
    """Return the ``Project`` read from ``path`` by a spawned child process.

    Raises ``ProjectOpenCancelled`` on cancellation and ``RuntimeError`` on child failure,
    a child that died without answering, or ``timeout``. The child and both pipe ends are
    always released.
    """
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_child_main, args=(str(path), sender), name="MKProjectReader")
    started = time.monotonic()
    try:
        process.start()
        sender.close()  # the parent must not hold the write end, or a dead child never gives EOF
        while True:
            if is_cancelled():
                raise ProjectOpenCancelled("Opening the project was cancelled.")
            if timeout is not None and time.monotonic() - started > timeout:
                raise RuntimeError(f"Reading the project timed out after {timeout:.0f} seconds.")
            if receiver.poll(poll_seconds):
                try:
                    ok, payload = receiver.recv()
                except EOFError:
                    raise RuntimeError(
                        f"The project reader process ended unexpectedly (exit code {process.exitcode})."
                    ) from None
                break
            if not process.is_alive() and not receiver.poll(0):
                raise RuntimeError(
                    f"The project reader process ended unexpectedly (exit code {process.exitcode})."
                )
        if not ok:
            raise RuntimeError(str(payload))
        return payload
    finally:
        try:
            receiver.close()
        finally:
            try:
                sender.close()
            except OSError:
                pass
            if process.is_alive():
                process.terminate()
            if process.pid is not None:
                process.join(5)
