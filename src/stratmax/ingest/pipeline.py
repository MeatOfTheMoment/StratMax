"""Ingest pipeline (ARCHITECTURE.md section 4).

Order for each demo: hash → already stored? → parse (no lock) → store compressed original → stage Parquet →
publish Parquet → one short catalog transaction under the write lock. If the transaction fails, the published
Parquet folders are rolled back, so the catalog never points at missing files and no half-written match exists.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from stratmax.ingest.files import sha256_file, store_compressed
from stratmax.ingest.parse import ParsedMatch, parse_demo
from stratmax.ingest.parsers.awpy_adapter import DemoParseError
from stratmax.ingest.unpack import Limits, Unpacker, UnpackResult, UnsafeArchive, UnsupportedFile, sniff
from stratmax.settings import Settings
from stratmax.settings.gamedata import ResolvedRules, load_economy_rules, load_price_table
from stratmax.settings.models import MATCH_TYPES, SCOPES
from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout
from stratmax.storage.parquet import StagedArtifacts, cleanup, remove_match, rollback
from stratmax.version import INGEST_SCHEMA_VERSION

log = logging.getLogger("stratmax.ingest")

MATCH_TABLES = (
    "match_scopes",
    "match_convars",
    "match_players",
    "match_teams",
    "rounds",
    "player_rounds",
    "team_rounds",
    "purchases",
    "item_transfers",
    "economy_checks",
    "match_artifacts",
)
NEAR_DUPLICATE_SHARED_PLAYERS = 8


@dataclass(frozen=True)
class ScopeTag:
    scope: str
    preset_id: str = ""

    def __post_init__(self) -> None:
        if self.scope not in SCOPES:
            raise ValueError(f"unknown scope {self.scope!r} (allowed: {', '.join(SCOPES)})")
        if self.preset_id and self.scope != "benchmark":
            raise ValueError("a preset can only be given with the benchmark scope")


@dataclass
class FileOutcome:
    name: str
    status: str  # ingested / reingested / duplicate_file / duplicate_match / failed
    match_id: str | None = None
    message: str = ""
    seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)


@dataclass
class IngestReport:
    source: str
    outcomes: list[FileOutcome] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None and all(o.status != "failed" for o in self.outcomes)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(tzinfo=None)


def _table_columns(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    return [
        r[0]
        for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position", [table]
        ).fetchall()
    ]


def insert_frame(con: duckdb.DuckDBPyConnection, table: str, df: pl.DataFrame, **constants: Any) -> int:
    if df.height == 0:
        return 0
    if constants:
        df = df.with_columns([pl.lit(v).alias(k) for k, v in constants.items()])
    cols = [c for c in _table_columns(con, table) if c in df.columns]
    name = f"_ins_{uuid.uuid4().hex[:8]}"
    con.register(name, df.select(cols).to_arrow())
    try:
        con.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {', '.join(cols)} FROM {name}")  # noqa: S608
    finally:
        con.unregister(name)
    return df.height


def tag_match(
    con: duckdb.DuckDBPyConnection, match_id: str, scopes: Iterable[ScopeTag], match_type: str | None, added_by: str
) -> None:
    for tag in scopes:
        con.execute(
            "INSERT INTO match_scopes VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            [match_id, tag.scope, tag.preset_id, _now(), added_by],
        )
    if match_type:
        if match_type not in MATCH_TYPES:
            raise ValueError(f"unknown match type {match_type!r} (allowed: {', '.join(MATCH_TYPES)})")
        con.execute(
            "UPDATE matches SET match_type = ?, updated_at = ? WHERE match_id = ?", [match_type, _now(), match_id]
        )


class Ingestor:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.layout = DataLayout(settings.data_dir).ensure()
        self.timeout = settings.storage.lock_timeout_seconds
        catalog.migrate(self.layout, self.timeout)
        ex = settings.extraction
        self.limits = Limits(ex.max_total_bytes, ex.max_entries, ex.max_nesting)

    # --- entry point -------------------------------------------------------------------------------------------
    def ingest_path(
        self,
        path: Path,
        scopes: Iterable[ScopeTag] = (),
        match_type: str | None = None,
        source: str = "manual",
        source_ref: str | None = None,
        added_by: str = "cli",
    ) -> IngestReport:
        path = Path(path).resolve()
        report = IngestReport(source=path.name)
        scopes = list(scopes)
        if not path.is_file():
            report.error = f"{path} was not found" if not path.exists() else f"{path} is not a file"
            return report
        work = self.layout.tmp / f"unpack-{uuid.uuid4().hex[:12]}"
        work.mkdir(parents=True)
        try:
            kind = sniff(path)
            container = None if kind == "dem" else (sha256_file(path), path.name)
            result: UnpackResult = Unpacker(self.limits, work, self.settings.extraction.rar_tool).unpack(path)
            report.skipped = result.skipped
            if not result.demos:
                report.error = f"{path.name}: no .dem files inside"
            for d in result.demos:
                report.outcomes.append(
                    self._ingest_dem(
                        d.path,
                        d.original_name,
                        container,
                        d.entry_mtime,
                        _mtime(path),
                        scopes,
                        match_type,
                        source,
                        source_ref or str(path),
                        added_by,
                    )
                )
        except (UnsafeArchive, UnsupportedFile) as exc:
            report.error = str(exc)
            log.warning("refused %s: %s", path.name, exc)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return report

    def reingest_match(self, match_id: str) -> FileOutcome:
        """Re-parse a match from its stored original (used when INGEST_SCHEMA_VERSION goes up)."""
        from stratmax.ingest.files import restore_compressed

        with catalog.read(self.layout, self.timeout) as con:
            row = con.execute(
                "SELECT f.file_sha256, f.stored_path, f.original_name, f.container_sha256, f.container_name, "
                "f.entry_mtime, f.file_mtime, f.source, f.source_ref FROM matches m "
                "JOIN demo_files f ON f.file_sha256 = m.canonical_file_sha256 WHERE m.match_id = ?",
                [match_id],
            ).fetchone()
        if row is None or row[1] is None:
            return FileOutcome(match_id, "failed", match_id, "no stored original for this match")
        _sha, stored, name, csha, cname, entry_mtime, file_mtime, source, source_ref = row
        work = self.layout.tmp / f"reingest-{uuid.uuid4().hex[:12]}"
        work.mkdir(parents=True)
        try:
            dem = work / "demo.dem"
            restore_compressed(self.layout.root / stored, dem)
            return self._ingest_dem(
                dem,
                name,
                (csha, cname) if csha else None,
                entry_mtime,
                file_mtime,
                [],
                None,
                source,
                source_ref,
                "reingest",
                force=True,
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def add_review_tables(self, match_id: str) -> FileOutcome:
        """Add the inventory and kill_flags tables (D-103) to a match stored before they existed, from the stored
        original. The other tables are left as they are."""
        from stratmax.ingest.files import restore_compressed
        from stratmax.ingest.parsers import demoparser2_adapter

        t0 = time.monotonic()
        with catalog.read(self.layout, self.timeout) as con:
            row = con.execute(
                "SELECT f.stored_path FROM matches m JOIN demo_files f ON f.file_sha256 = m.canonical_file_sha256 "
                "WHERE m.match_id = ?",
                [match_id],
            ).fetchone()
        if row is None or row[0] is None:
            return FileOutcome(match_id, "failed", match_id, "no stored original for this match")
        work = self.layout.tmp / f"inventory-{uuid.uuid4().hex[:12]}"
        work.mkdir(parents=True)
        try:
            dem = work / "demo.dem"
            restore_compressed(self.layout.root / row[0], dem)
            inv = demoparser2_adapter.inventory_changes(dem)
            flags = demoparser2_adapter.kill_flags(dem)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        staged = StagedArtifacts(self.layout, match_id)
        try:
            staged.add("inventory", inv)
            staged.add("kill_flags", flags)
            moves = staged.publish()
        except BaseException:
            staged.discard()
            raise
        try:
            with catalog.write(self.layout, self.timeout) as con:
                con.execute(
                    "DELETE FROM match_artifacts WHERE match_id = ? AND table_name IN ('inventory', 'kill_flags')",
                    [match_id],
                )
                for a in staged.artifacts():
                    con.execute(
                        "INSERT INTO match_artifacts VALUES (?, ?, ?, ?, ?)",
                        [match_id, a.table, a.relpath, a.rows, a.bytes],
                    )
        except BaseException:
            rollback(moves)
            staged.discard()
            raise
        cleanup(moves)
        staged.discard()
        return FileOutcome(
            match_id, "ok", match_id, f"{inv.height} inventory changes, {flags.height} kills", time.monotonic() - t0
        )

    # --- one demo ---------------------------------------------------------------------------------------------
    def _ingest_dem(
        self,
        dem: Path,
        original_name: str,
        container: tuple[str, str] | None,
        entry_mtime: datetime | None,
        file_mtime: datetime,
        scopes: list[ScopeTag],
        match_type: str | None,
        source: str,
        source_ref: str,
        added_by: str,
        force: bool = False,
    ) -> FileOutcome:
        t0 = time.monotonic()
        sha = sha256_file(dem)
        with catalog.read(self.layout, self.timeout) as con:
            known = con.execute(
                "SELECT status, ingest_schema_version, match_id FROM demo_files WHERE file_sha256 = ?", [sha]
            ).fetchone()
        if known and not force and known[0] in ("ok", "duplicate_match") and known[1] == INGEST_SCHEMA_VERSION:
            if scopes or match_type:
                with catalog.write(self.layout, self.timeout) as con:
                    tag_match(con, known[2], scopes, match_type, added_by)
            return FileOutcome(
                original_name, "duplicate_file", known[2], "this exact file is already stored", time.monotonic() - t0
            )
        played_at, played_src = (entry_mtime, "archive_entry") if entry_mtime else (file_mtime, "file_mtime")
        try:
            prices = load_price_table(self.settings.config_dir, played_at)
            rules = load_economy_rules(self.settings.config_dir, played_at)
            parsed = parse_demo(dem, self.settings, prices, rules)
        except DemoParseError as exc:
            self._record_failure(
                sha, original_name, container, dem, file_mtime, entry_mtime, source, source_ref, str(exc)
            )
            return FileOutcome(original_name, "failed", None, str(exc), time.monotonic() - t0)

        stored = self.layout.stored_demo(sha)
        stored_bytes = store_compressed(
            dem, stored, self.settings.storage.zstd_level, self.settings.storage.zstd_workers
        )
        file_row = {
            "file_sha256": sha,
            "original_name": original_name,
            "source": source,
            "source_ref": source_ref,
            "container_sha256": container[0] if container else None,
            "container_name": container[1] if container else None,
            "bytes": dem.stat().st_size,
            "file_mtime": file_mtime,
            "entry_mtime": entry_mtime,
            "stored_path": stored.relative_to(self.layout.root).as_posix(),
            "stored_bytes": stored_bytes,
            "first_seen_at": _now(),
            "ingested_at": _now(),
            "ingest_schema_version": INGEST_SCHEMA_VERSION,
            "awpy_version": parsed.parser_versions["awpy"],
            "demoparser2_version": parsed.parser_versions["demoparser2"],
            "map_name": parsed.map_name,
            "game_build": str(parsed.header.get("build_num") or ""),
            "error": None,
            "match_id": parsed.match_id,
        }

        with catalog.read(self.layout, self.timeout) as con:
            existing = con.execute(
                "SELECT match_id, canonical_file_sha256 FROM matches WHERE fingerprint = ?", [parsed.fingerprint]
            ).fetchone()
            warnings = self._near_duplicates(con, parsed)
        for r in parsed.restores:
            if r["voided_rounds"]:
                warnings.append(
                    f"the server restored a backup to round {r['restored_to_round']} (tick {r['tick']}); voided "
                    f"round(s) {', '.join(str(n) for n in r['voided_rounds'])} were replaced by the replay"
                )
            else:
                warnings.append(
                    f"round {r['restored_to_round']} was restarted mid-round (tick {r['tick']}); only the replayed "
                    "attempt is counted"
                )
        if existing and existing[1] != sha:
            with catalog.write(self.layout, self.timeout) as con:
                self._upsert_file(con, {**file_row, "status": "duplicate_match", "match_id": existing[0]})
                tag_match(con, existing[0], scopes, match_type, added_by)
            return FileOutcome(
                original_name,
                "duplicate_match",
                existing[0],
                "same match as an already stored demo (different file); kept as an alternate copy",
                time.monotonic() - t0,
            )

        replacing = known[2] if known and known[2] else None
        status = "reingested" if (replacing or existing) else "ingested"
        staged = StagedArtifacts(self.layout, parsed.match_id)
        try:
            for table, df in parsed.artifacts.items():
                staged.add(table, df)
            moves = staged.publish()
        except BaseException:
            staged.discard()
            raise
        try:
            with catalog.write(self.layout, self.timeout) as con:
                if replacing and replacing != parsed.match_id:
                    self._delete_match(con, replacing, keep_scopes_for=parsed.match_id)
                    con.execute("UPDATE demo_files SET match_id = ? WHERE match_id = ?", [parsed.match_id, replacing])
                self._write_match(con, parsed, sha, played_at, played_src, match_type)
                self._upsert_file(con, {**file_row, "status": "ok"})
                for a in staged.artifacts():
                    con.execute(
                        "INSERT INTO match_artifacts VALUES (?, ?, ?, ?, ?)",
                        [parsed.match_id, a.table, a.relpath, a.rows, a.bytes],
                    )
                tag_match(con, parsed.match_id, scopes, match_type, added_by)
        except BaseException:
            rollback(moves)
            staged.discard()
            raise
        cleanup(moves)
        staged.discard()
        if replacing and replacing != parsed.match_id:
            remove_match(self.layout, replacing)
        log.info("%s %s as %s in %.1fs", status, original_name, parsed.match_id, time.monotonic() - t0)
        return FileOutcome(
            original_name, status, parsed.match_id, self._summary(parsed), time.monotonic() - t0, warnings
        )

    # --- helpers ------------------------------------------------------------------------------------------------
    @staticmethod
    def _summary(p: ParsedMatch) -> str:
        a, b = p.score
        names = p.match_teams["team_name"].to_list()
        checks = p.economy_checks
        failed = checks.filter(~pl.col("ok")).height if checks.height else 0
        return (
            f"{p.map_name}, {names[0] or 'team A'} {a}-{b} {names[1] or 'team B'}, {p.rounds.height} rounds, "
            f"{p.tick_rate:.0f} tick; economy checks {checks.height - failed}/{checks.height} passed"
        )

    def _near_duplicates(self, con: duckdb.DuckDBPyConnection, p: ParsedMatch) -> list[str]:
        ours = set(int(s) for s in p.match_players["steamid"].to_list())
        rows = con.execute(
            "SELECT m.match_id, m.rounds_played, list(mp.steamid) FROM matches m "
            "JOIN match_players mp USING (match_id) WHERE m.map_name = ? AND m.fingerprint <> ? "
            "GROUP BY m.match_id, m.rounds_played",
            [p.map_name, p.fingerprint],
        ).fetchall()
        out = []
        for mid, nrounds, steamids in rows:
            shared = len(ours & set(int(s) for s in steamids))
            if shared >= NEAR_DUPLICATE_SHARED_PLAYERS and abs((nrounds or 0) - p.rounds.height) <= 3:
                out.append(
                    f"looks like the same match as {mid} ({shared} shared players, {nrounds} vs "
                    f"{p.rounds.height} rounds) but the round results differ, so it was not merged"
                )
        return out

    def _record_failure(
        self,
        sha: str,
        name: str,
        container: tuple[str, str] | None,
        dem: Path,
        file_mtime: datetime,
        entry_mtime: datetime | None,
        source: str,
        source_ref: str,
        error: str,
    ) -> None:
        with catalog.write(self.layout, self.timeout) as con:
            self._upsert_file(
                con,
                {
                    "file_sha256": sha,
                    "original_name": name,
                    "source": source,
                    "source_ref": source_ref,
                    "container_sha256": container[0] if container else None,
                    "container_name": container[1] if container else None,
                    "bytes": dem.stat().st_size,
                    "file_mtime": file_mtime,
                    "entry_mtime": entry_mtime,
                    "first_seen_at": _now(),
                    "status": "failed",
                    "error": error[:2000],
                    "ingest_schema_version": INGEST_SCHEMA_VERSION,
                },
            )

    @staticmethod
    def _upsert_file(con: duckdb.DuckDBPyConnection, row: dict[str, Any]) -> None:
        old = con.execute("SELECT first_seen_at FROM demo_files WHERE file_sha256 = ?", [row["file_sha256"]]).fetchone()
        if old:
            row = {**row, "first_seen_at": old[0]}
            con.execute("DELETE FROM demo_files WHERE file_sha256 = ?", [row["file_sha256"]])
        cols = list(row)
        con.execute(
            f"INSERT INTO demo_files ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",  # noqa: S608
            [row[c] for c in cols],
        )

    @staticmethod
    def _delete_match(con: duckdb.DuckDBPyConnection, match_id: str, keep_scopes_for: str | None = None) -> None:
        if keep_scopes_for and keep_scopes_for != match_id:
            con.execute("UPDATE match_scopes SET match_id = ? WHERE match_id = ?", [keep_scopes_for, match_id])
            # a better copy of the same match: drawings and playlist entries follow it (D-106)
            for t in ("round_drawings", "playlist_items"):
                con.execute(f"UPDATE {t} SET match_id = ? WHERE match_id = ?", [keep_scopes_for, match_id])  # noqa: S608
        elif not keep_scopes_for:
            for t in ("round_drawings", "playlist_items"):  # deleting a match deletes its drawings (D-106)
                con.execute(f"DELETE FROM {t} WHERE match_id = ?", [match_id])  # noqa: S608
        for t in MATCH_TABLES:
            if t == "match_scopes" and keep_scopes_for:
                continue
            con.execute(f"DELETE FROM {t} WHERE match_id = ?", [match_id])  # noqa: S608
        con.execute("DELETE FROM faceit_matches WHERE match_id = ?", [match_id])  # D-121: `faceit sync` links again
        con.execute("DELETE FROM matches WHERE match_id = ?", [match_id])

    def _write_match(
        self,
        con: duckdb.DuckDBPyConnection,
        p: ParsedMatch,
        sha: str,
        played_at: datetime,
        played_src: str,
        match_type: str | None,
    ) -> None:
        mid = p.match_id
        prev = con.execute(
            "SELECT match_type, created_at, played_at, played_at_source, competition, "
            "faceit_match_id, hltv_match_id FROM matches WHERE match_id = ?",
            [mid],
        ).fetchone()
        for t in MATCH_TABLES:
            if t != "match_scopes":
                con.execute(f"DELETE FROM {t} WHERE match_id = ?", [mid])  # noqa: S608
        con.execute("DELETE FROM matches WHERE match_id = ?", [mid])
        a, b = p.score
        checks = p.economy_checks
        mt = match_type or (prev[0] if prev else self.settings.inbox.default_match_type)
        row = {
            "match_id": mid,
            "fingerprint": p.fingerprint,
            "map_name": p.map_name,
            "game_build": str(p.header.get("build_num") or ""),
            "patch_version": str(p.header.get("patch_version") or ""),
            "server_name": str(p.header.get("server_name") or ""),
            "tick_rate": p.tick_rate,
            "duration_seconds": p.duration_seconds,
            "played_at": prev[2] if prev and prev[2] else played_at,
            "played_at_source": prev[3] if prev and prev[3] else played_src,
            "match_type": mt,
            "competition": prev[4] if prev else None,
            "faceit_match_id": prev[5] if prev else None,
            "hltv_match_id": prev[6] if prev else None,
            "team_a_name": p.match_teams["team_name"][0],
            "team_b_name": p.match_teams["team_name"][1],
            "score_a": a,
            "score_b": b,
            "rounds_played": p.rounds.height,
            "max_rounds": p.max_rounds,
            "overtime": bool(p.rounds["is_overtime"].any()),
            "round_restores": len(p.restores),
            "canonical_file_sha256": sha,
            "ingest_schema_version": INGEST_SCHEMA_VERSION,
            "economy_ruleset_id": p.ruleset.ruleset_id,
            "input_coverage": p.input_coverage,
            "economy_checks_total": checks.height,
            "economy_checks_failed": checks.filter(~pl.col("ok")).height if checks.height else 0,
            "created_at": prev[1] if prev else _now(),
            "updated_at": _now(),
        }
        cols = list(row)
        con.execute(
            f"INSERT INTO matches ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",  # noqa: S608
            [row[c] for c in cols],
        )
        insert_frame(
            con,
            "match_convars",
            pl.DataFrame(
                {"name": list(p.convars), "value": list(p.convars.values())},
                schema={"name": pl.String, "value": pl.String},
            ),
            match_id=mid,
        )
        insert_frame(con, "match_players", p.match_players, match_id=mid)
        insert_frame(con, "match_teams", p.match_teams, match_id=mid)
        insert_frame(con, "rounds", p.rounds, match_id=mid)
        insert_frame(con, "player_rounds", p.player_rounds, match_id=mid)
        insert_frame(con, "team_rounds", p.team_rounds, match_id=mid)
        insert_frame(con, "purchases", p.purchases, match_id=mid)
        insert_frame(con, "item_transfers", p.item_transfers, match_id=mid)
        insert_frame(con, "economy_checks", p.economy_checks, match_id=mid)
        store_ruleset(con, p.ruleset, str(p.header.get("build_num") or ""))
        now = _now()
        for sid, name in p.match_players.select("steamid", "name").iter_rows():
            con.execute(
                "INSERT INTO players (steamid, last_name, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (steamid) DO UPDATE SET last_name = excluded.last_name, "
                "last_seen_at = excluded.last_seen_at",
                [sid, name, now, now],
            )
            if name:
                con.execute("INSERT INTO player_names VALUES (?, ?, ?) ON CONFLICT DO NOTHING", [sid, name, mid])


def store_ruleset(con: duckdb.DuckDBPyConnection, rs: ResolvedRules, game_build: str) -> None:
    """Keep one row per distinct resolved ruleset (D-084); matches point to it by economy_ruleset_id."""
    con.execute(
        "INSERT INTO economy_rulesets VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (ruleset_id) DO UPDATE SET "
        "rules = excluded.rules, overrides = excluded.overrides",
        [
            rs.ruleset_id,
            rs.defaults_id,
            json.dumps(rs.overrides, default=str),
            json.dumps(rs.as_json(), default=str),
            game_build,
            _now(),
        ],
    )


def matches_without(layout: DataLayout, timeout: float, table: str) -> list[str]:
    """Stored matches that have no `table` artifact (stored before the table existed)."""
    with catalog.read(layout, timeout) as con:
        return [
            r[0]
            for r in con.execute(
                "SELECT match_id FROM matches WHERE match_id NOT IN "
                "(SELECT match_id FROM match_artifacts WHERE table_name = ?) ORDER BY created_at",
                [table],
            ).fetchall()
        ]


def outdated_matches(layout: DataLayout, timeout: float) -> list[str]:
    with catalog.read(layout, timeout) as con:
        return [
            r[0]
            for r in con.execute(
                "SELECT match_id FROM matches WHERE ingest_schema_version < ? ORDER BY created_at",
                [INGEST_SCHEMA_VERSION],
            ).fetchall()
        ]


__all__ = [
    "FileOutcome",
    "IngestReport",
    "Ingestor",
    "ScopeTag",
    "insert_frame",
    "matches_without",
    "outdated_matches",
    "store_ruleset",
    "tag_match",
]
