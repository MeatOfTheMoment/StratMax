"""Load catalog rows and Parquet artifacts for a set of matches.

Scope rule (CLAUDE.md): every query names its scopes. Without an explicit scope, benchmark matches are left out so
benchmark data never mixes into team, opponent or player analysis by accident.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import duckdb
import polars as pl

from stratmax.analytics.stats import mark_match_end_deaths
from stratmax.storage import catalog, parquet
from stratmax.storage.layout import DataLayout

SCOPE_DEFAULT = "default"
SCOPE_ALL = "all"


@dataclass(frozen=True)
class MatchFilter:
    scope: str = SCOPE_DEFAULT  # default (everything except benchmark) / all / <scope> / benchmark:<preset>
    map_name: str | None = None
    match_type: str | None = None
    match_ids: tuple[str, ...] = ()

    def describe(self) -> str:
        parts = []
        if self.scope == SCOPE_DEFAULT:
            parts.append("all matches except benchmark matches")
        elif self.scope == SCOPE_ALL:
            parts.append("all matches including benchmarks")
        else:
            parts.append(f"matches tagged {self.scope}")
        if self.map_name:
            parts.append(f"map {self.map_name}")
        if self.match_type:
            parts.append(f"type {self.match_type}")
        if self.match_ids:
            parts.append(f"match {', '.join(self.match_ids)}")
        return ", ".join(parts)


def norm_map(name: str | None) -> str | None:
    if not name:
        return None
    name = name.strip().lower().replace(" ", "")
    aliases = {"dust2": "de_dust2", "d2": "de_dust2", "dustii": "de_dust2"}
    return aliases.get(name, name if name.startswith("de_") else f"de_{name}")


def select_matches(layout: DataLayout, f: MatchFilter, timeout: float = 10.0) -> pl.DataFrame:
    where, args = [], []
    if f.scope == SCOPE_DEFAULT:
        where.append(
            "NOT EXISTS (SELECT 1 FROM match_scopes s WHERE s.match_id = m.match_id AND s.scope = 'benchmark')"
        )
    elif f.scope != SCOPE_ALL:
        scope, _, preset = f.scope.partition(":")
        where.append(
            "EXISTS (SELECT 1 FROM match_scopes s WHERE s.match_id = m.match_id AND s.scope = ?"  # noqa: S608
            + (" AND s.preset_id = ?" if preset else "")
            + ")"
        )
        args += [scope, preset] if preset else [scope]
    if f.map_name:
        where.append("m.map_name = ?")
        args.append(norm_map(f.map_name))
    if f.match_type:
        where.append("m.match_type = ?")
        args.append(f.match_type)
    if f.match_ids:
        where.append(f"m.match_id IN ({', '.join('?' for _ in f.match_ids)})")
        args += list(f.match_ids)
    sql = (
        # Only fixed SQL fragments are joined here; every value is a ? parameter.
        "SELECT match_id, map_name, match_type, tick_rate, played_at, team_a_name, team_b_name, score_a, score_b, "  # noqa: S608
        "rounds_played, round_restores FROM matches m "
        + ("WHERE " + " AND ".join(where) if where else "")
        + " ORDER BY played_at"
    )
    with catalog.read(layout, timeout) as con:
        return _pl(con, sql, args)


@dataclass
class Frames:
    matches: pl.DataFrame
    rounds: pl.DataFrame
    player_rounds: pl.DataFrame
    team_rounds: pl.DataFrame
    tables: dict[str, pl.DataFrame] = field(default_factory=dict)

    @property
    def match_ids(self) -> list[str]:
        return self.matches["match_id"].to_list()

    @property
    def tick_rates(self) -> pl.DataFrame:
        return self.matches.select("match_id", "tick_rate")


def _pl(con: duckdb.DuckDBPyConnection, sql: str, args: list | None = None) -> pl.DataFrame:
    """Query result as Polars (DuckDB 2.0 connections return Arrow; .pl() exists only on relations)."""
    return pl.from_arrow(con.sql(sql, params=args or None).to_arrow_table())


def _catalog_frame(con: duckdb.DuckDBPyConnection, table: str, ids: list[str], cols: str = "*") -> pl.DataFrame:
    if not ids:
        return _pl(con, f"SELECT {cols} FROM {table} LIMIT 0")  # noqa: S608
    marks = ", ".join("?" for _ in ids)
    return _pl(con, f"SELECT {cols} FROM {table} WHERE match_id IN ({marks})", ids)  # noqa: S608


def load_frames(
    layout: DataLayout, matches: pl.DataFrame, parquet_tables: tuple[str, ...] = (), timeout: float = 10.0
) -> Frames:
    ids = matches["match_id"].to_list()
    with catalog.read(layout, timeout) as con:
        rounds = _catalog_frame(con, "rounds", ids)
        pr = _catalog_frame(con, "player_rounds", ids)
        tr = _catalog_frame(con, "team_rounds", ids)
        arts = _catalog_frame(con, "match_artifacts", ids, "match_id, table_name, path")
    frames = Frames(matches, rounds.filter(~pl.col("is_knife").fill_null(False)), pr, tr)
    knife = rounds.filter(pl.col("is_knife").fill_null(False)).select("match_id", "round_num")
    if knife.height:
        frames.player_rounds = pr.join(knife, on=["match_id", "round_num"], how="anti")
        frames.team_rounds = tr.join(knife, on=["match_id", "round_num"], how="anti")
    for table in parquet_tables:
        parts = []
        for mid, path in arts.filter(pl.col("table_name") == table).select("match_id", "path").iter_rows():
            df = pl.read_parquet(layout.root / path)
            parts.append(df.with_columns(match_id=pl.lit(mid)))
        df = pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()
        if df.height and "round_num" in df.columns and knife.height:
            df = df.join(knife, on=["match_id", "round_num"], how="anti")
        if table == "kills" and df.height:
            df = mark_match_end_deaths(df, rounds)  # FACEIT's removals after the match are not deaths (D-152)
        frames.tables[table] = df
    return frames


def grenade_throws(grenades: pl.DataFrame) -> pl.DataFrame:
    """One row per thrown grenade (its first observed position), from awpy's trajectory rows."""
    if grenades.height == 0:
        return pl.DataFrame(
            schema={
                "match_id": pl.String,
                "round_num": pl.Int32,
                "tick": pl.Int32,
                "thrower_steamid": pl.UInt64,
                "thrower_side": pl.String,
                "type": pl.String,
                "x": pl.Float32,
                "y": pl.Float32,
                "z": pl.Float32,
            }
        )
    return (
        grenades.sort("tick")
        .group_by("match_id", "entity_id", "entity_serial", "start_tick", maintain_order=True)
        .first()
        .select(
            "match_id",
            "round_num",
            pl.col("start_tick").alias("tick"),
            "thrower_steamid",
            "thrower_side",
            "type",
            "x",
            "y",
            "z",
        )
    )


def position_samples(layout: DataLayout, match_id: str, every_ticks: int, timeout: float = 10.0) -> pl.DataFrame:
    """Alive players' positions and place names every `every_ticks` ticks (from the full-tick table)."""
    with catalog.read(layout, timeout) as con:
        row = con.execute(
            "SELECT path FROM match_artifacts WHERE match_id = ? AND table_name = 'ticks'", [match_id]
        ).fetchone()
    if not row:
        return pl.DataFrame()
    path = (layout.root / row[0]).as_posix().replace("'", "''")
    q = (
        f"SELECT tick, steamid, X, Y, Z, last_place_name, round_num FROM read_parquet('{path}') "  # noqa: S608
        f"WHERE is_alive AND tick % {int(every_ticks)} = 0"
    )
    return parquet.query(q).with_columns(match_id=pl.lit(match_id))


POSITION_COLUMNS = ("tick", "steamid", "X", "Y", "Z", "last_place_name", "round_num")


def position_samples_many(
    layout: DataLayout, match_ids: list[str], every_ticks: int, timeout: float = 10.0
) -> list[pl.DataFrame]:
    """`position_samples` of each match, in the same order: one catalog query for every file and one parallel read
    of all of them (D-147); an empty frame for a match without a full-tick table."""
    ids = list(match_ids)
    if not ids:
        return []
    with catalog.read(layout, timeout) as con:
        rows = con.execute(
            "SELECT match_id, path FROM match_artifacts WHERE table_name = 'ticks' AND list_contains(?, match_id)",
            [ids],
        ).fetchall()
    every = int(every_ticks)
    plans = {
        mid: pl.scan_parquet(layout.root / path)
        .filter(pl.col("is_alive") & (pl.col("tick") % every == 0))
        .select(POSITION_COLUMNS)
        .with_columns(match_id=pl.lit(mid))
        for mid, path in rows
    }
    got = dict(zip(plans, pl.collect_all(list(plans.values())), strict=True))
    return [got.get(mid, pl.DataFrame()) for mid in ids]
