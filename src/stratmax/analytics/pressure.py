"""Pressure analytics (Phase 3b): how a player plays in tense situations compared with their other rounds.

Situations (per player-round unless said otherwise; D-058):
- after_2_losses / after_3plus_losses: the player's team lost exactly the previous 2 / at least the previous 3 rounds of
  the match in a row (streaks run across halftime, since they are about the team's mood, not its money);
- match_point_ours / match_point_theirs: one more round win ends the match for us / for them (regulation and overtime);
- after_failed_buy: the previous round of the same money period (regulation half or overtime half) was a failed buy:
  the team bought (force, half_buy or full_buy) and lost it (analytics.decisions.failed_buys, D-086);
- clutch: the player was the last one alive on their side against at least one opponent;
- after_teammate_death (duels, not rounds): the player's fights before vs after the first teammate died that round.

Everything is observed behaviour with sample sizes, never a cause. Functions are pure and take polars frames.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import polars as pl

KEYS = ["match_id", "round_num"]
ROUND_SITUATIONS = (
    "after_2_losses",
    "after_3plus_losses",
    "match_point_ours",
    "match_point_theirs",
    "after_failed_buy",
    "clutch",
)
MEANINGS = {
    "after_2_losses": "rounds right after the team lost exactly the 2 rounds before",
    "after_3plus_losses": "rounds right after the team lost 3 or more rounds in a row",
    "match_point_ours": "rounds where one more round win would win us the match",
    "match_point_theirs": "rounds where one more round win would win the match for the opponent",
    "after_failed_buy": "rounds after a lost full or force buy in the same half (simple definition until Phase 5)",
    "clutch": (
        "rounds where the player was the last one alive on their side (1vX); only the clutch result is reported, since "
        "clutch rounds are long, outnumbered rounds and do not compare fairly with other rounds"
    ),
    "after_teammate_death": (
        "the player's fights after the first teammate died that round, against fights before; fights after a death are "
        "often outnumbered, so a lower rate is normal; compare players with each other and with benchmarks"
    ),
}


def match_point_flags(own: int, opp: int, max_rounds: int, ot_max_rounds: int) -> tuple[bool, bool]:
    """(our match point, their match point) before a round with this score.

    Regulation: first to max_rounds/2 + 1. Overtime (both on max_rounds/2 or more): blocks of ot_max_rounds, each won
    with ot_max_rounds/2 + 1 of its rounds; a tie at the end of a block starts the next one.
    """
    half = max_rounds // 2
    if own < half or opp < half:
        need = half + 1
        return own == need - 1, opp == need - 1
    ot_half = max(ot_max_rounds // 2, 1)
    block = (min(own, opp) - half) // ot_half
    target = half + block * ot_half + ot_half + 1
    return own == target - 1, opp == target - 1


def money_period(round_num: int, max_rounds: int, ot_max_rounds: int) -> tuple[str, int]:
    """Stretch of rounds that share one economy: each regulation half, then each overtime half (money resets at
    the start of each; sides do not always swap there, so the side-based `half` column is not used)."""
    half = max(max_rounds // 2, 1)
    if round_num <= max_rounds:
        return ("regulation", (round_num - 1) // half)
    ot_half = max(ot_max_rounds // 2, 1)
    return ("overtime", (round_num - max_rounds - 1) // ot_half)


def team_round_context(rounds: pl.DataFrame, failed: pl.DataFrame, rules: pl.DataFrame) -> pl.DataFrame:
    """Per (match_id, round_num, team_key): loss_streak (rounds lost in a row just before), match point flags and
    after_failed_buy.

    rounds: match_id, round_num, winner_team_key, score_a_before, score_b_before, half
    failed: match_id, round_num, team_key of failed buys (analytics.decisions.failed_buys, D-086)
    rules: match_id, max_rounds, ot_max_rounds
    """
    failed_at = {(m, int(r), t) for m, r, t in failed.select(*KEYS, "team_key").iter_rows()}
    rule_of = {m: (mx, ot) for m, mx, ot in rules.select("match_id", "max_rounds", "ot_max_rounds").iter_rows()}
    rows = []
    cols = ["match_id", "round_num", "winner_team_key", "score_a_before", "score_b_before", "half"]
    for (mid,), g in rounds.sort(KEYS).group_by(["match_id"], maintain_order=True):
        mx, ot = rule_of.get(mid, (24, 6))
        streak = {"A": 0, "B": 0}
        prev: dict[str, Any] | None = None
        for r in g.select(cols).iter_rows(named=True):
            for team in ("A", "B"):
                own_s = r["score_a_before"] if team == "A" else r["score_b_before"]
                opp_s = r["score_b_before"] if team == "A" else r["score_a_before"]
                mp_own, mp_opp = match_point_flags(int(own_s or 0), int(opp_s or 0), int(mx), int(ot))
                failed = (
                    prev is not None
                    and money_period(prev["round_num"], mx, ot) == money_period(r["round_num"], mx, ot)
                    and (mid, int(prev["round_num"]), team) in failed_at
                )
                rows.append((mid, r["round_num"], team, streak[team], mp_own, mp_opp, failed))
            w = r["winner_team_key"]
            for team in ("A", "B"):
                if w is None:
                    continue  # an undecided round neither extends nor breaks a streak
                streak[team] = 0 if w == team else streak[team] + 1
            prev = r
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "team_key": pl.String,
            "loss_streak": pl.Int32,
            "match_point_ours": pl.Boolean,
            "match_point_theirs": pl.Boolean,
            "after_failed_buy": pl.Boolean,
        },
        orient="row",
    )


def situation_flags(facts: pl.DataFrame, context: pl.DataFrame) -> pl.DataFrame:
    """Player-round facts with one boolean column per round situation."""
    f = facts.with_columns(pl.col("round_num").cast(pl.Int32)).join(
        context, on=["match_id", "round_num", "team_key"], how="left"
    )
    return f.with_columns(
        after_2_losses=pl.col("loss_streak") == 2,
        after_3plus_losses=pl.col("loss_streak") >= 3,
        match_point_ours=pl.col("match_point_ours").fill_null(False),
        match_point_theirs=pl.col("match_point_theirs").fill_null(False),
        after_failed_buy=pl.col("after_failed_buy").fill_null(False),
        clutch=pl.col("clutch_vs").is_not_null(),
    )


def duels_around_teammate_death(kills: pl.DataFrame, player_rounds: pl.DataFrame) -> pl.DataFrame:
    """Per player-round: fights won/lost before and after the first teammate death of the round.

    A fight won is an enemy kill by the player; a fight lost is the player's death to an enemy. A fight on the same
    tick as the first teammate death counts as before (it was not a reaction to it).
    kills: match_id, round_num, tick, attacker_steamid, victim_steamid (server slays already removed)
    player_rounds: match_id, round_num, steamid, team_key
    """
    pr = player_rounds.select(*KEYS, "steamid", "team_key").with_columns(pl.col("steamid").cast(pl.UInt64))
    k = kills.select(
        *KEYS,
        "tick",
        pl.col("attacker_steamid").cast(pl.UInt64),
        pl.col("victim_steamid").cast(pl.UInt64),
    )
    team = pr.rename({"steamid": "_sid", "team_key": "_team"})
    k = k.join(
        team.rename({"_sid": "victim_steamid", "_team": "victim_team"}), on=[*KEYS, "victim_steamid"], how="left"
    ).join(
        team.rename({"_sid": "attacker_steamid", "_team": "attacker_team"}), on=[*KEYS, "attacker_steamid"], how="left"
    )
    deaths = k.filter(pl.col("victim_team").is_not_null())
    first_death = (
        pr.join(
            deaths.select(*KEYS, "tick", "victim_steamid", "victim_team"),
            left_on=[*KEYS, "team_key"],
            right_on=[*KEYS, "victim_team"],
        )
        .filter(pl.col("victim_steamid") != pl.col("steamid"))
        .group_by(*KEYS, "steamid")
        .agg(mate_death_tick=pl.col("tick").min())
    )
    enemy = k.filter(
        pl.col("attacker_team").is_not_null()
        & pl.col("victim_team").is_not_null()
        & (pl.col("attacker_team") != pl.col("victim_team"))
    )
    won = enemy.select(*KEYS, "tick", steamid=pl.col("attacker_steamid"), won=pl.lit(True))
    lost = enemy.select(*KEYS, "tick", steamid=pl.col("victim_steamid"), won=pl.lit(False))
    fights = pl.concat([won, lost]).join(first_death, on=[*KEYS, "steamid"], how="left")
    after = pl.col("mate_death_tick").is_not_null() & (pl.col("tick") > pl.col("mate_death_tick"))
    agg = fights.group_by(*KEYS, "steamid").agg(
        before_won=(pl.col("won") & ~after).sum(),
        before_lost=(~pl.col("won") & ~after).sum(),
        after_won=(pl.col("won") & after).sum(),
        after_lost=(~pl.col("won") & after).sum(),
    )
    out = pr.select(*KEYS, "steamid").join(agg, on=[*KEYS, "steamid"], how="left")
    out = out.join(first_death, on=[*KEYS, "steamid"], how="left")
    return out.with_columns(
        [pl.col(c).fill_null(0).cast(pl.Int64) for c in ("before_won", "before_lost", "after_won", "after_lost")]
    ).with_columns(teammate_died=pl.col("mate_death_tick").is_not_null())


def _pct(a: float, b: float) -> float | None:
    return round(a / b * 100, 1) if b else None


def group_metrics(g: pl.DataFrame, level: Callable[[str, int], str]) -> dict[str, Any]:
    """Metrics for a set of player-round rows. `level(kind, n)` gives the confidence word.

    Needs: won_round, kills, deaths, damage, kast, opening_kill, opening_death, first_contact_s,
    utility_thrown, in_usual_setup (null when the player had no setup sample that round).
    """
    n = g.height
    if n == 0:
        return {"rounds": 0, "confidence": level("rounds", 0)}
    s = g.select(
        won=pl.col("won_round").sum(),
        kills=pl.col("kills").sum(),
        deaths=pl.col("deaths").sum(),
        damage=pl.col("damage").sum(),
        kast=pl.col("kast").sum(),
        ok=pl.col("opening_kill").sum(),
        od=pl.col("opening_death").sum(),
        util=pl.col("utility_thrown").sum(),
        fc=pl.col("first_contact_s").median(),
        fc_n=pl.col("first_contact_s").is_not_null().sum(),
        setup=pl.col("in_usual_setup").cast(pl.Float64).mean(),
        setup_n=pl.col("in_usual_setup").is_not_null().sum(),
    ).row(0, named=True)
    att = int(s["ok"] + s["od"])

    def v(value, nn, kind="rounds", digits=2):
        return {
            "value": None if value is None else round(float(value), digits),
            "n": int(nn),
            "confidence": level(kind, int(nn)),
        }

    return {
        "rounds": n,
        "confidence": level("rounds", n),
        "round_win_pct": v(_pct(s["won"], n), n, digits=1),
        "kills_per_round": v(s["kills"] / n, n),
        "deaths_per_round": v(s["deaths"] / n, n),
        "adr": v(s["damage"] / n, n, digits=1),
        "kast_pct": v(_pct(s["kast"], n), n, digits=1),
        "opening_duel_share": v(att / n, n),
        "opening_win_pct": v(_pct(s["ok"], att), att, "events", 1),
        "first_contact_s": v(s["fc"], s["fc_n"], "timings", 1),
        "utility_per_round": v(s["util"] / n, n),
        "usual_setup_share": v(s["setup"], s["setup_n"], "rounds", 2),
    }


def duel_metrics(d: pl.DataFrame, level: Callable[[str, int], str]) -> dict[str, Any]:
    """Fight win rate before vs after the first teammate death (rows from `duels_around_teammate_death`)."""
    s = d.select(
        bw=pl.col("before_won").sum(),
        bl=pl.col("before_lost").sum(),
        aw=pl.col("after_won").sum(),
        al=pl.col("after_lost").sum(),
        rounds_with_death=pl.col("teammate_died").sum(),
    ).row(0, named=True)
    nb, na = int(s["bw"] + s["bl"]), int(s["aw"] + s["al"])
    return {
        "before_first_teammate_death": {
            "fights": nb,
            "won": int(s["bw"]),
            "win_pct": _pct(s["bw"], nb),
            "confidence": level("events", nb),
        },
        "after_first_teammate_death": {
            "fights": na,
            "won": int(s["aw"]),
            "win_pct": _pct(s["aw"], na),
            "confidence": level("events", na),
        },
        "rounds_where_a_teammate_died_first": int(s["rounds_with_death"]),
    }


COMPARED = (
    "round_win_pct",
    "kills_per_round",
    "adr",
    "kast_pct",
    "opening_duel_share",
    "opening_win_pct",
    "first_contact_s",
    "utility_per_round",
    "usual_setup_share",
)
LABELS = {
    "round_win_pct": ("round win %", "{:.0f} %"),
    "kills_per_round": ("kills per round", "{:.2f}"),
    "adr": ("ADR", "{:.0f}"),
    "kast_pct": ("KAST", "{:.0f} %"),
    "opening_duel_share": ("share of rounds taking the opening duel", "{:.0%}"),
    "opening_win_pct": ("opening duel win %", "{:.0f} %"),
    "first_contact_s": ("first contact", "{:.1f} s"),
    "utility_per_round": ("grenades per round", "{:.2f}"),
    "usual_setup_share": ("share of rounds in their usual setup spot", "{:.0%}"),
}


def differences(inside: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k in COMPARED:
        a, b = inside.get(k, {}), other.get(k, {})
        va, vb = a.get("value"), b.get("value")
        out[k] = None if va is None or vb is None else round(va - vb, 2)
    return out


def observations(
    situation: str, inside: dict[str, Any], other: dict[str, Any], thresholds: dict[str, float]
) -> list[str]:
    """Plain sentences for differences that are big enough and rest on at least 'low' confidence on both sides,
    in situations with at least 'low' confidence by rounds."""
    lines = []
    if "insufficient" in (inside.get("confidence"), other.get("confidence")):
        return lines
    for k in COMPARED:
        a, b = inside.get(k, {}), other.get(k, {})
        va, vb, th = a.get("value"), b.get("value"), thresholds.get(k)
        if va is None or vb is None or th is None:
            continue
        if "insufficient" in (a.get("confidence"), b.get("confidence")):
            continue
        diff = va - vb
        if abs(diff) < th:
            continue
        label, fmt = LABELS[k]
        if k == "first_contact_s":
            change = f"{abs(diff):.1f} s {'later' if diff > 0 else 'earlier'}"
        else:
            change = "higher" if diff > 0 else "lower"
        weakest = (
            "low"
            if "low" in (a["confidence"], b["confidence"])
            else ("medium" if "medium" in (a["confidence"], b["confidence"]) else "high")
        )
        lines.append(
            f"{situation.replace('_', ' ')}: {label} {change} ({fmt.format(va)} vs {fmt.format(vb)} in other rounds; "
            f"n={a['n']} vs {b['n']}, {weakest} confidence)"
        )
    return lines


__all__ = [
    "MEANINGS",
    "ROUND_SITUATIONS",
    "differences",
    "duel_metrics",
    "duels_around_teammate_death",
    "group_metrics",
    "match_point_flags",
    "observations",
    "situation_flags",
    "team_round_context",
]
