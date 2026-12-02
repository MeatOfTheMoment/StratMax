"""Duels and their context (Phase 4a, D-070).

A duel is an exchange of gun or knife damage between two enemies in one round: it starts at the first hit between
them and goes on while they keep hitting each other with no more than `gap_s` seconds between hits (3 s). It ends
with a kill by one of them (won / lost), with one of them killed by someone else ("other"), or without a kill
("disengaged"). Utility damage (HE, fire) and world damage don't start duels.

Context for each side of a duel, read at the duel's start tick (or the player's first shot):
- exposure: how many alive enemies had a clear line of sight to the player (static map geometry; active smokes are
  treated as spheres that block the line);
- trade support: alive teammates within `trade_range` units who had line of sight to the opponent or to the duel spot
  (where the player stood);
- alone: no teammate within `alone_range` units;
- utility: player blinded, opponent blinded by the player's team, a smoke between them, standing in fire;
- speed at the first shot (units/s), crosshair angle (degrees between where the player looked and the opponent at the
  first moment they could see each other, at most 2 s before the first hit), weapon and distance, health and armor.
These are contributing factors with sample sizes, never proven causes. Pure functions; line of sight is passed in.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import polars as pl

KEYS = ["match_id", "round_num"]
UTILITY_WEAPONS = {"hegrenade", "inferno", "molotov", "incgrenade", "incendiary", "smokegrenade", "flashbang", "decoy"}
EYE_STANDING, EYE_DUCKED, CHEST = 64.0, 46.0, 48.0
SMOKE_RADIUS = 144.0
FIRE_RADIUS = 150.0
VERSION = 7  # bump when definitions change: cached duel tables are rebuilt (7: teammates_alive)


@dataclass(frozen=True)
class DuelSettings:
    gap_s: float = 3.0
    trade_range: float = 1200.0
    alone_range: float = 800.0
    lookback_s: float = 2.0
    lookback_step_ticks: int = 4


def build_duels(damages: pl.DataFrame, kills: pl.DataFrame, tick_rate: float, gap_s: float = 3.0) -> pl.DataFrame:
    """One row per duel: match_id, round_num, duel_id, p1 (first to hit), p2, start_tick, end_tick, winner (steamid or
    null), outcome (kill / other / disengaged), weapons, damage each way.

    damages/kills: one match, enemy events with attacker_steamid, victim_steamid, attacker_side, victim_side, tick,
    weapon, dmg_health (damages). Kills need server slays removed already.
    """
    gap = round(gap_s * tick_rate)
    d = damages.filter(
        pl.col("attacker_steamid").is_not_null()
        & pl.col("victim_steamid").is_not_null()
        & (pl.col("attacker_side") != pl.col("victim_side"))
        & ~pl.col("weapon").is_in(list(UTILITY_WEAPONS))
        & (pl.col("weapon") != "world")
    ).sort("tick")
    rows: list[tuple] = []
    open_: dict[tuple, dict] = {}
    deaths: dict[tuple, list] = {}
    for mid, rn, tick, a, v in kills.select(*KEYS, "tick", "attacker_steamid", "victim_steamid").iter_rows():
        if v is None:  # a kill without a recorded victim (seen on a BLAST/HLTV demo) can't end a duel
            continue
        deaths.setdefault((mid, rn), []).append((int(tick), None if a is None else int(a), int(v)))

    def close(key: tuple, duel: dict) -> None:
        mid, rn, pa, pb = key
        winner, outcome = None, "disengaged"
        for kt, ka, kv in deaths.get((mid, rn), []):
            if kv not in (pa, pb) or kt < duel["start"]:
                continue
            if ka in (pa, pb) and ka != kv and kt <= duel["end"] + 1:
                winner, outcome = ka, "kill"
                duel["end"] = kt
                break
            if kt <= duel["end"] + gap and not (ka in (pa, pb) and ka != kv):
                outcome = "other"  # one of them was killed by someone else before the duel could go on
                break
        rows.append(
            (
                mid,
                rn,
                duel["start"],
                duel["end"],
                duel["p1"],
                pb if duel["p1"] == pa else pa,
                winner,
                outcome,
                duel["dmg"].get(pa, 0),
                duel["dmg"].get(pb, 0),
                pa,
                pb,
                duel["weapon"].get(pa),
                duel["weapon"].get(pb),
            )
        )

    for mid, rn, tick, a, v, w, dmg in d.select(
        *KEYS, "tick", "attacker_steamid", "victim_steamid", "weapon", "dmg_health"
    ).iter_rows():
        a, v, tick = int(a), int(v), int(tick)
        pa, pb = sorted((a, v))
        key = (mid, rn, pa, pb)
        cur = open_.get(key)
        if cur is not None and tick - cur["end"] > gap:
            close(key, cur)
            cur = None
        if cur is None:
            cur = {"start": tick, "end": tick, "p1": a, "dmg": {}, "weapon": {}}
            open_[key] = cur
        cur["end"] = tick
        cur["dmg"][a] = cur["dmg"].get(a, 0) + int(dmg or 0)
        cur["weapon"].setdefault(a, w)
    for key, cur in open_.items():
        close(key, cur)
    out = pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "start_tick": pl.Int64,
            "end_tick": pl.Int64,
            "p1": pl.UInt64,
            "p2": pl.UInt64,
            "winner": pl.UInt64,
            "outcome": pl.String,
            "_dmg_a": pl.Int64,
            "_dmg_b": pl.Int64,
            "_pa": pl.UInt64,
            "_pb": pl.UInt64,
            "_w_a": pl.String,
            "_w_b": pl.String,
        },
        orient="row",
    ).sort("match_id", "round_num", "start_tick")
    return out.with_row_index("duel_id")


def sides(duels: pl.DataFrame) -> pl.DataFrame:
    """Two rows per duel, one per player: steamid, opponent, result (won / lost / other / disengaged), damage dealt and
    taken in the duel, the player's weapon and whether they hit first."""
    a = duels.select(
        "duel_id",
        *KEYS,
        "start_tick",
        "end_tick",
        "outcome",
        "winner",
        steamid="_pa",
        opponent="_pb",
        dmg_dealt="_dmg_a",
        dmg_taken="_dmg_b",
        weapon="_w_a",
        hit_first=pl.col("p1") == pl.col("_pa"),
    )
    b = duels.select(
        "duel_id",
        *KEYS,
        "start_tick",
        "end_tick",
        "outcome",
        "winner",
        steamid="_pb",
        opponent="_pa",
        dmg_dealt="_dmg_b",
        dmg_taken="_dmg_a",
        weapon="_w_b",
        hit_first=pl.col("p1") == pl.col("_pb"),
    )
    both = pl.concat([a, b])
    return both.with_columns(
        result=pl.when(pl.col("outcome") == "kill")
        .then(pl.when(pl.col("winner") == pl.col("steamid")).then(pl.lit("won")).otherwise(pl.lit("lost")))
        .otherwise(pl.col("outcome"))
    ).drop("winner")


# --- geometry helpers ------------------------------------------------------------------------------------------------


def eye(x: np.ndarray, y: np.ndarray, z: np.ndarray, ducked: np.ndarray) -> np.ndarray:
    return np.column_stack([x, y, z + np.where(ducked, EYE_DUCKED, EYE_STANDING)])


def segment_hits_spheres(a: np.ndarray, b: np.ndarray, centers: np.ndarray, radius: float) -> bool:
    """Does the segment a→b pass within `radius` of any center? (smokes as spheres)"""
    if len(centers) == 0:
        return False
    ab = b - a
    denom = float(ab @ ab) or 1e-9
    t = np.clip(((centers - a) @ ab) / denom, 0.0, 1.0)
    closest = a + np.outer(t, ab)
    return bool((np.linalg.norm(centers - closest, axis=1) <= radius).any())


def view_angle(pitch: float, yaw: float, src: np.ndarray, dst: np.ndarray) -> float | None:
    """Degrees between where a player looks (CS2 pitch/yaw) and the direction to `dst`."""
    if pitch is None or yaw is None:
        return None
    p, y = np.radians(pitch), np.radians(yaw)
    look = np.array([np.cos(p) * np.cos(y), np.cos(p) * np.sin(y), -np.sin(p)])
    to = dst - src
    n = np.linalg.norm(to)
    if n == 0:
        return None
    c = float(np.clip(look @ (to / n), -1.0, 1.0))
    return float(np.degrees(np.arccos(c)))


Visible = Callable[[np.ndarray, np.ndarray], np.ndarray]  # (N,3) starts, (N,3) ends -> bool[N]


TICK_COLS = (
    "tick",
    "steamid",
    "X",
    "Y",
    "Z",
    "pitch",
    "yaw",
    "health",
    "armor_value",
    "velocity_X",
    "velocity_Y",
    "ducked",
    "is_alive",
    "last_place_name",
    "active_weapon_name",
)


def needed_ticks(
    sd: pl.DataFrame, shots: pl.DataFrame, tick_rate: float, cfg: DuelSettings = DuelSettings()
) -> list[int]:
    """The ticks `context` reads (start ticks, the lookback before them, first shots), to load only those."""
    look = int(cfg.lookback_s * tick_rate)
    need: set[int] = set()
    for s in sd["start_tick"].unique().to_list():
        s = int(s)
        need.update(range(s - look - int(tick_rate) - 10, s + 10))  # +1 s before first sight for peek style
    if shots.height:
        need.update(int(x) + d for x in shots["tick"].to_list() for d in (-1, 0, 1))
    return sorted(need)


def context(
    sd: pl.DataFrame,
    ticks: pl.DataFrame,
    teams: pl.DataFrame,
    shots: pl.DataFrame,
    blinds: pl.DataFrame,
    smokes: pl.DataFrame,
    fires: pl.DataFrame,
    visible: Visible | None,
    tick_rate: float,
    cfg: DuelSettings = DuelSettings(),
) -> pl.DataFrame:
    """Add context columns to duel sides (one match).

    ticks: TICK_COLS (only the ticks from `needed_ticks` are needed)
    teams: round_num, steamid, team_key (who is on which team in each round)
    """
    cols = list(TICK_COLS)
    at: dict[int, dict[int, tuple]] = {}
    for row in ticks.select(cols).iter_rows():
        at.setdefault(int(row[0]), {})[int(row[1])] = row
    ix = {c: i for i, c in enumerate(cols)}
    team_of = {(int(r), int(s)): k for r, s, k in teams.select("round_num", "steamid", "team_key").iter_rows()}
    first_shot: dict[int, list[int]] = {}
    if shots.height:
        for s, tk in shots.select("steamid", "tick").sort("tick").iter_rows():
            first_shot.setdefault(int(s), []).append(int(tk))
    smoke_rows = smokes.select("start_tick", "end_tick", "x", "y", "z").rows() if smokes.height else []
    fire_rows = fires.select("start_tick", "end_tick", "x", "y", "z").rows() if fires.height else []
    blind_rows = blinds.select("tick", "duration", "attacker_steamid", "victim_steamid").rows() if blinds.height else []
    look_n = max(int(cfg.lookback_s * tick_rate) // cfg.lookback_step_ticks, 1)

    def state(tick: int) -> dict[int, tuple] | None:
        for dt in (0, -1, 1, -2, 2, -4, 4, -8, 8):
            g = at.get(tick + dt)
            if g:
                return g
        return None

    def pos(row: tuple) -> np.ndarray:
        return np.array([row[ix["X"]], row[ix["Y"]], row[ix["Z"]]], dtype=float)

    def eye_of(row: tuple) -> np.ndarray:
        return pos(row) + np.array([0.0, 0.0, EYE_DUCKED if row[ix["ducked"]] else EYE_STANDING])

    def clear(src: np.ndarray, dsts: np.ndarray, smokes_now: np.ndarray) -> np.ndarray:
        if visible is None or len(dsts) == 0:
            return np.zeros(len(dsts), dtype=bool)
        ok = np.asarray(visible(np.repeat(src[None, :], len(dsts), axis=0), dsts), dtype=bool)
        if len(smokes_now):
            ok &= np.array([not segment_hits_spheres(src, d, smokes_now, SMOKE_RADIUS) for d in dsts])
        return ok

    def smokes_at(tick: int) -> np.ndarray:
        return np.array([[x, y, z] for s0, s1, x, y, z in smoke_rows if s0 <= tick <= s1], dtype=float).reshape(-1, 3)

    out = []
    for r in sd.iter_rows(named=True):
        rn, me, opp, start = int(r["round_num"]), int(r["steamid"]), int(r["opponent"]), int(r["start_tick"])
        my_team = team_of.get((rn, me))
        rec: dict = {"duel_id": r["duel_id"], "steamid": me}
        g = state(start - 1)
        if g is None or my_team is None or me not in g or opp not in g:
            out.append(rec)
            continue
        mine, theirs = g[me], g[opp]
        my_pos, my_eye, op_eye = pos(mine), eye_of(mine), eye_of(theirs)
        sm = smokes_at(start)
        rec.update(
            health=int(mine[ix["health"]]),
            armor=int(mine[ix["armor_value"]]),
            distance=round(float(np.linalg.norm(my_eye - op_eye)), 0),
            x=float(mine[ix["X"]]),
            y=float(mine[ix["Y"]]),
            z=float(mine[ix["Z"]]),
            place=mine[ix["last_place_name"]],
            weapon_held=mine[ix["active_weapon_name"]],
        )
        alive = [row for s, row in g.items() if row[ix["is_alive"]] and s != me]
        mates = [row for row in alive if team_of.get((rn, int(row[ix["steamid"]]))) == my_team]
        foes = [row for row in alive if team_of.get((rn, int(row[ix["steamid"]]))) not in (None, my_team)]
        rec["alone"] = not any(np.linalg.norm(pos(m) - my_pos) <= cfg.alone_range for m in mates)
        rec["teammates_alive"] = len(mates)
        rec["smoke_between"] = segment_hits_spheres(my_eye, op_eye, sm, SMOKE_RADIUS)
        rec["in_fire"] = any(
            s0 <= start <= s1 and np.linalg.norm(np.array([x, y, z]) - my_pos) <= FIRE_RADIUS
            for s0, s1, x, y, z in fire_rows
        )
        rec["blinded"] = any(v == me and bt <= start <= bt + dur * tick_rate for bt, dur, _a, v in blind_rows)
        rec["opponent_blinded_by_team"] = any(
            v == opp and bt <= start <= bt + dur * tick_rate and team_of.get((rn, int(a or 0))) == my_team
            for bt, dur, a, v in blind_rows
        )
        if visible is not None:
            foe_eyes = np.array([eye_of(f) for f in foes]).reshape(-1, 3)
            rec["exposed_to"] = int(clear(my_eye, foe_eyes, sm).sum())
            near = [m for m in mates if np.linalg.norm(pos(m) - my_pos) <= cfg.trade_range]
            # a teammate who can see the opponent or the spot where the player stands (the duel spot) could trade
            spot = np.vstack([op_eye, my_eye])
            rec["trade_support"] = int(sum(bool(clear(eye_of(m), spot, sm).any()) for m in near))
        shots_me = [s for s in first_shot.get(me, []) if start - int(tick_rate) <= s <= int(r["end_tick"])]
        if shots_me:
            gs = state(shots_me[0])
            if gs and me in gs:
                rec["speed_at_first_shot"] = round(
                    float(np.hypot(gs[me][ix["velocity_X"]], gs[me][ix["velocity_Y"]])), 0
                )
        # crosshair angle at the earliest moment (within `lookback_s` before the first hit) they could see each other
        if visible is not None:
            for k in range(look_n, -1, -1):
                tk = start - k * cfg.lookback_step_ticks
                gk = state(tk)
                if not gk or me not in gk or opp not in gk:
                    continue
                me_e, op_e = eye_of(gk[me]), eye_of(gk[opp])
                if clear(me_e, op_e[None, :], smokes_at(tk))[0]:
                    target = pos(gk[opp]) + np.array([0.0, 0.0, CHEST])
                    ang = view_angle(gk[me][ix["pitch"]], gk[me][ix["yaw"]], me_e, target)
                    rec["seen_seconds_before_hit"] = round((start - tk) / tick_rate, 2)
                    rec["crosshair_angle"] = None if ang is None else round(ang, 1)
                    # peek style inputs: sideways speed (relative to the opponent) at first sight, and how often the
                    # sideways direction flipped in the second before (|speed| > 40 u/s)
                    to = op_e[:2] - me_e[:2]
                    norm = float(np.linalg.norm(to)) or 1.0
                    side_dir = np.array([-to[1], to[0]]) / norm

                    def lat(row: tuple, side_dir: np.ndarray = side_dir) -> float:
                        return float(np.dot([row[ix["velocity_X"]], row[ix["velocity_Y"]]], side_dir))

                    rec["lateral_speed"] = round(abs(lat(gk[me])), 0)
                    signs = []
                    for k2 in range(int(tick_rate) // cfg.lookback_step_ticks, -1, -1):
                        g2 = state(tk - k2 * cfg.lookback_step_ticks)
                        if g2 and me in g2:
                            v = lat(g2[me])
                            if abs(v) > 40:
                                signs.append(v > 0)
                    rec["direction_changes"] = sum(1 for p, q in pairwise(signs) if p != q)
                    break
        out.append(rec)
    ctx = pl.DataFrame(out, infer_schema_length=None) if out else pl.DataFrame()
    return sd.join(ctx, on=["duel_id", "steamid"], how="left") if ctx.height else sd


__all__ = ["TICK_COLS", "VERSION", "DuelSettings", "build_duels", "context", "needed_ticks", "sides", "view_angle"]
