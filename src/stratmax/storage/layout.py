"""Where everything lives inside the data folder (ARCHITECTURE.md section 5.1)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DataLayout:
    root: Path

    @property
    def catalog(self) -> Path:
        return self.root / "stratmax.duckdb"

    @property
    def write_lock(self) -> Path:
        return self.root / ".write.lock"

    @property
    def parquet(self) -> Path:
        return self.root / "parquet"

    @property
    def staging(self) -> Path:
        return self.root / "parquet" / "_staging"

    @property
    def trash(self) -> Path:
        return self.root / "parquet" / "_trash"

    @property
    def demos(self) -> Path:
        return self.root / "demos"

    @property
    def incoming(self) -> Path:
        return self.root / "incoming"

    @property
    def tmp(self) -> Path:
        return self.root / "tmp"

    @property
    def quarantine(self) -> Path:
        return self.root / "quarantine"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def private(self) -> Path:
        return self.root / "private"

    def ensure(self) -> DataLayout:
        for p in (
            self.root,
            self.parquet,
            self.staging,
            self.trash,
            self.demos,
            self.incoming,
            self.tmp,
            self.quarantine,
            self.cache,
            self.logs,
            self.private,
        ):
            p.mkdir(parents=True, exist_ok=True)
        return self

    def table_dir(self, table: str) -> Path:
        return self.parquet / table

    def match_partition(self, table: str, match_id: str) -> Path:
        return self.parquet / table / f"match_id={match_id}"

    def stored_demo(self, sha256: str) -> Path:
        return self.demos / sha256[:2] / f"{sha256}.dem.zst"
