"""Suite-wide cleanup for Qt background work.

Some UI tests create pages whose background jobs outlive the page.  Waiting
only in the tests that created those jobs is insufficient: a worker from an
earlier module can still be running while a later test paints or destroys Qt
widgets.  On Windows this can surface as a native access violation rather
than a normal Python exception.

Drain the global pool after every test, then deliver queued worker-completion
signals and deferred QObject deletions on the GUI thread.  Repeat because a
completion callback may legitimately schedule a follow-up task.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _drain_qt_background_tasks_between_tests():
    """Do not let Qt worker threads or their queued callbacks leak across tests."""
    yield

    from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool

    pool = QThreadPool.globalInstance()
    app = QCoreApplication.instance()

    # A completion callback may enqueue a follow-up task (for example, a
    # catalogue fingerprint check that discovers a change and starts a scan).
    # Drain and deliver only queued calls/deferred deletes; avoid processEvents,
    # which can dispatch unrelated COM-backed Windows events in test processes.
    for _ in range(20):
        assert pool.waitForDone(10000), (
            "Qt background tasks did not finish within 10 seconds after a test"
        )
        if app is not None:
            QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if pool.activeThreadCount() == 0:
            break
    else:
        pytest.fail("Qt background tasks kept scheduling work during test cleanup")

    assert pool.activeThreadCount() == 0, (
        "Qt background worker remained active after test cleanup"
    )
