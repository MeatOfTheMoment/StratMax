"""demoparser2 adapter: full-tick player state, button masks, user commands and economy samples.

Field names checked against the installed demoparser2 0.42.2 (see docs/DECISIONS.md D-006, D-019).
"""

from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path

import polars as pl

STATE_FIELDS = [
    "X",
    "Y",
    "Z",
    "velocity_X",
    "velocity_Y",
    "velocity_Z",
    "pitch",
    "yaw",
    "is_airborne",
    "ducked",
    "is_walking",
    "health",
    "armor_value",
    "active_weapon_name",
    "last_place_name",
    "is_alive",
    "team_num",
    "balance",
]
# Server-side button state (m_nButtonDownMaskPrev), one bool each; packed into one bitmask column.
BUTTON_FIELDS = [
    "FORWARD",
    "BACK",
    "LEFT",
    "RIGHT",
    "FIRE",
    "RIGHTCLICK",
    "RELOAD",
    "INSPECT",
    "USE",
    "ZOOM",
    "SCOREBOARD",
    "WALK",
]
INPUT_FIELDS = [
    "usercmd_buttonstate_1",
    "usercmd_buttonstate_2",
    "usercmd_buttonstate_3",
    "usercmd_forward_move",
    "usercmd_left_move",
    "usercmd_viewangle_x",
    "usercmd_viewangle_y",
    "usercmd_mouse_dx",
    "usercmd_mouse_dy",
    "usercmd_weapon_select",
]
# The team a coach stands with (2/3); 0 for players (D-094).
COACH_FIELD = "CCSPlayerController.m_iCoachingTeam"
ECON_FIELDS = [
    COACH_FIELD,
    "balance",
    "start_balance",
    "cash_spent_this_round",
    "current_equip_value",
    "round_start_equip_value",
    "armor_value",
    "has_helmet",
    "has_defuser",
    "team_num",
    "is_alive",
    "inventory_as_ids",
]

FLOAT32 = ["X", "Y", "Z", "velocity_X", "velocity_Y", "velocity_Z", "pitch", "yaw"]


def demoparser2_version() -> str:
    return version("demoparser2")


def _parser(path: Path):
    from demoparser2 import DemoParser

    return DemoParser(str(path))


def _to_polars(pdf) -> pl.DataFrame:
    df = pl.from_pandas(pdf)
    if "steamid" in df.columns:
        df = df.with_columns(pl.col("steamid").cast(pl.UInt64))
    if "tick" in df.columns:
        df = df.with_columns(pl.col("tick").cast(pl.Int32))
    return df


def full_ticks(path: Path) -> pl.DataFrame:
    """Every tick, every player: state plus a `buttons` bitmask (bit i = BUTTON_FIELDS[i])."""
    df = _to_polars(_parser(path).parse_ticks(STATE_FIELDS + BUTTON_FIELDS))
    mask = pl.lit(0, dtype=pl.Int16)
    for i, b in enumerate(BUTTON_FIELDS):
        if b in df.columns:
            mask = mask | (pl.col(b).fill_null(False).cast(pl.Int16) * (1 << i))
    df = df.with_columns(buttons=mask).drop([b for b in BUTTON_FIELDS if b in df.columns])
    casts = [pl.col(c).cast(pl.Float32) for c in FLOAT32 if c in df.columns]
    casts += [pl.col(c).cast(pl.Int16) for c in ("health", "armor_value") if c in df.columns]
    casts += [pl.col(c).cast(pl.Int8) for c in ("team_num",) if c in df.columns]
    casts += [pl.col(c).cast(pl.Int32) for c in ("balance",) if c in df.columns]
    df = df.with_columns(casts)
    return df.drop([c for c in ("name",) if c in df.columns]).sort("tick", "steamid")


def inputs(path: Path) -> pl.DataFrame:
    """User-command inputs per tick; rows where the demo has no user command for that player are dropped."""
    df = _to_polars(_parser(path).parse_ticks(INPUT_FIELDS))
    present = [c for c in INPUT_FIELDS if c in df.columns]
    df = df.filter(pl.any_horizontal([pl.col(c).is_not_null() for c in present]))
    casts = [
        pl.col(c).cast(pl.Float32)
        for c in present
        if c not in ("usercmd_buttonstate_1", "usercmd_buttonstate_2", "usercmd_buttonstate_3", "usercmd_weapon_select")
    ]
    casts += [
        pl.col(c).cast(pl.Int64)
        for c in ("usercmd_buttonstate_1", "usercmd_buttonstate_2", "usercmd_buttonstate_3")
        if c in present
    ]
    return df.with_columns(casts).drop([c for c in ("name",) if c in df.columns]).sort("tick", "steamid")


def input_history(path: Path, ticks: Sequence[int]) -> pl.DataFrame:
    if not ticks:
        return pl.DataFrame()
    df = _to_polars(_parser(path).parse_ticks(["usercmd_input_history"], ticks=list(ticks)))
    df = df.filter(pl.col("usercmd_input_history").is_not_null() & (pl.col("usercmd_input_history").list.len() > 0))
    return df.drop([c for c in ("name",) if c in df.columns]).sort("tick", "steamid")


def _event(p, name: str, **kwargs) -> pl.DataFrame:
    """parse_event returns an empty list (not a DataFrame) when the demo has no such event."""
    res = p.parse_event(name, **kwargs)
    return pl.from_pandas(res) if hasattr(res, "columns") else pl.DataFrame()


def round_events(path: Path) -> pl.DataFrame:
    """Round lifecycle events in tick order: round_prestart, round_freeze_end, round_end (with winner, reason and
    the round counter after the round), round_officially_ended. Used to detect backup restores (D-026)."""
    p = _parser(path)
    frames = []
    # Round-start markers differ between demos (the BLAST Dust II demo has no round_prestart, but cs_pre_restart
    # fires at every round start and at a backup restore), so all of them are collected.
    for name in (
        "begin_new_match",
        "round_prestart",
        "cs_pre_restart",
        "round_poststart",
        "round_freeze_end",
        "round_officially_ended",
    ):
        df = _event(p, name)
        if df.height and "tick" in df.columns:
            frames.append(df.select(pl.col("tick").cast(pl.Int32)).with_columns(event=pl.lit(name)))
    # round_end is not always in list_game_events(), but demoparser2 still returns it (checked on the test demos).
    df = _event(p, "round_end", other=["total_rounds_played"])
    if df.height and "total_rounds_played" in df.columns:
        frames.append(
            df.select(
                pl.col("tick").cast(pl.Int32),
                pl.col("winner").cast(pl.String) if "winner" in df.columns else pl.lit(None, pl.String).alias("winner"),
                pl.col("reason").cast(pl.String) if "reason" in df.columns else pl.lit(None, pl.String).alias("reason"),
                pl.col("total_rounds_played").cast(pl.Int32),
            ).with_columns(event=pl.lit("round_end"))
        )
    if not frames:
        return pl.DataFrame(
            schema={
                "tick": pl.Int32,
                "event": pl.String,
                "winner": pl.String,
                "reason": pl.String,
                "total_rounds_played": pl.Int32,
            }
        )
    return pl.concat(frames, how="diagonal_relaxed").sort("tick")


def spend_changes(path: Path) -> pl.DataFrame:
    """Ticks where a player's `cash_spent_this_round` changes: purchases (+), refunds and round resets (-)."""
    df = _to_polars(_parser(path).parse_ticks(["cash_spent_this_round"]))
    df = df.sort("steamid", "tick").with_columns(
        delta=pl.col("cash_spent_this_round").diff().over("steamid").cast(pl.Int32)
    )
    return df.filter(pl.col("delta").fill_null(0) != 0).select(
        "tick", "steamid", pl.col("cash_spent_this_round").cast(pl.Int32).alias("spent_after"), "delta"
    )


def item_pickups(path: Path) -> pl.DataFrame:
    """The game's `item_pickup` event. It also fires for purchases (including armor, helmet and kit)."""
    df = _event(_parser(path), "item_pickup")
    if df.height == 0:
        return pl.DataFrame(schema={"tick": pl.Int32, "steamid": pl.UInt64, "item": pl.String, "defindex": pl.Int32})
    return df.filter(pl.col("user_steamid").is_not_null()).select(
        pl.col("tick").cast(pl.Int32),
        pl.col("user_steamid").cast(pl.UInt64).alias("steamid"),
        pl.col("item").cast(pl.String),
        pl.col("defindex").cast(pl.Int32),
    )


# What a player carries (D-103). `inventory` lists each grenade once per grenade held (two flashes: twice) and the
# knife and bomb too; names are the game's display names ("AK-47", "Flashbang", "C4 Explosive"). Checked on 0.42.2.
INVENTORY_FIELDS = ["inventory", "has_helmet", "has_defuser"]


def inventory_changes(path: Path) -> pl.DataFrame:
    """One row per player each time their inventory, helmet or kit changes (about 2,500 rows per match)."""
    df = _to_polars(_parser(path).parse_ticks(INVENTORY_FIELDS))
    return keep_changes(df)


def keep_changes(df: pl.DataFrame) -> pl.DataFrame:
    df = df.select(
        "tick",
        "steamid",
        pl.col("inventory").cast(pl.List(pl.String)).fill_null([]).alias("items"),
        pl.col("has_helmet").fill_null(False).cast(pl.Boolean).alias("helmet"),
        pl.col("has_defuser").fill_null(False).cast(pl.Boolean).alias("kit"),
    ).sort("steamid", "tick")
    sig = pl.col("items").list.join("|") + pl.col("helmet").cast(pl.String) + pl.col("kit").cast(pl.String)
    df = df.with_columns(_sig=sig)
    first = pl.col("steamid") != pl.col("steamid").shift(1)
    changed = first.fill_null(True) | (pl.col("_sig") != pl.col("_sig").shift(1)).fill_null(True)
    return df.filter(changed).drop("_sig").sort("tick", "steamid")


def kill_flags(path: Path) -> pl.DataFrame:
    """The kill-feed flags awpy leaves out, from the game's own player_death event: was the attacker blind or in the
    air. Keyed by tick and victim (D-103)."""
    df = _event(_parser(path), "player_death")
    schema = {
        "tick": pl.Int32,
        "victim_steamid": pl.UInt64,
        "attacker_blind": pl.Boolean,
        "attacker_in_air": pl.Boolean,
    }
    if df.height == 0 or "user_steamid" not in df.columns:
        return pl.DataFrame(schema=schema)
    return df.select(
        pl.col("tick").cast(pl.Int32),
        pl.col("user_steamid").cast(pl.UInt64, strict=False).alias("victim_steamid"),
        pl.col("attackerblind").fill_null(False).cast(pl.Boolean).alias("attacker_blind")
        if "attackerblind" in df.columns
        else pl.lit(False).alias("attacker_blind"),
        pl.col("attackerinair").fill_null(False).cast(pl.Boolean).alias("attacker_in_air")
        if "attackerinair" in df.columns
        else pl.lit(False).alias("attacker_in_air"),
    ).filter(pl.col("victim_steamid").is_not_null())


def sample(path: Path, fields: Sequence[str], ticks: Sequence[int]) -> pl.DataFrame:
    df = _to_polars(_parser(path).parse_ticks(list(fields), ticks=sorted(set(int(t) for t in ticks))))
    if COACH_FIELD in df.columns:
        df = df.rename({COACH_FIELD: "coaching_team"}).with_columns(pl.col("coaching_team").cast(pl.Int32))
    if "team_num" in df.columns:
        df = df.with_columns(pl.col("team_num").cast(pl.Int8))
    for c in (
        "balance",
        "start_balance",
        "cash_spent_this_round",
        "current_equip_value",
        "round_start_equip_value",
        "armor_value",
    ):
        if c in df.columns:
            df = df.with_columns(pl.col(c).cast(pl.Int32))
    return df
