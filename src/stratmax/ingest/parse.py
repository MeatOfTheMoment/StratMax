"""Parse one .dem into a ParsedMatch: every normalized table plus the Parquet artifacts (no storage I/O)."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl

from stratmax.ingest import normalize as N
from stratmax.ingest.parsers import awpy_adapter, demoparser2_adapter
from stratmax.settings import Settings
from stratmax.settings.gamedata import EconomyRules, PriceTable, ResolvedRules, resolve_economy_rules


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


def parse_demo(path: Path, settings: Settings, prices: PriceTable, rules: EconomyRules) -> ParsedMatch:
    timings: dict[str, float] = {}
    t0 = time.monotonic()
    a = awpy_adapter.parse(path, settings.ingest.snapshot_seconds)
    timings["awpy"] = time.monotonic() - t0
    t0 = time.monotonic()
    rec = N.reconcile_rounds(a.tables["rounds"], demoparser2_adapter.round_events(path))
    timings["rounds"] = time.monotonic() - t0
    raw_rounds = rec.rounds
    if raw_rounds.height == 0:
        raise awpy_adapter.DemoParseError("the demo has no completed rounds")
    map_name = str(a.header.get("map_name") or "unknown")
    max_rounds = int(a.convars.get("mp_maxrounds", "24") or 24)

    t0 = time.monotonic()
    labels = N.sample_ticks(raw_rounds)
    everyone = demoparser2_adapter.sample(path, demoparser2_adapter.ECON_FIELDS, labels["tick"].to_list())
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

    kills_r = N.mark_server_slays(N.assign_round(a.tables["kills"], raw_rounds))
    counted_kills = kills_r.filter(~pl.col("server_slay"))
    bomb_r = N.assign_round(a.tables["bomb"], raw_rounds)
    items_r = N.assign_round(a.tables["item_events"], raw_rounds)
    rounds = N.build_rounds(raw_rounds, ct_team, counted_kills, bomb_r, max_rounds)
    t0 = time.monotonic()
    spend = demoparser2_adapter.spend_changes(path)
    pickups = demoparser2_adapter.item_pickups(path)
    timings["purchases"] = time.monotonic() - t0
    purchases = N.reconstruct_purchases(spend, pickups, raw_rounds, prices)
    econ_rounds = N.build_player_rounds(raw_rounds, samples, teams, counted_kills, purchases, prices)

    t0 = time.monotonic()
    ticks = demoparser2_adapter.full_ticks(path)
    timings["full_ticks"] = time.monotonic() - t0
    t0 = time.monotonic()
    inventory = demoparser2_adapter.inventory_changes(path)
    flags = demoparser2_adapter.kill_flags(path)
    timings["inventory"] = time.monotonic() - t0
    t0 = time.monotonic()
    inputs = demoparser2_adapter.inputs(path)
    timings["inputs"] = time.monotonic() - t0
    coverage = N.input_coverage(ticks, inputs, raw_rounds)
    player_rounds = econ_rounds.join(coverage, on=["round_num", "steamid"], how="left")

    window = round(settings.ingest.input_history_window_seconds * a.tick_rate)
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
    t0 = time.monotonic()
    history = (
        demoparser2_adapter.input_history(path, N.history_window_ticks(event_ticks, window))
        if window
        else (pl.DataFrame())
    )
    timings["input_history"] = time.monotonic() - t0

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
