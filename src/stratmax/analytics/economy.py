"""Economy rules applied to rounds (Phase 5a, D-084): the loss-bonus level and the money checks.

Pure functions on Polars frames. The rules come from config/economy_defaults.yaml resolved with the demo's convars
(`settings.gamedata.resolve_economy_rules`). Every money change of a player-round is checked:

    money_start  -> start_money        (previous round's money, or the start money of a new half)
    money_spent  -> spend_explained    (sum of the reconstructed purchases)
    in-round     -> kill_rewards       (kill rewards by weapon + plant reward; overtime money in an overtime half)
    round end    -> win_reward / loss_bonus / t_survivors_no_bonus
    post round   -> ct_post_round_payment
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import polars as pl

from stratmax.settings.gamedata import EconomyRules

WIN_REWARD_KEY = {
    "ct_win": "elimination",
    "terrorists_win": "elimination",
    "target_saved": "time_expired_ct",
    "target_bombed": "bomb_exploded_t",
    "bomb_defused": "bomb_defused_ct",
}
CHECK_SCHEMA = {
    "round_num": pl.Int32,
    "team_key": pl.String,
    "check_name": pl.String,
    "expected": pl.String,
    "observed": pl.String,
    "ok": pl.Boolean,
    "detail": pl.String,
}


def _mode(values: list) -> int | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    counts = Counter(vals)
    top = max(counts.values())
    tied = [v for v, n in counts.items() if n == top and v is not None]
    return min(tied) if tied else None  # a tie picks the smaller value, whatever the row order (D-150)


# --- loss bonus -------------------------------------------------------------------------------------------------


@dataclass
class LossBonus:
    """The loss-bonus state of one team (rule `up_one_after_loss_down_one_per_win`, D-084).

    `next_level` is the level a loss would pay now. A loss pays it and raises it by one; a win right after a loss
    lowers it by two (to one below that loss), any further win by one. Levels stay between 1 and the ladder's top
    (internally one above the top, so a win after a top-level loss pays the top minus one).
    """

    ladder: tuple[int, ...]
    starting_losses: int = 1
    next_level: int = 2
    last_was_loss: bool = False

    @classmethod
    def from_rules(cls, rules: EconomyRules) -> LossBonus:
        lb = cls(tuple(int(x) for x in rules.v("round_loss", "ladder")), int(rules.v("match", "starting_losses")))
        lb.new_half()
        return lb

    @property
    def top(self) -> int:
        return len(self.ladder)

    def new_half(self) -> None:
        self.next_level = min(self.starting_losses + 1, self.top + 1)
        self.last_was_loss = False

    def level_if_lost(self) -> int:
        return max(1, min(self.next_level, self.top))

    def amount_if_lost(self) -> int:
        return self.ladder[self.level_if_lost() - 1]

    def lose(self) -> int:
        level = self.level_if_lost()
        self.next_level = min(self.next_level + 1, self.top + 1)
        self.last_was_loss = True
        return level

    def win(self) -> None:
        self.next_level = max(1, self.next_level - (2 if self.last_was_loss else 1))
        self.last_was_loss = False

    def copy(self) -> LossBonus:
        return LossBonus(self.ladder, self.starting_losses, self.next_level, self.last_was_loss)


def is_half_start(round_num: int, max_rounds: int, ot_max_rounds: int) -> bool:
    """Round 1, the first round after halftime, and the first round of every overtime half.

    Counted from round numbers, not from side switches: the first overtime half keeps the sides of the second half.
    """
    reg_half = max(max_rounds // 2, 1)
    if round_num <= max_rounds:
        return (round_num - 1) % reg_half == 0
    return (round_num - max_rounds - 1) % max(ot_max_rounds // 2, 1) == 0


def half_starts(rounds: pl.DataFrame, max_rounds: int, ot_max_rounds: int) -> set[int]:
    return {int(rn) for rn in rounds["round_num"].to_list() if is_half_start(int(rn), max_rounds, ot_max_rounds)}


def loss_levels(rounds: pl.DataFrame, rules: EconomyRules, max_rounds: int) -> pl.DataFrame:
    """Per round and team: the loss-bonus level and amount the team would get for losing that round.

    rounds: round_num, winner_team_key (one match, knife rounds removed; round 1 is the first pistol round).
    """
    starts = half_starts(rounds, max_rounds, int(rules.get("match", "overtime_max_rounds", 6)))
    state = {"A": LossBonus.from_rules(rules), "B": LossBonus.from_rules(rules)}
    rows = []
    for rn, winner in rounds.sort("round_num").select("round_num", "winner_team_key").iter_rows():
        for tk, lb in state.items():
            if rn in starts:
                lb.new_half()
            rows.append((rn, tk, lb.level_if_lost(), lb.amount_if_lost()))
            if winner == tk:
                lb.win()
            elif winner is not None:
                lb.lose()
    return pl.DataFrame(
        rows,
        schema={"round_num": pl.Int32, "team_key": pl.String, "loss_level": pl.Int32, "loss_bonus": pl.Int32},
        orient="row",
    )


# --- money checks -----------------------------------------------------------------------------------------------


def in_round_rewards(
    kills: pl.DataFrame, bomb: pl.DataFrame, rounds: pl.DataFrame, rules: EconomyRules
) -> pl.DataFrame:
    """Money each player earns during the round (before the round-end tick): kills by weapon, team kills, plants."""
    ends = rounds.select("round_num", "end_tick")
    rows: dict[tuple[int, int], list] = {}
    if kills.height:
        k = kills.join(ends, on="round_num").filter(
            (pl.col("tick") < pl.col("end_tick")) & pl.col("attacker_steamid").is_not_null()
        )
        if "server_slay" in k.columns:
            k = k.filter(~pl.col("server_slay").fill_null(False))
        tk_penalty = int(rules.get("player", "teamkill", -300))
        for rn, att, vic, a_side, v_side, weapon in k.select(
            "round_num", "attacker_steamid", "victim_steamid", "attacker_side", "victim_side", "weapon"
        ).iter_rows():
            if att == vic:
                continue
            money = tk_penalty if a_side == v_side else rules.kill_reward(weapon)
            r = rows.setdefault((int(rn), int(att)), [0, 0, 0])
            r[0] += money
            r[1] += 1
    if bomb.height:
        plant = int(rules.v("player", "bomb_plant"))
        b = bomb.join(ends, on="round_num").filter(
            (pl.col("event") == "finish_plant")
            & (pl.col("tick") < pl.col("end_tick"))
            & pl.col("steamid").is_not_null()
        )
        for rn, sid in b.select("round_num", "steamid").iter_rows():
            r = rows.setdefault((int(rn), int(sid)), [0, 0, 0])
            r[0] += plant
            r[2] += 1
    return pl.DataFrame(
        [(rn, sid, v[0], v[1], v[2]) for (rn, sid), v in rows.items()],
        schema={
            "round_num": pl.Int32,
            "steamid": pl.UInt64,
            "expected_income": pl.Int64,
            "kills_paid": pl.Int32,
            "plants": pl.Int32,
        },
        orient="row",
    )


def money_checks(
    rounds: pl.DataFrame,
    player_rounds: pl.DataFrame,
    kills: pl.DataFrame,
    bomb: pl.DataFrame,
    rules: EconomyRules,
    max_rounds: int = 24,
) -> pl.DataFrame:
    """Check every money change of every player-round against the resolved rules (one match).

    Failing checks are data, not errors: they are stored and shown so a round with unexplained money is flagged.
    rounds may include knife rounds (they are skipped).
    """
    rounds = rounds.filter(~pl.col("is_knife").fill_null(False)).sort("round_num")
    pr = player_rounds.filter(pl.col("round_num").is_in(rounds["round_num"].implode()))
    plant_bonus = int(rules.v("round_loss", "planted_bomb_bonus_t"))
    per_t_death = int(rules.v("post_round", "ct_per_t_death"))
    start_money = int(rules.v("match", "start_money"))
    ot_money = int(rules.v("match", "overtime_start_money"))
    max_money = int(rules.v("match", "max_money"))
    levels = {(rn, tk): (lv, amt) for rn, tk, lv, amt in loss_levels(rounds, rules, max_rounds).iter_rows()}
    starts = half_starts(rounds, max_rounds, int(rules.get("match", "overtime_max_rounds", 6)))
    first_round = int(rounds["round_num"].min()) if rounds.height else None
    income = {(rn, sid): (inc, n) for rn, sid, inc, n, _p in in_round_rewards(kills, bomb, rounds, rules).iter_rows()}

    prev_end = {(int(rn), int(sid)): end for rn, sid, end in pr.select("round_num", "steamid", "money_end").iter_rows()}
    order = rounds["round_num"].to_list()
    prev_round = {order[i]: order[i - 1] for i in range(1, len(order))}

    by_team: dict[tuple[int, str], list[dict]] = {}
    for row in pr.iter_rows(named=True):
        by_team.setdefault((row["round_num"], row["team_key"]), []).append(row)

    out = []
    for r in rounds.iter_rows(named=True):
        rn = r["round_num"]
        for tk in ("A", "B"):
            players = by_team.get((rn, tk), [])
            if not players:
                continue
            side = players[0]["side"]
            ot_half_start = rn in starts and bool(r["is_overtime"])

            # 1. money at the start of the round
            if rn == first_round or (rn in starts and not r["is_overtime"]):
                exp_start, why = (lambda _p: start_money), f"start money {start_money} (new half)"
            else:
                pr_rn = prev_round.get(rn)

                def exp_start(p, pr_rn=pr_rn, ot=ot_half_start):
                    e = prev_end.get((pr_rn, int(p["steamid"])))
                    if ot and p["money_start"] == ot_money:
                        return ot_money  # the overtime money was already paid at the round start
                    return None if e is None else min(e, max_money)

                why = "money at the end of the previous round" + (
                    f" (or the overtime money {ot_money})" if ot_half_start else ""
                )
            bad = []
            n = 0
            for p in players:
                e = exp_start(p)
                if e is None or p["money_start"] is None:
                    continue
                n += 1
                if p["money_start"] != e:
                    bad.append(f"{e}->{p['money_start']}")
            if n:
                out.append((rn, tk, "start_money", str(n), str(n - len(bad)), not bad, why + _list(bad)))

            # 2. money earned during the round
            bad, n = [], 0
            for p in players:
                if p["in_round_income"] is None:
                    continue
                n += 1
                exp = income.get((rn, int(p["steamid"])), (0, 0))[0]
                if ot_half_start and p["money_start"] is not None and p["money_start"] != ot_money:
                    exp += ot_money - p["money_start"]  # the overtime money arrived after the round-start sample
                at_limit = (p.get("money_before_end") or 0) >= max_money  # rewards stop at the money limit (D-149)
                if p["in_round_income"] != exp and not (at_limit and p["in_round_income"] < exp):
                    bad.append(f"{exp}->{p['in_round_income']}")
            if n:
                detail = "kill rewards by weapon and plant rewards" + (
                    f", plus the overtime money {ot_money}" if ot_half_start else ""
                )
                out.append((rn, tk, "kill_rewards", str(n), str(n - len(bad)), not bad, detail + _list(bad)))

            # 3. round-end payment
            pays = [p["round_end_payment"] for p in players if p["round_end_payment"] is not None]
            won = r["winner_team_key"] == tk
            if r["winner_team_key"] is not None and won and r["reason"] in WIN_REWARD_KEY and pays:
                exp = int(rules.v("round_win", WIN_REWARD_KEY[r["reason"]]))
                obs = _mode(pays)  # a kill or defuse reward on the round-end tick changes single players
                out.append((rn, tk, "win_reward", str(exp), str(obs), obs == exp, r["reason"]))
            elif r["winner_team_key"] is not None and not won and pays:
                if side == "T" and r["reason"] == "target_saved":
                    surv = [p["round_end_payment"] for p in players if p["survived"]]
                    if surv:
                        out.append(
                            (
                                rn,
                                tk,
                                "t_survivors_no_bonus",
                                "0",
                                str(sorted(set(surv))),
                                all(v == 0 for v in surv),
                                "Terrorists alive when time ran out",
                            )
                        )
                    pays = [p["round_end_payment"] for p in players if not p["survived"]]
                if pays:
                    level, amount = levels[(rn, tk)]
                    exp = amount + (plant_bonus if side == "T" and r["bomb_planted"] else 0)
                    obs = _mode(pays)
                    detail = f"loss bonus level {level}" + (
                        f" plus the {plant_bonus} plant bonus" if side == "T" and r["bomb_planted"] else ""
                    )
                    out.append((rn, tk, "loss_bonus", str(exp), str(obs), obs == exp, detail))

            # 4. CT payment after the round
            if side == "CT" and r["official_end_tick"] is not None:
                # players at the money limit get less (or nothing): judge the payment by the others (D-149)
                post = _mode([p["post_round_payment"] for p in players if (p.get("money_end") or 0) < max_money])
                if post is not None:
                    # each Terrorist counts once, also one who died twice (a reconnect or a death in freeze time)
                    t_dead = (
                        kills.filter(
                            (pl.col("round_num") == rn)
                            & (pl.col("victim_side").is_in(["terrorist", "T"]))
                            & (pl.col("tick") < r["official_end_tick"])
                        )["victim_steamid"].n_unique()
                        if kills.height
                        else 0
                    )
                    exp = per_t_death * t_dead
                    out.append(
                        (
                            rn,
                            tk,
                            "ct_post_round_payment",
                            str(exp),
                            str(post),
                            post == exp,
                            f"{per_t_death} per Terrorist who died ({t_dead})",
                        )
                    )

            # 5. money spent = reconstructed purchases
            expl = [p["spend_explained"] for p in players if p["spend_explained"] is not None]
            if expl:
                out.append(
                    (
                        rn,
                        tk,
                        "spend_explained",
                        str(len(expl)),
                        str(sum(expl)),
                        all(expl),
                        "players whose money spent equals the sum of their reconstructed purchases",
                    )
                )
    return pl.DataFrame(out, schema=CHECK_SCHEMA, orient="row")


def _list(bad: list[str], limit: int = 5) -> str:
    if not bad:
        return ""
    more = f" and {len(bad) - limit} more" if len(bad) > limit else ""
    return "; expected->observed " + ", ".join(bad[:limit]) + more


def round_flags(checks: pl.DataFrame) -> pl.DataFrame:
    """One row per round: whether all its money is explained, and which checks failed."""
    if checks.height == 0:
        return pl.DataFrame(schema={"round_num": pl.Int32, "explained": pl.Boolean, "failed": pl.List(pl.String)})
    return (
        checks.group_by("round_num")
        .agg(
            explained=pl.col("ok").all(),
            failed=pl.concat_str(pl.col("team_key"), pl.lit(":"), pl.col("check_name")).filter(~pl.col("ok")),
        )
        .sort("round_num")
    )


def with_overtime_money(
    player_rounds: pl.DataFrame, rounds: pl.DataFrame, ot_money: int, ot_max_rounds: int = 6
) -> pl.DataFrame:
    """money_start of the first round of every overtime half set to the overtime money.

    The round-start sample of the first overtime round can still show the previous round's money (the overtime
    money arrives a moment later, seen in all 3 overtime matches), which would make "money left after buying" wrong.
    rounds: match_id, round_num, is_overtime.
    """
    ot = rounds.filter(pl.col("is_overtime"))
    if ot.height == 0:
        return player_rounds
    first = ot.group_by("match_id").agg(pl.col("round_num").min().alias("ot_first"))
    half = max(ot_max_rounds // 2, 1)
    starts = (
        ot.join(first, on="match_id")
        .filter(((pl.col("round_num") - pl.col("ot_first")) % half) == 0)
        .select("match_id", "round_num", ot_start=pl.lit(True))
    )
    return (
        player_rounds.join(starts, on=["match_id", "round_num"], how="left")
        .with_columns(
            money_start=pl.when(pl.col("ot_start").fill_null(False))
            .then(pl.lit(ot_money, dtype=player_rounds.schema["money_start"]))
            .otherwise(pl.col("money_start"))
        )
        .drop("ot_start")
    )
