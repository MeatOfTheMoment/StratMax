"""Match report (Phase 15, D-145): the score flow of one match round by round, and its swing rounds. Pure functions.

A swing round is one worth a second look because it moved the match more than a normal round: a pistol round and
what followed it, a round won with much less equipment than the other side (an upset), a round that ended a streak,
and the rounds played on match point. Each comes with the reason it was picked; none is a judgement of the players.
"""

from __future__ import annotations

from typing import Any


def score_flow(
    rounds: list[dict[str, Any]],
    us: str,
    sides: dict[tuple[int, str], str],
    buys: dict[tuple[int, str], dict[str, Any]],
    openings: dict[int, str],
) -> list[dict[str, Any]]:
    """One row per round (in order) from our point of view (`us` = team key "A" or "B").

    rounds: round_num, winner_team_key, reason, demo_round, bomb_planted, is_overtime; sides: (round, team key) ->
    "T"/"CT"; buys: (round, team key) -> buy_type, equipment_avg; openings: round -> team key of the opening kill."""
    them = "B" if us == "A" else "A"
    ours = theirs = 0
    out = []
    for r in sorted(rounds, key=lambda x: x["round_num"]):
        rn = int(r["round_num"])
        won = r["winner_team_key"] == us
        ours += won
        theirs += r["winner_team_key"] == them
        bu, bt = buys.get((rn, us)) or {}, buys.get((rn, them)) or {}
        op = openings.get(rn)
        out.append(
            {
                "round": rn,
                "cs2_round": r.get("demo_round"),
                "side": sides.get((rn, us)),
                "won": won,
                "reason": r.get("reason"),
                "score": [ours, theirs],
                "our_buy": bu.get("buy_type"),
                "their_buy": bt.get("buy_type"),
                "our_equipment": None if bu.get("equipment_avg") is None else int(bu["equipment_avg"]),
                "their_equipment": None if bt.get("equipment_avg") is None else int(bt["equipment_avg"]),
                "opening": None if op is None else ("us" if op == us else "them"),
                "bomb_planted": bool(r.get("bomb_planted")),
                "overtime": bool(r.get("is_overtime")),
            }
        )
    return out


# buy types from the least to the most money spent; an upset needs the winner on a lower one than the loser
BUY_RANK = {"full_eco": 0, "semi_eco": 1, "half_buy": 2, "force": 2, "bonus": 2, "pistol": 2, "full_buy": 3}


def swing_rounds(
    flow: list[dict[str, Any]],
    max_rounds: int = 24,
    upset_ratio: float = 0.6,
    streak_min: int = 3,
    labels: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The rounds worth a second look, each with kind, who it went to ("us"/"them") and why (`labels` names the
    teams in the text; default "us" and "them")."""
    lab = {"us": "us", "them": "them", **(labels or {})}
    out: list[dict[str, Any]] = []
    win_at = max_rounds // 2 + 1
    streak_team, streak = None, 0
    prev_side = None
    pistol_winner = None
    for i, r in enumerate(flow):
        who = "us" if r["won"] else "them"
        w = lab[who]
        before = flow[i - 1]["score"] if i else [0, 0]
        # pistol rounds: the first round of each regulation half (the side changed), and the round after
        first_of_half = not r["overtime"] and (i == 0 or (prev_side is not None and r["side"] != prev_side))
        if first_of_half:
            out.append({"round": r["round"], "kind": "pistol", "for": who, "why": f"pistol round won by {w}"})
            pistol_winner = who
        elif pistol_winner is not None:
            if who == pistol_winner:
                out.append(
                    {
                        "round": r["round"],
                        "kind": "conversion",
                        "for": who,
                        "why": f"{w} converted the pistol win into the next round",
                    }
                )
            else:
                out.append(
                    {
                        "round": r["round"],
                        "kind": "broke_pistol",
                        "for": who,
                        "why": f"{w} won right after losing the pistol round",
                    }
                )
            pistol_winner = None
        # upsets: the winner had much less equipment than the loser
        we, te = r["our_equipment"], r["their_equipment"]
        if we is not None and te is not None:
            win_eq, lose_eq = (we, te) if r["won"] else (te, we)
            win_buy = r["our_buy"] if r["won"] else r["their_buy"]
            lose_buy = r["their_buy"] if r["won"] else r["our_buy"]
            lower = BUY_RANK.get(win_buy or "", 9) < BUY_RANK.get(lose_buy or "", -1)
            if lose_eq > 0 and win_eq < lose_eq * upset_ratio and lower:
                out.append(
                    {
                        "round": r["round"],
                        "kind": "upset",
                        "for": who,
                        "why": f"{w} won on {(win_buy or '?').replace('_', ' ')} (${win_eq} per player) against "
                        f"{(lose_buy or '?').replace('_', ' ')} (${lose_eq})",
                    }
                )
        # streaks: this round ended the other team's run of `streak_min` or more
        if streak_team is not None and streak_team != who and streak >= streak_min:
            out.append(
                {
                    "round": r["round"],
                    "kind": "streak_break",
                    "for": who,
                    "why": f"{w} ended a run of {streak} rounds by {lab[streak_team]}",
                }
            )
        streak = streak + 1 if streak_team == who else 1
        streak_team = who
        # match point (regulation): a team needed one more round to win the match
        if not r["overtime"] and (before[0] == win_at - 1 or before[1] == win_at - 1):
            on = "both teams" if before[0] == before[1] else lab["us" if before[0] > before[1] else "them"]
            out.append(
                {
                    "round": r["round"],
                    "kind": "match_point",
                    "for": who,
                    "why": f"{on} on match point ({before[0]}-{before[1]}); won by {w}",
                }
            )
        prev_side = r["side"]
    return out


def by_buy(flow: list[dict[str, Any]], mine: bool, level) -> dict[str, dict[str, Any]]:
    """Rounds and wins per buy type of one team (ours when mine, else theirs) over the flow."""
    key = "our_buy" if mine else "their_buy"
    out: dict[str, dict[str, Any]] = {}
    for r in flow:
        b = r[key] or "unknown"
        s = out.setdefault(b, {"rounds": 0, "won": 0})
        s["rounds"] += 1
        s["won"] += r["won"] == mine
    for s in out.values():
        s["win_pct"] = round(s["won"] / s["rounds"] * 100, 1)
        s["confidence"] = level(s["rounds"])
    return out


__all__ = ["by_buy", "score_flow", "swing_rounds"]
