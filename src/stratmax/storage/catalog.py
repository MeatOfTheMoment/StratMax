"""DuckDB catalog access.

DuckDB lets only one process open the file at a time (verified in Phase 0), so connections are opened per
operation and closed straight away (decision D-004). Writers also hold the write lock for the transaction.

Inside one process (the MCP server answers several requests at once) DuckDB also refuses a read-only and a
read-write connection to the same file at the same time, so a readers-writer gate lets reads run together and makes
a write wait until no read is open (D-055).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb

from stratmax.storage.layout import DataLayout
from stratmax.storage.lock import DatabaseBusy, write_lock
from stratmax.storage.migrations import MIGRATIONS
from stratmax.version import CATALOG_SCHEMA_VERSION, INGEST_SCHEMA_VERSION


class _Gate:
    """Readers-writer gate for this process: many reads at once, or one write (or migration) alone."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._readers: dict[int, int] = {}  # thread id -> open reads
        self._writer: int | None = None
        self._waiting_writers = 0

    @contextmanager
    def reading(self, timeout: float) -> Iterator[None]:
        me = threading.get_ident()
        with self._cond:
            # a thread that already reads may open another read even if a writer waits (no self-deadlock)
            ok = self._cond.wait_for(
                lambda: self._writer is None and (self._waiting_writers == 0 or me in self._readers), timeout
            )
            if not ok:
                raise DatabaseBusy(f"The StratMax database is busy with a change. Waited {timeout:.0f} s.")
            self._readers[me] = self._readers.get(me, 0) + 1
        try:
            yield
        finally:
            with self._cond:
                self._readers[me] -= 1
                if not self._readers[me]:
                    del self._readers[me]
                self._cond.notify_all()

    @contextmanager
    def writing(self, timeout: float) -> Iterator[None]:
        me = threading.get_ident()
        with self._cond:
            if me in self._readers or self._writer == me:
                raise RuntimeError("a catalog write was started while this thread holds a catalog connection")
            self._waiting_writers += 1
            try:
                ok = self._cond.wait_for(lambda: self._writer is None and not self._readers, timeout)
            finally:
                self._waiting_writers -= 1
            if not ok:
                self._cond.notify_all()
                raise DatabaseBusy(f"The StratMax database is busy answering other requests. Waited {timeout:.0f} s.")
            self._writer = me
        try:
            yield
        finally:
            with self._cond:
                self._writer = None
                self._cond.notify_all()


_GATE = _Gate()


def _open(layout: DataLayout, read_only: bool, timeout: float) -> duckdb.DuckDBPyConnection:
    deadline = time.monotonic() + timeout
    delay = 0.05
    while True:
        try:
            return duckdb.connect(str(layout.catalog), read_only=read_only)
        except duckdb.IOException as exc:
            if "lock" not in str(exc).lower() or time.monotonic() >= deadline:
                if "lock" in str(exc).lower():
                    raise DatabaseBusy(
                        f"The StratMax database is in use by another StratMax program. Waited {timeout:.0f} s."
                    ) from exc
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.5)


@contextmanager
def read(layout: DataLayout, timeout: float = 10.0) -> Iterator[duckdb.DuckDBPyConnection]:
    """A read-only connection, closed on exit. Creates and migrates the catalog on first use."""
    if not layout.catalog.exists():
        migrate(layout, timeout)
    with _GATE.reading(timeout):
        con = _open(layout, read_only=True, timeout=timeout)
        try:
            yield con
        finally:
            con.close()


@contextmanager
def write(layout: DataLayout, timeout: float = 10.0) -> Iterator[duckdb.DuckDBPyConnection]:
    """A read-write connection inside one transaction, under the write lock."""
    with _GATE.writing(timeout), write_lock(layout.write_lock, timeout):
        con = _open(layout, read_only=False, timeout=timeout)
        try:
            _apply_migrations(con)
            con.execute("BEGIN TRANSACTION")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()


def migrate(layout: DataLayout, timeout: float = 10.0) -> int:
    layout.ensure()
    with _GATE.writing(timeout), write_lock(layout.write_lock, timeout):
        con = _open(layout, read_only=False, timeout=timeout)
        try:
            return _apply_migrations(con)
        finally:
            con.close()


def _apply_migrations(con: duckdb.DuckDBPyConnection) -> int:
    has_meta = con.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_name = 'schema_meta'"
    ).fetchone()[0]
    current = 0
    if has_meta:
        row = con.execute("SELECT value FROM schema_meta WHERE key = 'catalog_schema_version'").fetchone()
        current = int(row[0]) if row else 0
    if current > CATALOG_SCHEMA_VERSION:
        raise RuntimeError(
            f"The database was made by a newer StratMax (schema {current}, "
            f"this program knows {CATALOG_SCHEMA_VERSION})."
        )
    for version in sorted(v for v in MIGRATIONS if v > current):
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(MIGRATIONS[version])
            con.execute("INSERT OR REPLACE INTO schema_meta VALUES ('catalog_schema_version', ?)", [str(version)])
            con.execute(
                "INSERT OR REPLACE INTO schema_meta VALUES ('ingest_schema_version', ?)", [str(INGEST_SCHEMA_VERSION)]
            )
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        current = version
    return current
