"""Process-wide, file-identity-keyed cache for read-only MDB lookups.

Every MDB read spawns a 32-bit PowerShell/ADODB bridge process (~1.8 s each), so repeating the same
read-only lookup on every workflow refresh is expensive. Entries are keyed by the *normalised MDB path*
plus a caller-chosen key, and are only valid while the file's identity ``(size, mtime_ns)`` is unchanged:

* a different MDB never shares an entry with another (the path is part of the key);
* a modified MDB (size or mtime changed) is a miss, so stale data is never served;
* :func:`invalidate` drops one path (explicit refresh) and :func:`clear` drops everything.

Only read paths use this cache. Nothing here writes to an MDB.
"""
from __future__ import annotations

import os
import threading
from typing import Any

_LOCK = threading.RLock()
#: normalised path -> (file signature, {key: value})
_ENTRIES: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}

#: Sentinel distinguishing "not cached" from a cached ``None``.
MISS = object()


def norm_path(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def file_signature(path: Any) -> tuple[int, int] | None:
    """``(size, mtime_ns)`` of ``path``, or ``None`` when it cannot be stat'ed (never cached then)."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def get(path: Any, key: str) -> Any:
    """The cached value for ``(path, key)`` if the file is unchanged, else :data:`MISS`."""
    signature = file_signature(path)
    if signature is None:
        return MISS
    with _LOCK:
        entry = _ENTRIES.get(norm_path(path))
        if entry is None or entry[0] != signature:
            return MISS
        return entry[1].get(key, MISS)


def put(path: Any, key: str, value: Any, signature: tuple[int, int] | None = None) -> None:
    """Cache ``value``. ``signature`` should be the file identity taken *before* the read, so a
    file modified mid-read is stored under the old identity and misses on the next lookup."""
    signature = signature or file_signature(path)
    if signature is None:
        return
    with _LOCK:
        normalised = norm_path(path)
        entry = _ENTRIES.get(normalised)
        if entry is None or entry[0] != signature:
            entry = _ENTRIES[normalised] = (signature, {})
        entry[1][key] = value


class _Flight:
    __slots__ = ("done", "value", "error")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: BaseException | None = None


#: (normalised path, key, file signature) -> computation currently running on some thread.
_IN_FLIGHT: dict[tuple[str, str, tuple[int, int]], _Flight] = {}


def single_flight(path: Any, key: str, signature: tuple[int, int] | None, compute) -> Any:
    """Run ``compute()`` once for identical ``(path, key, file identity)`` inputs.

    Concurrent callers with the same inputs wait for and share the first caller's result (or its
    exception). The registry entry is always removed when the computation ends, success or failure, so
    a failure is never replayed to later callers. A different path or a changed file identity is a
    different flight, so results are never shared across repositories or file versions.
    """
    if signature is None:
        return compute()
    flight_key = (norm_path(path), key, signature)
    with _LOCK:
        flight = _IN_FLIGHT.get(flight_key)
        owner = flight is None
        if owner:
            flight = _IN_FLIGHT[flight_key] = _Flight()
    if not owner:
        flight.done.wait()
        if flight.error is not None:
            raise flight.error
        return flight.value
    try:
        flight.value = compute()
        return flight.value
    except BaseException as exc:
        flight.error = exc
        raise
    finally:
        with _LOCK:
            _IN_FLIGHT.pop(flight_key, None)
        flight.done.set()


def invalidate(path: Any) -> None:
    """Forget everything cached for ``path`` (explicit refresh)."""
    with _LOCK:
        _ENTRIES.pop(norm_path(path), None)


def clear() -> None:
    with _LOCK:
        _ENTRIES.clear()
