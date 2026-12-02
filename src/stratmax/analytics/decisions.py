"""Buy decisions and what they cost (Phase 5b, D-086). Pure functions on Polars frames.

A *decision* is a team-round where the team had a real choice about its money:
- after_pistol_loss: the round after a lost pistol round: save (full_eco / semi_eco) or buy (force, half_buy, ...);
- short_money: the team could not afford a full buy (money + carried equipment per player below the full-buy line):
  save or buy, keyed by the loss-bonus level the team would get for losing;
- bonus: the pistol winner's next round (outcomes only: how bonus rounds go against each opponent buy);
- save_vs_retake: a CT round with a plant: retake, save or caught (analytics.team.post_plant), with the equipment
  the survivors kept.

For save/buy decisions the *other* choice is simulated one round ahead with the resolved rules: saving instead of
buying keeps the money spent and (likely losing) adds the loss bonus; buying instead of saving spends down to a
typical force and adds the loss bonus or the win reward. The result is "what we'd likely have had next round", never a
claim that the other choice would have won.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import polars as pl

from stratmax.analytics.economy import is_half_start

KEYS = ["match_id", "round_num"]
SAVE_TYPES = ("full_eco", "semi_eco")
BUY_TYPES = ("force", "half_buy", "full_buy")


@dataclass(frozen=True)
class SimRules:
    """The numbers the one-round simulation needs (from the resolved economy rules and config/buy_types.yaml)."""

    win_reward: int = 3250
    max_money: int = 16000
    full_buy_money: int = 4000  # money + carried equipment per player needed for a full buy
    force_left: int = 500  # money a forcing player typically keeps


def economy_rounds(
    buys: pl.DataFrame,
    player_rounds: pl.DataFrame,
    rounds: pl.DataFrame,
    levels: pl.DataFrame,
    max_rounds: dict[str, int],
    ot_max_rounds: int = 6,
) -> pl.DataFrame:
    """One row per team-round with the money context, the outcome and the next round (same money period).

    buys: Analysis.buy_rounds (match_id, round_num, team_key, buy_type, opp_buy_type, equipment_avg, left_avg, ...)
    player_rounds: match_id, round_num, team_key, steamid, side, money_start (overtime fixed), equip_value_round_start,
      money_spent, equip_value_freeze_end, deaths
    rounds: match_id, round_num, winner_team_key, score_a_before, score_b_before
    levels: match_id, round_num, team_key, loss_level, loss_bonus (analytics.economy.loss_levels)
    """
    pr = player_rounds.with_columns(
        carried=pl.col("equip_value_round_start").fill_null(0),
        gear=pl.max_horizontal(
            pl.col("equip_value_round_start").fill_null(0) + pl.col("money_spent").fill_null(0),
            pl.col("equip_value_freeze_end").fill_null(0),
        ),
    )
    money = pr.group_by(*KEYS, "team_key").agg(
        side=pl.col("side").first(),
        money_avg=pl.col("money_start").mean().round(0),
        carried_avg=pl.col("carried").mean().round(0),
        # died = killed up to the round-end tick (a bomb explosion kills players who were alive just before it)
        gear_lost=pl.col("gear").filter(pl.col("deaths").fill_null(0) > 0).sum(),
        gear_kept=pl.col("gear").filter(pl.col("deaths").fill_null(0) == 0).sum(),
    )
    t = (
        buys.select(*KEYS, "team_key", "buy_type", "opp_buy_type", "equipment_avg", "spent_avg", "left_avg", "players")
        .join(money, on=[*KEYS, "team_key"], how="left")
        .join(rounds.select(*KEYS, "winner_team_key", "score_a_before", "score_b_before"), on=KEYS, how="left")
        .join(levels.select(*KEYS, "team_key", "loss_level", "loss_bonus"), on=[*KEYS, "team_key"], how="left")
    )
    t = t.with_columns(
        won=pl.col("winner_team_key") == pl.col("team_key"),
        own_score=pl.when(pl.col("team_key") == "A").then("score_a_before").otherwise("score_b_before"),
        opp_score=pl.when(pl.col("team_key") == "A").then("score_b_before").otherwise("score_a_before"),
        period=pl.struct("match_id", "round_num").map_elements(
            lambda s: _period(s["round_num"], max_rounds.get(s["match_id"], 24), ot_max_rounds),
            return_dtype=pl.Int32,
        ),
    ).drop("winner_team_key", "score_a_before", "score_b_before")
    opp = t.select(
        *KEYS,
        team_key=pl.when(pl.col("team_key") == "A").then(pl.lit("B")).otherwise(pl.lit("A")),
        opp_gear_lost="gear_lost",
        opp_money_avg="money_avg",
    )
    t = t.join(opp, on=[*KEYS, "team_key"], how="left").sort("match_id", "team_key", "round_num")
    same = (pl.col("period").shift(-1).over("match_id", "team_key") == pl.col("period")) & (
        pl.col("round_num").shift(-1).over("match_id", "team_key") == pl.col("round_num") + 1
    )
    nxt = lambda c: pl.when(same).then(pl.col(c).shift(-1).over("match_id", "team_key"))  # noqa: E731
    t = t.with_columns(
        next_buy_type=nxt("buy_type"),
        next_money_avg=nxt("money_avg"),
        next_carried_avg=nxt("carried_avg"),
        opp_next_buy_type=nxt("opp_buy_type"),
        prev_buy_type=pl.when(
            (pl.col("period").shift(1).over("match_id", "team_key") == pl.col("period"))
            & (pl.col("round_num").shift(1).over("match_id", "team_key") == pl.col("round_num") - 1)
        ).then(pl.col("buy_type").shift(1).over("match_id", "team_key")),
        prev_won=pl.col("won").shift(1).over("match_id", "team_key"),
    )
    return t


def _period(round_num: int, max_rounds: int, ot_max_rounds: int) -> int:
    """Index of the money period (regulation half or overtime half) a round belongs to."""
    n = 0
    for r in range(1, round_num + 1):
        if is_half_start(r, max_rounds, ot_max_rounds):
            n += 1
    return n


def score_state(own: int, opp: int) -> str:
    d = (own or 0) - (opp or 0)
    return "ahead" if d >= 3 else "behind" if d <= -3 else "close"


def decisions(er: pl.DataFrame, sim: SimRules) -> pl.DataFrame:
    """Each save/buy decision with its outcome and the simulated other choice one round ahead.

    er: economy_rounds(...). Rows that are pistol rounds or where the team could afford a full buy are left out.
    """
    rows = []
    for r in er.iter_rows(named=True):
        bt = r["buy_type"]
        if bt == "pistol" or bt is None:
            continue
        if bt == "bonus":
            kind, choice = "bonus", "bonus"
        elif r["prev_buy_type"] == "pistol" and r["prev_won"] is False:
            kind = "after_pistol_loss"
            choice = "save" if bt in SAVE_TYPES else "buy"
        elif (r["money_avg"] or 0) + (r["carried_avg"] or 0) < sim.full_buy_money:
            kind = "short_money"
            choice = "save" if bt in SAVE_TYPES else "buy"
        else:
            continue
        money = r["money_avg"] or 0
        lb = r["loss_bonus"] or 0
        if choice == "buy":
            # the other choice: save (spend nothing), most likely lose, keep the money and get the loss bonus
            alt_lost = min(money + lb, sim.max_money)
            alt_won = None
        elif choice == "save":
            # the other choice: force (keep a typical force's money), then the loss bonus or the win reward
            left = min(sim.force_left, money)
            alt_lost = min(left + lb, sim.max_money)
            alt_won = min(left + sim.win_reward, sim.max_money)
        else:
            alt_lost = alt_won = None
        nxt_money = r["next_money_avg"]
        nxt_total = None if nxt_money is None else nxt_money + (r["next_carried_avg"] or 0)
        rows.append(
            {
                "match_id": r["match_id"],
                "round_num": r["round_num"],
                "team_key": r["team_key"],
                "side": r["side"],
                "decision": kind,
                "choice": choice,
                "buy_type": bt,
                "opp_buy_type": r["opp_buy_type"],
                "won": r["won"],
                "loss_level": r["loss_level"],
                "money_avg": money,
                "money_bucket": int(money // 1000 * 1000),
                "score_state": score_state(r["own_score"], r["opp_score"]),
                "next_buy_type": r["next_buy_type"],
                "next_money_avg": nxt_money,
                "next_full_buy": None if r["next_buy_type"] is None else r["next_buy_type"] == "full_buy",
                "next_could_full_buy": None if nxt_total is None else nxt_total >= sim.full_buy_money,
                "alt_next_money_if_lost": alt_lost,
                "alt_next_money_if_won": alt_won,
                "alt_could_full_buy_if_lost": None if alt_lost is None else alt_lost >= sim.full_buy_money,
                "opp_gear_lost": int(r["opp_gear_lost"] or 0),
                "opp_forced_weak": (
                    None
                    if r["opp_next_buy_type"] is None
                    else r["opp_buy_type"] == "full_buy" and r["opp_next_buy_type"] not in ("full_buy", "pistol")
                ),
            }
        )
    return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()


def failed_buys(er: pl.DataFrame, sim: SimRules) -> pl.DataFrame:
    """Lost rounds in which the team bought (force, half_buy, full_buy), with why the loss hurt.

    kind: weaker_opponent (lost a full buy to an eco/semi-eco/force, or a force/half-buy to an eco), broke_economy
    (a force or half-buy lost and the next round was not a full buy, while saving would likely have allowed one), or
    lost_buy (any other lost buy round). The pressure report uses every kind; the mistake log the first two.
    """
    out = []
    for r in er.iter_rows(named=True):
        if r["buy_type"] not in BUY_TYPES or r["won"] or r["won"] is None:
            continue
        opp = r["opp_buy_type"]
        weaker = (r["buy_type"] == "full_buy" and opp in ("full_eco", "semi_eco", "force")) or (
            r["buy_type"] in ("force", "half_buy") and opp in ("full_eco", "semi_eco")
        )
        money = r["money_avg"] or 0
        could_if_saved = min(money + (r["loss_bonus"] or 0), sim.max_money) >= sim.full_buy_money
        broke = (
            r["buy_type"] in ("force", "half_buy")
            and r["next_buy_type"] is not None
            and r["next_buy_type"] != "full_buy"
            and could_if_saved
        )
        kind = "weaker_opponent" if weaker else "broke_economy" if broke else "lost_buy"
        out.append((r["match_id"], r["round_num"], r["team_key"], r["buy_type"], opp, r["next_buy_type"], kind))
    return pl.DataFrame(
        out,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int32,
            "team_key": pl.String,
            "buy_type": pl.String,
            "opp_buy_type": pl.String,
            "next_buy_type": pl.String,
            "kind": pl.String,
        },
        orient="row",
    )


def _pct(k: int, n: int) -> float | None:
    return round(k / n * 100, 1) if n else None


def summarize(dec: pl.DataFrame, level, min_n: int) -> list[dict[str, Any]]:
    """Per decision type (and loss-bonus level for short_money): each choice's results side by side.

    level(n) -> confidence word. A comparison is only worded when both choices have at least `min_n` rounds.
    """
    if dec.height == 0:
        return []
    out = []
    keys = ["decision", "loss_level"]
    groups = dec.with_columns(
        loss_level=pl.when(pl.col("decision") == "short_money").then(pl.col("loss_level")).otherwise(None)
    ).group_by(keys, maintain_order=True)
    for (kind, lv), g in sorted(groups, key=lambda x: (str(x[0][0]), x[0][1] or 0)):
        choices = {}
        for (choice,), c in g.group_by(["choice"]):
            n = c.height
            wins = int(c["won"].sum())
            nxt = c.filter(pl.col("next_full_buy").is_not_null())
            weak = c.filter(pl.col("opp_forced_weak").is_not_null())
            by_opp = {
                o: {"rounds": h.height, "won": int(h["won"].sum()), "win_pct": _pct(int(h["won"].sum()), h.height)}
                for (o,), h in c.group_by(["opp_buy_type"])
            }
            choices[choice] = {
                "rounds": n,
                "won": wins,
                "win_pct": _pct(wins, n),
                "confidence": level(n),
                "by_opponent_buy": by_opp,
                "next_round_full_buy_pct": _pct(int(nxt["next_full_buy"].sum()), nxt.height),
                "next_round_money_avg": None if nxt.height == 0 else round(float(nxt["next_money_avg"].mean())),
                "other_choice_next_money_if_lost": round(float(c["alt_next_money_if_lost"].mean()))
                if c["alt_next_money_if_lost"].drop_nulls().len()
                else None,
                "opponent_gear_destroyed_avg": round(float(c["opp_gear_lost"].mean())),
                "opponent_forced_into_weak_buy_pct": _pct(int(weak["opp_forced_weak"].sum()), weak.height),
            }
        entry: dict[str, Any] = {"decision": kind, "rounds": g.height, "choices": choices}
        if lv is not None:
            entry["loss_level"] = int(lv)
        s, b = choices.get("save"), choices.get("buy")
        if s and b:
            if s["rounds"] >= min_n and b["rounds"] >= min_n:
                entry["observation"] = (
                    f"buying won {b['won']} of {b['rounds']} ({b['win_pct']} %), saving won {s['won']} of "
                    f"{s['rounds']} ({s['win_pct']} %); full buy next round after buying "
                    f"{b['next_round_full_buy_pct']} %, after saving {s['next_round_full_buy_pct']} %"
                )
            else:
                entry["observation"] = (
                    f"too few rounds to compare (buy {b['rounds']}, save {s['rounds']}; at least {min_n} each needed)"
                )
        out.append(entry)
    return out


def similar(
    dec: pl.DataFrame, decision: str, money_avg: float, loss_level: int | None, score: str | None
) -> pl.DataFrame:
    """Past decisions like this one: same decision type and loss-bonus level, money within $1,000, same score state
    when that still leaves rounds (otherwise any score)."""
    if dec.height == 0:
        return dec
    g = dec.filter((pl.col("decision") == decision) & ((pl.col("money_avg") - money_avg).abs() <= 1000))
    if loss_level is not None and decision == "short_money":
        g = g.filter(pl.col("loss_level") == loss_level)
    if score and g.filter(pl.col("score_state") == score).height:
        g = g.filter(pl.col("score_state") == score)
    return g
