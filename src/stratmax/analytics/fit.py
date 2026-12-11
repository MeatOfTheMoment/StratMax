"""Team fit (Phase 7b): pure parts of the fit report. Labels are provisional and always come with their evidence."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import polars as pl

KEYS = ["match_id", "round_num"]
CANT_SHOW = [
    "communication: calls, clarity and how much they talk",
    "attitude, reliability and how they take feedback",
    "how quickly they learn your setups and protocols",
    "availability and commitment",
]
ROLE_MEANING = {
    "entry": "takes many of the round's first duels",
    "second": "often gets the trade kill",
    "support": "rarely takes the first duel and uses a lot of flashes",
    "awp": "often plays with the AWP",
    "lurker": "spends much of the T side away from teammates",
    "anchor": "sets up in the same area in most CT rounds",
    "rotator": "sets up in many different areas on CT",
}


def role_evidence(
    facts: pl.DataFrame, primaries: pl.DataFrame, alone: pl.DataFrame, setups: pl.DataFrame, flashes: pl.DataFrame
) -> list[dict[str, Any]]:
    """One row per player and side with the numbers the role labels rest on.

    facts: player-round facts. primaries: match_id, round_num, steamid, primary. alone: match_id, round_num, steamid,
    alone (share of the player's live samples with no teammate near). setups: match_id, round_num, steamid, area (only
    maps with named areas). flashes: match_id, round_num, steamid, thrown. The setup area is judged per map and then
    put together, so playing several maps doesn't look like rotating."""
    base = facts.select(
        *KEYS, "map_name", "steamid", "side", "opening_kill", "opening_death", "trade_kills", "flash_assists"
    )
    for part, col in ((primaries, "primary"), (alone, "alone"), (setups, "area"), (flashes, "thrown")):
        if part.height:
            base = base.join(part.select(*KEYS, "steamid", col), on=[*KEYS, "steamid"], how="left")
        else:
            base = base.with_columns(pl.lit(None).alias(col))
    out = []
    for (sid, side), g in base.group_by(["steamid", "side"], maintain_order=True):
        n = g.height
        areas = (
            g.filter(pl.col("area").is_not_null())
            .group_by("map_name", "area")
            .len()
            .sort("len", "area", descending=[True, False])
            .unique("map_name", keep="first", maintain_order=True)
        )
        known = g["area"].drop_nulls().len()
        in_top = int(areas["len"].sum()) if areas.height else 0
        tops = ", ".join(f"{x} on {m}" for m, x in areas.select("map_name", "area").iter_rows())
        al = g["alone"].drop_nulls()
        out.append(
            {
                "steamid": int(sid),
                "side": side,
                "rounds": n,
                "opening_share": float((g["opening_kill"] + g["opening_death"]).sum()) / n,
                "trade_kills_per_round": float(g["trade_kills"].sum()) / n,
                "flashes_per_round": float(g["thrown"].fill_null(0).sum()) / n,
                "flash_assists_per_round": float(g["flash_assists"].sum()) / n,
                "awp_share": float((g["primary"] == "awp").fill_null(False).sum()) / n,
                "alone_share": float(al.mean()) if al.len() else None,
                "top_area": tops or None,
                "top_area_share": in_top / known if known else None,
                "setup_rounds": known,
            }
        )
    return out


def role_labels(e: dict[str, Any], cfg, min_rounds: int) -> list[dict[str, Any]]:
    """Every role this player's numbers point to on this side (there can be several or none), with the reason."""
    if e["rounds"] < min_rounds:
        return []
    out = []

    def add(role: str, why: str) -> None:
        out.append({"role": role, "because": why, "n": e["rounds"], "provisional": True})

    if e["opening_share"] >= cfg.entry_from:
        add("entry", f"in the first duel of {e['opening_share']:.0%} of rounds")
    if e["trade_kills_per_round"] >= cfg.second_trade_kills:
        add("second", f"{e['trade_kills_per_round']:.2f} trade kills per round")
    if e["opening_share"] < cfg.support_opening_below and e["flashes_per_round"] >= cfg.support_flashes:
        add("support", f"{e['flashes_per_round']:.1f} flashes per round, first duel in {e['opening_share']:.0%}")
    if e["awp_share"] >= cfg.awp_share:
        add("awp", f"AWP in {e['awp_share']:.0%} of rounds")
    if e["side"] == "T" and e["alone_share"] is not None and e["alone_share"] >= cfg.lurker_alone:
        add("lurker", f"no teammate near for {e['alone_share']:.0%} of the time")
    if e["side"] == "CT" and e["top_area_share"] is not None and e["setup_rounds"] >= min_rounds:
        if e["top_area_share"] >= cfg.anchor_area:
            add(
                "anchor",
                f"same setup area ({e['top_area']}) in {e['top_area_share']:.0%} of {e['setup_rounds']} rounds",
            )
        elif e["top_area_share"] < cfg.rotator_area:
            add("rotator", f"most common setup area only {e['top_area_share']:.0%} of {e['setup_rounds']} rounds")
    return out


def position_shares(setups: pl.DataFrame) -> pl.DataFrame:
    """Share of rounds per map, side, player and setup zone.

    setups: match_id, round_num, steamid, map_name, side, zone."""
    by = ["map_name", "side", "steamid"]
    g = setups.filter(pl.col("zone").is_not_null()).group_by([*by, "zone"]).agg(rounds=pl.len())
    return g.with_columns(of_rounds=pl.col("rounds").sum().over(by)).with_columns(
        share=pl.col("rounds") / pl.col("of_rounds")
    )


def overlap(shares: pl.DataFrame, a: int, b: int, map_name: str, side: str) -> dict[str, Any] | None:
    """How much two players' setup zones overlap on a map and side (0 = never the same, 1 = always)."""
    f = shares.filter((pl.col("map_name") == map_name) & (pl.col("side") == side))
    x, y = f.filter(pl.col("steamid") == a), f.filter(pl.col("steamid") == b)
    if x.height == 0 or y.height == 0:
        return None
    j = x.select("zone", "share").join(y.select("zone", other="share"), on="zone")
    both = j.with_columns(m=pl.min_horizontal("share", "other")).sort("m", "zone", descending=[True, False])
    return {
        "overlap": round(float(both["m"].sum()), 3) if both.height else 0.0,
        "n": int(x["of_rounds"][0]),
        "n_other": int(y["of_rounds"][0]),
        "shared_zones": [z for z, m in both.select("zone", "m").iter_rows() if m >= 0.1][:3],
    }


def open_zones(
    shares: pl.DataFrame,
    player: int,
    others: list[int],
    map_name: str,
    side: str,
    player_from: float,
    others_below: float,
) -> list[dict[str, Any]]:
    """Zones the player sets up in often and none of the others does."""
    f = shares.filter((pl.col("map_name") == map_name) & (pl.col("side") == side))
    mine = f.filter((pl.col("steamid") == player) & (pl.col("share") >= player_from))
    used = f.filter(pl.col("steamid").is_in(others)).group_by("zone").agg(top=pl.col("share").max())
    j = mine.join(used, on="zone", how="left").filter(pl.col("top").fill_null(0.0) < others_below)
    return [
        {"zone": z, "share": round(s, 3), "rounds": int(r)}
        for z, s, r in j.sort(["share", "zone"], descending=[True, False]).select("zone", "share", "rounds").iter_rows()
    ]


def alone_shares(
    positions: pl.DataFrame, player_rounds: pl.DataFrame, rounds: pl.DataFrame, near: float
) -> pl.DataFrame:
    """Per player-round: share of live samples (while some teammate was alive) with no living teammate within `near`."""
    if positions.height == 0:
        return pl.DataFrame()
    p = (
        positions.filter(pl.col("health") > 0)
        .join(rounds.select(*KEYS, "freeze_end_tick", "end_tick"), on=KEYS)
        .filter((pl.col("tick") >= pl.col("freeze_end_tick")) & (pl.col("tick") <= pl.col("end_tick")))
        .select(*KEYS, "tick", "steamid", "x", "y", "z")
        .join(player_rounds.select(*KEYS, "steamid", "team_key"), on=[*KEYS, "steamid"])
    )
    q = p.rename({"steamid": "mate", "x": "mx", "y": "my", "z": "mz"})
    d = (
        p.join(q, on=[*KEYS, "tick", "team_key"])
        .filter(pl.col("steamid") != pl.col("mate"))
        .with_columns(
            d2=(pl.col("x") - pl.col("mx")) ** 2 + (pl.col("y") - pl.col("my")) ** 2 + (pl.col("z") - pl.col("mz")) ** 2
        )
        .group_by(*KEYS, "tick", "steamid")
        .agg(pl.col("d2").min())
    )
    return d.group_by(*KEYS, "steamid").agg(alone=(pl.col("d2") > near**2).mean())


def level_mix(matches: list[dict[str, Any]], current: str | None, presets: dict[str, str]) -> list[dict[str, Any]]:
    """Rounds per competition level. Stats from different levels are never adjusted into each other: inside a division
    every kill is also a death, so a division's averages say nothing about how hard it is."""
    out: dict[str, dict[str, Any]] = {}
    for m in matches:
        if m["context"] == "benchmark":
            level = ", ".join(presets.get(p, p) for p in m.get("presets") or []) or "benchmark demos"
        elif m["context"] in ("with_us", "against_us") and m["match_type"] == "official":
            level = f"{current or 'your division'} (your team's official matches, assumed level)"
        else:
            level = f"unknown level ({m['match_type'] or 'unknown'})"
        e = out.setdefault(level, {"level": level, "matches": 0, "rounds": 0})
        e["matches"] += 1
        e["rounds"] += m["rounds"]
    return sorted(out.values(), key=lambda e: -e["rounds"])


def consistency(per_match: pl.DataFrame) -> dict[str, Any]:
    """Spread of a per-match value (SM rating) over matches with enough rounds."""
    v = per_match["sm_rating"].drop_nulls()
    if v.len() == 0:
        return {"matches": 0}
    return {
        "matches": v.len(),
        "median": round(float(v.median()), 2),
        "lowest": round(float(v.min()), 2),
        "highest": round(float(v.max()), 2),
        "spread": round(float(v.max() - v.min()), 2),
    }


def compare_rows(rows: dict[int, dict[str, Any]], player: int, others: list[int], keys: list[str]) -> dict[str, Any]:
    """Per KPI: the player's value, the others' lowest, median and highest."""
    out = {}
    for k in keys:
        mine = rows.get(player, {}).get(k)
        vals = sorted(rows[o][k] for o in others if o in rows and rows[o].get(k) is not None)
        mid = None
        if vals:
            h = len(vals) // 2
            mid = vals[h] if len(vals) % 2 else (vals[h - 1] + vals[h]) / 2
        out[k] = {
            "player": None if mine is None else round(float(mine), 2),
            "lineup_low": round(float(vals[0]), 2) if vals else None,
            "lineup_median": None if mid is None else round(float(mid), 2),
            "lineup_high": round(float(vals[-1]), 2) if vals else None,
            "players_compared": len(vals),
        }
    return out


def trial_plan(
    role: str | None,
    slot: str | None,
    maps: list[dict[str, Any]],
    conflicts: list[dict[str, Any]],
    labels: dict[str, list[str]],
    shared_rounds: int,
    enough: Callable[[int], bool],
    max_items: int = 8,
) -> list[str]:
    """Things to watch in scrims, from the biggest open questions."""
    plan = []
    if role:
        seen = {r for rs in labels.values() for r in rs}
        if role in ROLE_MEANING and role not in seen:
            plan.append(f"the demos don't show them as {role} ({ROLE_MEANING[role]}): play them there and review")
    if slot:
        plan.append(f"test the slot you have in mind: {slot}")
    thin = [f"{m['map']} ({m['rounds']} rounds seen)" for m in maps if not enough(m["rounds"])]
    if thin:
        plan.append("scrim both sides on the maps hardly seen, most important first: " + ", ".join(thin))
    for c in sorted(conflicts, key=lambda c: (-c["overlap"], c["map"], c["side"], str(c["with"])))[:3]:  # all in report
        plan.append(
            f"{c['map']} {c['side']}: sets up in the same places as {c['with']} (overlap {c['overlap']:.0%}, "
            f"n={c['n']}): agree who plays where, then check if both still work"
        )
    if not enough(shared_rounds):
        plan.append("few or no rounds together with your players: watch trading, spacing and flashes for each other")
    comms = "comms and feedback can only be judged in a trial: agree beforehand what you want to hear"
    return [*plan[: max_items - 1], comms]


def outside_lineup(part: dict[str, Any], words: dict[str, str], confidence: str, n: int) -> list[str]:
    """Sentences for the values that lie outside everything the lineup shows (at least 3 players compared)."""
    if confidence == "insufficient":
        return []
    out = []
    for k, text in words.items():
        v = part.get(k)
        if not v or v["player"] is None or v["lineup_low"] is None or v["players_compared"] < 3:
            continue
        if v["player"] > v["lineup_high"] or v["player"] < v["lineup_low"]:
            how = "higher" if v["player"] > v["lineup_high"] else "lower"
            out.append(
                f"{text}: {v['player']:g}, {how} than all {v['players_compared']} others "
                f"({v['lineup_low']:g} to {v['lineup_high']:g}; n={n}, {confidence})"
            )
    return out
