"""Cross-process write lock (decision D-004, D-018: `filelock` uses msvcrt locking on Windows)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock, Timeout


class DatabaseBusy(Exception):
    """Another StratMax program is writing; try again in a moment."""


@contextmanager
def write_lock(lock_path: Path, timeout: float) -> Iterator[None]:
    lock = FileLock(str(lock_path))
    try:
        lock.acquire(timeout=timeout)
    except Timeout as exc:
        raise DatabaseBusy(
            f"The StratMax database is busy (another StratMax program is writing). Waited {timeout:.0f} s."
        ) from exc
    try:
        yield
    finally:
        lock.release()
