"""Per-match Parquet artifacts: written to a staging folder first, then swapped into place."""

from __future__ import annotations

import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import duckdb
import polars as pl

from stratmax.storage.layout import DataLayout

PART_FILE = "part-0.parquet"
REPLACE_WAITS = (0.2, 0.5, 1.0, 2.0, 4.0)  # seconds between tries


def _replace(src: Path, dst: Path) -> None:
    """os.replace that waits for a folder another program holds for a moment (Windows: a reader, search indexing or a
    virus scan makes it fail with "access denied")."""
    for wait in REPLACE_WAITS:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(wait)
    os.replace(src, dst)


@dataclass(frozen=True)
class Artifact:
    table: str
    rows: int
    bytes: int
    relpath: str  # relative to the data folder, with forward slashes


class StagedArtifacts:
    """Parquet files for one match, staged until the catalog transaction is ready."""

    def __init__(self, layout: DataLayout, match_id: str):
        self.layout = layout
        self.match_id = match_id
        self.dir = layout.staging / f"{match_id}-{uuid.uuid4().hex[:8]}"
        self.dir.mkdir(parents=True, exist_ok=False)
        self.tables: dict[str, pl.DataFrame] = {}
        self._written: dict[str, tuple[int, int]] = {}

    def add(self, table: str, df: pl.DataFrame) -> None:
        target = self.dir / table
        target.mkdir()
        path = target / PART_FILE
        df.write_parquet(path, compression="zstd", compression_level=9, statistics=True)
        self._written[table] = (df.height, path.stat().st_size)

    def artifacts(self) -> list[Artifact]:
        out = []
        for table, (rows, size) in sorted(self._written.items()):
            rel = self.layout.match_partition(table, self.match_id).relative_to(self.layout.root) / PART_FILE
            out.append(Artifact(table, rows, size, rel.as_posix()))
        return out

    def publish(self) -> list[tuple[Path, Path | None]]:
        """Move staged tables into place. Returns (final_dir, trashed_old_dir) pairs for rollback/cleanup."""
        moves: list[tuple[Path, Path | None]] = []
        try:
            for table in sorted(self._written):
                final = self.layout.match_partition(table, self.match_id)
                final.parent.mkdir(parents=True, exist_ok=True)
                old: Path | None = None
                if final.exists():
                    old = self.layout.trash / f"{table}-{self.match_id}-{uuid.uuid4().hex[:8]}"
                    _replace(final, old)
                # Noted before the new table moves in: if that fails, rollback puts the old one back (D-096).
                moves.append((final, old))
                _replace(self.dir / table, final)
        except BaseException:
            rollback(moves)
            raise
        return moves

    def discard(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


def query(sql: str) -> pl.DataFrame:
    """Run one query over Parquet files on its own in-memory DuckDB connection.

    DuckDB's module-level connection (`duckdb.sql`) is shared by the whole process and refuses a second call while one
    is running, so parallel requests (an AI client asking for several rounds at once) failed. A fresh connection per
    query never shares state; it does not open the catalog file.
    """
    con = duckdb.connect()
    try:
        return con.sql(sql).pl()
    finally:
        con.close()


def rollback(moves: list[tuple[Path, Path | None]]) -> None:
    for final, old in reversed(moves):
        shutil.rmtree(final, ignore_errors=True)
        if old is not None and old.exists():
            _replace(old, final)


def cleanup(moves: list[tuple[Path, Path | None]]) -> None:
    for _final, old in moves:
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)


def remove_match(layout: DataLayout, match_id: str) -> None:
    if not layout.parquet.exists():
        return
    for table_dir in layout.parquet.iterdir():
        if table_dir.name.startswith("_"):
            continue
        part = table_dir / f"match_id={match_id}"
        if part.exists():
            shutil.rmtree(part, ignore_errors=True)
