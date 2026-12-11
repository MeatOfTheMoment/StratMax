"""Parse one .dem into a ParsedMatch: every normalized table plus the Parquet artifacts (no storage I/O)."""

from __future__ import annotations

import concurrent.futures as cf
import logging
import multiprocessing
import os
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl

from stratmax.analytics.stats import mark_match_end_deaths
from stratmax.ingest import normalize as N
from stratmax.ingest.parsers import awpy_adapter, demoparser2_adapter
from stratmax.settings import Settings
from stratmax.settings.gamedata import EconomyRules, PriceTable, ResolvedRules, resolve_economy_rules

log = logging.getLogger("stratmax.ingest")


@dataclass
class ParsedMatch:
    fingerprint: str
    match_id: str
    map_name: str
    header: dict[str, Any]
    convars: dict[str, str]
    tick_rate: float
    duration_seconds: float | None
    max_rounds: int
    rounds: pl.DataFrame
    player_rounds: pl.DataFrame
    team_rounds: pl.DataFrame
    purchases: pl.DataFrame
    item_transfers: pl.DataFrame
    economy_checks: pl.DataFrame
    ruleset: ResolvedRules
    match_players: pl.DataFrame
    match_teams: pl.DataFrame
    artifacts: dict[str, pl.DataFrame]
    parser_versions: dict[str, str]
    restores: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def score(self) -> tuple[int, int]:
        last = self.rounds.sort("round_num").tail(1)
        if last.height == 0:
            return (0, 0)
        a = int(last["score_a_before"][0]) + int(last["winner_team_key"][0] == "A")
        b = int(last["score_b_before"][0]) + int(last["winner_team_key"][0] == "B")
        return (a, b)

    @property
    def input_coverage(self) -> float | None:
        c = self.player_rounds["input_coverage"].drop_nulls()
        return float(c.mean()) if c.len() else None


def _team_names(match_players: pl.DataFrame) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for tk in ("A", "B"):
        names = [n for n in match_players.filter(pl.col("team_key") == tk)["team_name"].to_list() if n]
        out[tk] = Counter(names).most_common(1)[0][0] if names else None
    return out


def _timed(fn: Callable[..., Any], *args: Any) -> tuple[Any, float]:
    t0 = time.monotonic()
    out = fn(*args)
    return out, time.monotonic() - t0


def _worker_start() -> None:
    sys.stdout = sys.stderr  # the MCP server's stdout is its protocol: nothing a worker prints may land there


class _Later:
    """A pass run when its result is first asked for (one process: the passes run in the original order)."""

    def __init__(self, fn: Callable[..., Any], args: tuple[Any, ...]) -> None:
        self.fn, self.args, self.done = fn, args, None

    def result(self) -> tuple[Any, float]:
        if self.done is None:
            self.done = _timed(self.fn, *self.args)
        return self.done


class _Passes:
    """Runs the parser passes over the demo file. With more than one worker they run at once in worker processes
    (D-147): awpy and demoparser2 hold Python's lock while they parse, so threads would not help. Every pass is a
    pure function of the file, so the results are the same either way."""

    def __init__(self, workers: int) -> None:
        self.pool: cf.ProcessPoolExecutor | None = None
        if workers > 1:
            ctx = multiprocessing.get_context("spawn")
            self.pool = cf.ProcessPoolExecutor(max_workers=workers, mp_context=ctx, initializer=_worker_start)

    def start(self, fn: Callable[..., Any], *args: Any) -> cf.Future | _Later:
        return self.pool.submit(_timed, fn, *args) if self.pool else _Later(fn, args)

    def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)


def parse_demo(path: Path, settings: Settings, prices: PriceTable, rules: EconomyRules) -> ParsedMatch:
    workers = max(1, min(settings.ingest.parse_workers, os.cpu_count() or 1))
    if workers > 1:
        try:
            return _parse(path, settings, prices, rules, workers)
        except cf.process.BrokenProcessPool:
            log.warning("parsing in %d worker processes failed; parsing %s in this process instead", workers, path.name)
    return _parse(path, settings, prices, rules, 1)


def _parse(path: Path, settings: Settings, prices: PriceTable, rules: EconomyRules, workers: int) -> ParsedMatch:
    passes = _Passes(workers)
    try:
        return _parse_with(path, settings, prices, rules, passes)
    finally:
        passes.close()


def _parse_with(
    path: Path, settings: Settings, prices: PriceTable, rules: EconomyRules, passes: _Passes
) -> ParsedMatch:
    t_start = time.monotonic()
    D = demoparser2_adapter
    # every pass that needs only the file starts now; the order puts the longest first
    awpy_job = passes.start(awpy_adapter.parse, path, settings.ingest.snapshot_seconds)
    ticks_job = passes.start(D.full_ticks, path)
    events_job = passes.start(D.round_events, path)
    spend_job = passes.start(D.spend_changes, path)
    pickups_job = passes.start(D.item_pickups, path)
    inventory_job = passes.start(D.inventory_changes, path)
    flags_job = passes.start(D.kill_flags, path)
    inputs_job = passes.start(D.inputs, path)

    timings: dict[str, float] = {}
    a, timings["awpy"] = awpy_job.result()
    window = round(settings.ingest.input_history_window_seconds * a.tick_rate)
    history_job = None
    if window:  # needs only awpy's events, so it starts as soon as awpy is done
        event_ticks = (
            pl.concat(
                [
                    a.tables["shots"].select(pl.col("tick").cast(pl.Int32)),
                    a.tables["damages"].select(pl.col("tick").cast(pl.Int32)),
                    a.tables["kills"].select(pl.col("tick").cast(pl.Int32)),
                ]
            )["tick"]
            .unique()
            .to_list()
        )
        history_job = passes.start(D.input_history, path, N.history_window_ticks(event_ticks, window))
    events, t_events = events_job.result()
    t0 = time.monotonic()
    rec = N.reconcile_rounds(a.tables["rounds"], events)
    timings["rounds"] = t_events + time.monotonic() - t0
    raw_rounds = rec.rounds
    if raw_rounds.height == 0:
        raise awpy_adapter.DemoParseError("the demo has no completed rounds")
    map_name = str(a.header.get("map_name") or "unknown")
    max_rounds = int(a.convars.get("mp_maxrounds", "24") or 24)

    t0 = time.monotonic()
    labels = N.sample_ticks(raw_rounds)
    everyone, _ = passes.start(D.sample, path, D.ECON_FIELDS, labels["tick"].to_list()).result()
    samples = N.without_coaches(everyone)
    timings["economy_samples"] = time.monotonic() - t0

    def sides_of(rows: pl.DataFrame) -> pl.DataFrame:
        return (
            labels.filter(pl.col("label").is_in(["fe", "s1"]))
            .join(rows.select(pl.col("tick").cast(pl.Int32), "steamid", "team_num"), on="tick")
            .filter(pl.col("team_num").is_in([2, 3]) & (pl.col("steamid") != 0))
            .with_columns(
                side=pl.col("team_num").cast(pl.Int32).replace_strict(N.TEAM_NUM_SIDE, return_dtype=pl.String),
                pref=pl.when(pl.col("label") == "fe").then(0).otherwise(1),
            )
            .sort("round_num", "steamid", "pref")
            .unique(["round_num", "steamid"], keep="first")
            .select("round_num", pl.col("steamid").cast(pl.UInt64), "side")
        )

    side_rows = sides_of(samples)
    teams, ct_team = N.team_assignment(side_rows)

    # FACEIT's removals after the match ended are not deaths either (D-152)
    kills_r = mark_match_end_deaths(N.mark_server_slays(N.assign_round(a.tables["kills"], raw_rounds)), raw_rounds)
    counted_kills = kills_r.filter(~pl.col("server_slay"))
    bomb_r = N.assign_round(a.tables["bomb"], raw_rounds)
    items_r = N.assign_round(a.tables["item_events"], raw_rounds)
    rounds = N.build_rounds(raw_rounds, ct_team, counted_kills, bomb_r, max_rounds)
    # each step's time is its pass's own time (in a worker it overlaps the others; "wall" is the whole parse)
    spend, t_spend = spend_job.result()
    pickups, t_pickups = pickups_job.result()
    timings["purchases"] = t_spend + t_pickups
    purchases = N.reconstruct_purchases(spend, pickups, raw_rounds, prices)
    econ_rounds = N.build_player_rounds(raw_rounds, samples, teams, counted_kills, purchases, prices)

    ticks, timings["full_ticks"] = ticks_job.result()
    inventory, t_inventory = inventory_job.result()
    flags, t_flags = flags_job.result()
    timings["inventory"] = t_inventory + t_flags
    inputs, timings["inputs"] = inputs_job.result()
    coverage = N.input_coverage(ticks, inputs, raw_rounds)
    player_rounds = econ_rounds.join(coverage, on=["round_num", "steamid"], how="left")

    history, timings["input_history"] = history_job.result() if history_job else (pl.DataFrame(), 0.0)

    team_rounds = N.build_team_rounds(player_rounds, rounds)
    ruleset = resolve_economy_rules(rules, a.convars)
    checks = N.economy_checks(rounds, player_rounds, counted_kills, bomb_r, ruleset.rules, max_rounds)
    transfers = (
        items_r.filter(pl.col("action").is_in(["pickup", "drop"]))
        .sort("tick")
        .with_columns(seq=pl.int_range(pl.len()).cast(pl.Int32))
        .select(
            "seq",
            "round_num",
            pl.col("tick").cast(pl.Int32),
            "action",
            pl.col("steamid").cast(pl.UInt64),
            "item",
            pl.col("original_owner_steamid").cast(pl.UInt64).alias("original_owner"),
            pl.col("near_buy_zone").cast(pl.Boolean),
        )
    )

    names = a.tables["players"].select(pl.col("steamid").cast(pl.UInt64), "name", "team_clan_name")
    mp = (
        player_rounds.group_by("steamid")
        .agg(
            team_key=pl.col("team_key").mode().first(),
            rounds_played=pl.len().cast(pl.Int32),
            first_round=pl.col("round_num").min(),
            last_round=pl.col("round_num").max(),
            input_coverage=pl.col("input_coverage").mean(),
        )
        .join(names, on="steamid", how="left")
        .rename({"team_clan_name": "team_name"})
        .select(
            "steamid", "team_key", "name", "team_name", "rounds_played", "first_round", "last_round", "input_coverage"
        )
        .sort("team_key", "steamid")
    )
    tn = _team_names(mp)
    match_teams = pl.DataFrame(
        {"team_key": ["A", "B"], "team_name": [tn["A"], tn["B"]], "start_side": ["CT", "T"]},
        schema={"team_key": pl.String, "team_name": pl.String, "start_side": pl.String},
    )

    # Coaches stay part of the fingerprint: they were counted before D-094, and match ids must not change.
    fp = N.fingerprint(map_name, sides_of(everyone)["steamid"].to_list(), rounds, max_rounds)
    match_id = N.match_id_from_fingerprint(fp)

    def with_round(df: pl.DataFrame, col: str = "tick") -> pl.DataFrame:
        return N.assign_round(df, raw_rounds, col) if df.height and col in df.columns else df

    artifacts = {
        "kills": kills_r,
        "damages": with_round(a.tables["damages"]),
        "grenades": with_round(a.tables["grenades"]),
        "smokes": with_round(a.tables["smokes"], "start_tick"),
        "fires": with_round(a.tables["fires"], "start_tick"),
        "blinds": with_round(a.tables["blinds"]),
        "shots": with_round(a.tables["shots"]),
        "bomb": bomb_r,
        "item_events": items_r,
        "positions": with_round(a.snapshots),
        "ticks": with_round(ticks),
        # changes only, so no round number: what a player carries at a tick is the last change at or before it
        "inventory": inventory,
        "kill_flags": flags,
        "inputs": with_round(inputs),
        "input_history": with_round(history),
        "awpy_stats": a.tables["stats"],
        "awpy_round_economy": a.tables["round_economy"],
    }
    try:
        duration = float(a.header.get("playback_time")) if a.header.get("playback_time") else None
    except TypeError, ValueError:
        duration = None
    timings["wall"] = time.monotonic() - t_start
    return ParsedMatch(
        fingerprint=fp,
        match_id=match_id,
        map_name=map_name,
        header=a.header,
        convars=a.convars,
        tick_rate=a.tick_rate,
        duration_seconds=duration,
        max_rounds=max_rounds,
        rounds=rounds,
        player_rounds=player_rounds,
        team_rounds=team_rounds,
        purchases=purchases,
        item_transfers=transfers,
        economy_checks=checks,
        ruleset=ruleset,
        match_players=mp,
        match_teams=match_teams,
        artifacts=artifacts,
        parser_versions={"awpy": a.version, "demoparser2": demoparser2_adapter.demoparser2_version()},
        restores=rec.restores,
        timings=timings,
    )
