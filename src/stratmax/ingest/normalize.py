"""Turn parser output into StratMax's normalized tables. Pure functions on Polars frames (no I/O).

Conventions: sides are "T"/"CT"; team_key "A" is the team that was CT in the first round, "B" the other one;
ticks are the demo's own ticks. Economy columns follow what was measured on the test demos (D-024, D-025).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass

import polars as pl

from stratmax.settings.gamedata import EconomyRules, PriceTable

AWPY_SIDE = {"terrorist": "T", "counter-terrorist": "CT"}
TEAM_NUM_SIDE = {2: "T", 3: "CT"}
WIN_REWARD_KEY = {
    "ct_win": "elimination",
    "terrorists_win": "elimination",
    "target_saved": "time_expired_ct",
    "target_bombed": "bomb_exploded_t",
    "bomb_defused": "bomb_defused_ct",
}
SAMPLE_LABELS = ("s1", "fe", "e0", "e1", "oe")


def other(team_key: str) -> str:
    return "B" if team_key == "A" else "A"


# --- rounds and teams -------------------------------------------------------------------------------------------


POST_ROUND_FALLBACK_TICKS = 640  # window after the round end when the official end is unknown (10 s at 64 tick)

# demoparser2 round_end reasons -> (awpy reason_name, RoundEndReason_t code as reported by awpy on the test demos)
EVENT_REASONS = {
    "bomb_exploded": ("target_bombed", 1),
    "bomb_defused": ("bomb_defused", 7),
    "t_killed": ("ct_win", 8),
    "ct_killed": ("terrorists_win", 9),
    "target_saved": ("target_saved", 12),
    "draw": ("draw", 10),
}
EVENT_WINNER = {"CT": ("counter-terrorist", 3), "T": ("terrorist", 2)}


def round_bounds(raw_rounds: pl.DataFrame) -> pl.DataFrame:
    """Each round's tick window: from freeze start (or freeze end if unknown) to the official end.

    Ticks outside every window (for example a round that was voided by a backup restore) belong to no round.
    """
    return (
        raw_rounds.select("round_num", "start_tick", "freeze_end_tick", "end_tick", "official_end_tick")
        .with_columns(
            bound=pl.coalesce("start_tick", "freeze_end_tick", "end_tick").cast(pl.Int32),
            # Exclusive end: the official-end tick already belongs to the next round (its money reset happens there).
            # The last round often has official end == end tick, so it gets a fallback window instead.
            window_end=pl.when(pl.col("official_end_tick") > pl.col("end_tick"))
            .then(pl.col("official_end_tick"))
            .otherwise(pl.col("end_tick") + POST_ROUND_FALLBACK_TICKS)
            .cast(pl.Int32),
        )
        .sort("bound")
    )


def assign_round(df: pl.DataFrame, raw_rounds: pl.DataFrame, tick_col: str = "tick") -> pl.DataFrame:
    """Attach round_num to rows by tick; rows outside every round window are dropped."""
    if df.height == 0:
        return df.with_columns(round_num=pl.lit(None, dtype=pl.Int32))
    b = round_bounds(raw_rounds).select("round_num", "bound", "window_end")
    out = (
        df.with_columns(pl.col(tick_col).cast(pl.Int32).alias("_t"))
        .sort("_t")
        .join_asof(b, left_on="_t", right_on="bound", strategy="backward")
    )
    out = out.filter(pl.col("round_num").is_not_null() & (pl.col("_t") < pl.col("window_end")))
    return out.drop("_t", "bound", "window_end")


@dataclass
class RoundReconciliation:
    rounds: pl.DataFrame  # awpy rounds schema + source
    restores: list[dict]  # one entry per detected backup restore / round replay


def reconcile_rounds(awpy_rounds: pl.DataFrame, events: pl.DataFrame) -> RoundReconciliation:
    """Rebuild the list of counted rounds from the round_end events, handling backup restores (D-026).

    The game's round counter comes with each round_end. When it goes down (or repeats), the server restored a
    backup: rounds above the restored number are voided and will be replayed. Kept rounds use awpy's ticks when
    awpy has the same round (matched on the end tick); rounds awpy dropped are rebuilt from the events.
    """
    # Rounds before the last match start (warmup, knife or a full restart) never count. Seen on all three test
    # demos: a warmup round_end with counter 1 before begin_new_match.
    starts = events.filter(pl.col("event") == "begin_new_match")["tick"]
    match_start = int(starts.max()) if starts.len() else -1
    ends = events.filter((pl.col("event") == "round_end") & (pl.col("tick") >= match_start)).sort("tick")
    kept: dict[int, tuple[int, str | None, str | None]] = {}
    restores: list[dict] = []
    for tick, winner, reason, total in ends.select("tick", "winner", "reason", "total_rounds_played").iter_rows():
        if total is None:
            continue
        top = max(kept) if kept else 0
        valid = winner in EVENT_WINNER and total >= 1
        if kept and (total < top or (valid and total in kept)):
            limit = total if total < top else total - 1
            voided = sorted(n for n in kept if n > limit)
            if voided:
                restores.append({"tick": int(tick), "restored_to_round": limit + 1, "voided_rounds": voided})
                for n in voided:
                    del kept[n]
        elif not valid and total == top and (kept or total == 0) and tick > match_start + 1:
            # A round end without a winner that keeps the counter: the round in progress was restarted
            # (seen on the HLTV Ancient demo, round 6: the server removed all players and replayed the round).
            restores.append({"tick": int(tick), "restored_to_round": top + 1, "voided_rounds": []})
        if valid:
            kept[int(total)] = (int(tick), winner, reason)

    def ev_ticks(name: str) -> list[int]:
        return events.filter(pl.col("event") == name)["tick"].to_list()

    prestarts, freezes, officials = (
        # A round starts when the previous one officially ends (awpy's start ticks equal those on the test demos).
        # cs_pre_restart fires ~19 ticks earlier, so it is only a fallback when no official end exists.
        sorted(
            ev_ticks("round_officially_ended")
            + ev_ticks("round_prestart")
            + ev_ticks("cs_pre_restart")
            + ev_ticks("round_poststart")
        ),
        ev_ticks("round_freeze_end"),
        ev_ticks("round_officially_ended"),
    )
    aw = {int(r["end_tick"]): r for r in awpy_rounds.iter_rows(named=True)}
    rows = []
    prev_end = -1
    order = sorted(kept)
    for i, n in enumerate(order):
        end, winner, reason = kept[n]
        next_end = kept[order[i + 1]][0] if i + 1 < len(order) else 1 << 30
        match = next((aw[t] for t in range(end - 4, end + 5) if t in aw), None)
        fe_ev = max((t for t in freezes if prev_end < t < end), default=None)
        st_ev = max((t for t in prestarts if prev_end < t <= (fe_ev or end)), default=None)
        oe_ev = min((t for t in officials if end <= t < next_end), default=None)
        if match is not None:
            row = dict(match)
            row["round_num"] = n
            # A restore inside this round's span means only the attempt after it counts: start at the restore and
            # use the first freeze end after it. Otherwise keep awpy's ticks, filling gaps from the events.
            aw_st, aw_fe = row["start_tick"], row["freeze_end_tick"]
            restart = max(
                (r["tick"] for r in restores if prev_end < r["tick"] < end and (aw_st is None or r["tick"] > aw_st)),
                default=None,
            )
            if restart is not None:
                row["start_tick"] = restart
                row["freeze_end_tick"] = min((t for t in freezes if restart <= t < end), default=aw_fe)
            else:
                row["start_tick"] = aw_st if aw_st is not None else st_ev
                row["freeze_end_tick"] = aw_fe if aw_fe is not None else fe_ev
            changed = (row["start_tick"], row["freeze_end_tick"]) != (aw_st, aw_fe)
            row["source"] = "awpy+events" if changed else "awpy"
        else:
            rname, rcode = EVENT_REASONS.get(reason or "", (reason, None))
            wname, wnum = EVENT_WINNER[winner]
            row = {
                "round_num": n,
                "start_tick": st_ev,
                "freeze_end_tick": fe_ev,
                "end_tick": end,
                "official_end_tick": oe_ev,
                "winner": wnum,
                "winner_side": wname,
                "reason": rcode,
                "reason_name": rname,
                "is_knife_round": False,
                "source": "events",
            }
        rows.append(row)
        prev_end = end
    schema = dict(awpy_rounds.schema)
    schema["source"] = pl.String
    df = pl.DataFrame(rows, schema=schema, orient="row") if rows else pl.DataFrame(schema=schema)
    # CS2's demo player numbers rounds by every round that ended with a winner, including rounds before the match
    # start (FACEIT's knife round) and rounds later voided by a backup restore. demo_round is that number, so a
    # round can be found in CS2 (D-081). On the FACEIT demos it is round_num + 1; on the HLTV demo it equals round_num.
    won_ends = sorted(
        int(t)
        for t, w in events.filter(pl.col("event") == "round_end").select("tick", "winner").iter_rows()
        if w in EVENT_WINNER
    )
    df = df.with_columns(
        demo_round=pl.col("end_tick").map_elements(
            lambda e: sum(1 for t in won_ends if t <= e + 4) if e is not None else None, return_dtype=pl.Int32
        )
    )
    return RoundReconciliation(df.sort("round_num"), restores)


SLAY_MIN_PLAYERS = 4


def mark_server_slays(kills: pl.DataFrame) -> pl.DataFrame:
    """Add `server_slay`: deaths where the server removed several players on one tick (backup restore, match end).

    Rows with weapon "world", the player as their own attacker, and 4 or more such rows on the same tick (seen on
    both HLTV demos at restores and on the FACEIT demo after the match ended). A single fall death stays a death.
    These rows stay in the stored kills table but are left out of every count (D-034).
    """
    if kills.height == 0:
        return kills.with_columns(server_slay=pl.lit(False))
    slay = ((pl.col("weapon") == "world") & (pl.col("attacker_steamid") == pl.col("victim_steamid"))).fill_null(False)
    return (
        kills.with_columns(_s=slay)
        .with_columns(server_slay=pl.col("_s") & (pl.col("_s").sum().over("tick") >= SLAY_MIN_PLAYERS))
        .drop("_s")
    )


def without_coaches(samples: pl.DataFrame) -> pl.DataFrame:
    """Samples without coaches (D-094). A coach is on the team's side in the demo, never alive and without money; the
    game marks them with a coaching team. Checked per sample, so someone who only coached part of a match keeps the
    rounds they played."""
    if "coaching_team" not in samples.columns:
        return samples
    return samples.filter(pl.col("coaching_team").fill_null(0) == 0)


def team_assignment(sides: pl.DataFrame) -> tuple[pl.DataFrame, dict[int, str]]:
    """Give every player-round a team_key.

    `sides` has round_num, steamid, side. Team A = players on CT in the first round. Later rounds: the team whose
    known players are mostly on CT is the CT team (handles halftime and overtime swaps); new players (stand-ins)
    join the team of the side they play on.
    """
    team_of: dict[int, str] = {}
    ct_team: dict[int, str] = {}
    rows: list[tuple[int, int, str, str]] = []
    prev_ct = "A"
    by_round: dict[int, list[tuple[int, str]]] = {}
    for r, sid, side in sides.select("round_num", "steamid", "side").iter_rows():
        by_round.setdefault(int(r), []).append((int(sid), side))
    for r in sorted(by_round):
        members = by_round[r]
        votes = {"A": 0, "B": 0}
        for sid, side in members:
            if sid in team_of:
                votes[team_of[sid] if side == "CT" else other(team_of[sid])] += 1
        if not team_of:
            ct = "A"
        elif votes["A"] != votes["B"]:
            ct = "A" if votes["A"] > votes["B"] else "B"
        else:
            ct = prev_ct
        for sid, side in members:
            tk = ct if side == "CT" else other(ct)
            team_of[sid] = tk
            rows.append((r, sid, side, tk))
        ct_team[r] = ct
        prev_ct = ct
    df = pl.DataFrame(
        rows,
        schema={"round_num": pl.Int32, "steamid": pl.UInt64, "side": pl.String, "team_key": pl.String},
        orient="row",
    )
    return df, ct_team


def build_rounds(
    raw_rounds: pl.DataFrame, ct_team: dict[int, str], kills_r: pl.DataFrame, bomb_r: pl.DataFrame, max_rounds: int
) -> pl.DataFrame:
    r = raw_rounds.sort("round_num").with_columns(
        winner_side=pl.col("winner_side").replace_strict(AWPY_SIDE, default=None),
        ct_team_key=pl.col("round_num").replace_strict(ct_team, default=None, return_dtype=pl.String),
    )
    r = r.with_columns(
        winner_team_key=pl.when(pl.col("winner_side") == "CT")
        .then(pl.col("ct_team_key"))
        .when(pl.col("winner_side") == "T")
        .then(pl.when(pl.col("ct_team_key") == "A").then(pl.lit("B")).otherwise(pl.lit("A")))
        .otherwise(None)
    )
    r = r.with_columns(
        score_a_before=(pl.col("winner_team_key") == "A").cast(pl.Int32).cum_sum().shift(1, fill_value=0),
        score_b_before=(pl.col("winner_team_key") == "B").cast(pl.Int32).cum_sum().shift(1, fill_value=0),
        half=(pl.col("ct_team_key") != pl.col("ct_team_key").shift(1)).fill_null(True).cast(pl.Int32).cum_sum(),
        is_overtime=pl.col("round_num") > max_rounds,
    )
    in_round = kills_r.join(r.select("round_num", "end_tick"), on="round_num").filter(
        pl.col("tick") <= pl.col("end_tick")
    )
    deaths = in_round.group_by("round_num").agg(
        t_deaths=(pl.col("victim_side") == "terrorist").sum().cast(pl.Int32),
        ct_deaths=(pl.col("victim_side") == "counter-terrorist").sum().cast(pl.Int32),
    )
    plants = (
        (
            bomb_r.join(r.select("round_num", "end_tick"), on="round_num")
            .filter((pl.col("event") == "finish_plant") & (pl.col("tick") <= pl.col("end_tick")))
            .group_by("round_num")
            .agg(bomb_planted=pl.lit(True))
        )
        if bomb_r.height
        else pl.DataFrame(schema={"round_num": pl.Int32, "bomb_planted": pl.Boolean})
    )
    r = (
        r.join(deaths, on="round_num", how="left")
        .join(plants, on="round_num", how="left")
        .with_columns(
            pl.col("t_deaths").fill_null(0), pl.col("ct_deaths").fill_null(0), pl.col("bomb_planted").fill_null(False)
        )
    )
    return r.select(
        "round_num",
        "start_tick",
        "freeze_end_tick",
        "end_tick",
        "official_end_tick",
        "winner_side",
        "winner_team_key",
        pl.col("reason_name").alias("reason"),
        pl.col("reason").alias("reason_code"),
        "ct_team_key",
        "score_a_before",
        "score_b_before",
        "half",
        "is_overtime",
        pl.col("is_knife_round").alias("is_knife"),
        "bomb_planted",
        "t_deaths",
        "ct_deaths",
        pl.col("source") if "source" in r.columns else pl.lit("awpy").alias("source"),
        pl.col("demo_round") if "demo_round" in r.columns else pl.lit(None, dtype=pl.Int32).alias("demo_round"),
    )


# --- economy -------------------------------------------------------------------------------------------------


def sample_ticks(raw_rounds: pl.DataFrame) -> pl.DataFrame:
    """The ticks at which economy fields are sampled, one row per (round_num, label).

    s1 = just after freeze start, fe = freeze end, e0 = last tick before the round is decided,
    e1 = the round-end tick (win/loss payment), oe = last tick before the official end (after the post-round
    payment; missing for the last round of a match).
    """
    rows = []
    for rn, st, fe, en, oe in raw_rounds.select(
        "round_num", "start_tick", "freeze_end_tick", "end_tick", "official_end_tick"
    ).iter_rows():
        if st is not None:
            rows.append((rn, "s1", st + 1))
        if fe is not None:
            rows.append((rn, "fe", fe))
        rows.append((rn, "e0", en - 1))
        rows.append((rn, "e1", en))
        if oe is not None and oe - 1 > en:
            rows.append((rn, "oe", oe - 1))
    return pl.DataFrame(rows, schema={"round_num": pl.Int32, "label": pl.String, "tick": pl.Int32}, orient="row")


def canonical_item(item: str | None, defindex: int | None, prices: PriceTable) -> str | None:
    """StratMax's item name for an item_pickup entry.

    The event reports some items under a shared name (M4A1-S as "m4a1", USP-S as "hkp2000", incendiary as
    "incgrenade"); the definition index from config/item_prices.yaml tells them apart.
    """
    return prices.name(defindex) or item


def _match_items(amount: int, items: list[str], prices: PriceTable) -> list[tuple[str, int]] | None:
    """Pick the pickups (and their prices) that add up to the money spent on one tick."""
    options: list[list[tuple[str, int]]] = []
    for it in items:
        price = prices.price(it)
        opts = [(it, price)] if price is not None else []
        if it == "vesthelm" and prices.price("helmet") is not None:
            opts.append(("helmet", prices.price("helmet")))  # helmet upgrade when the vest is already owned
        options.append(opts)
    best: list[tuple[str, int]] | None = None

    def walk(i: int, chosen: list[tuple[str, int]], total: int) -> None:
        nonlocal best
        if best is not None or total > amount:
            return
        if i == len(options):
            if total == amount and chosen:
                best = list(chosen)
            return
        for opt in options[i]:
            walk(i + 1, [*chosen, opt], total + opt[1])
        walk(i + 1, chosen, total)  # this pickup was not part of the purchase (e.g. a dropped weapon)

    if len(options) <= 8:
        walk(0, [], 0)
    return best


def reconstruct_purchases(
    spend: pl.DataFrame, pickups: pl.DataFrame, raw_rounds: pl.DataFrame, prices: PriceTable
) -> pl.DataFrame:
    """Purchases and refunds from changes in `cash_spent_this_round`, named by the same-tick `item_pickup` event.

    Measured on the three test demos (D-025): ≥98 % of spending increases have a pickup event on the same tick.
    The rest are re-buys after a sell-back; they are kept with their amount and a price-based guess (or no item).
    Decreases that do not reset the counter to zero are refunds (selling an item back during buy time).
    """
    spend = assign_round(spend, raw_rounds).join(
        round_bounds(raw_rounds).select("round_num", "bound"), on="round_num", how="left"
    )
    pk = pickups.filter(~pl.col("item").is_in(["knife", "c4"])).with_columns(
        item=pl.struct("item", "defindex").map_elements(
            lambda s: canonical_item(s["item"], s["defindex"], prices), return_dtype=pl.String
        )
    )
    by_key: dict[tuple[int, int], list[str]] = {}
    for t, sid, it in pk.select("tick", "steamid", "item").iter_rows():
        by_key.setdefault((int(t), int(sid)), []).append(it)
    unique_price = {}
    for name, price in prices.prices.items():
        unique_price.setdefault(price, []).append(name)
    rows = []
    bought: dict[tuple[int, int], list[tuple[str | None, int]]] = {}  # still-owned purchases this round
    refunded: dict[tuple[int, int], list[tuple[str | None, int]]] = {}  # sold back this round
    for rn, t, sid, after, delta, bound in (
        spend.sort("steamid", "tick")
        .select("round_num", "tick", "steamid", "spent_after", "delta", "bound")
        .iter_rows()
    ):
        key = (int(rn), int(sid))
        if delta < 0 and after == 0 and bound is not None and t - bound <= 2:
            continue  # round start: the counter resets
        if delta < 0:
            # A sell-back. Name it after the latest purchase of that price that has not been refunded yet.
            owned = bought.setdefault(key, [])
            idx = next((i for i in range(len(owned) - 1, -1, -1) if owned[i][1] == -delta), None)
            if idx is not None:
                name = owned.pop(idx)[0]
            else:
                guess = unique_price.get(-delta, [])
                name = guess[0] if len(guess) == 1 else None
            refunded.setdefault(key, []).append((name, -int(delta)))
            rows.append((rn, sid, t, name, int(delta), "refund"))
            continue
        matched = _match_items(int(delta), by_key.get((int(t), int(sid)), []), prices)
        if matched:
            rows.extend((rn, sid, t, it, price, "pickup_match") for it, price in matched)
            bought.setdefault(key, []).extend(matched)
        else:
            # No pickup event: seen after a sell-back (the item is bought again). Name it after that refund.
            back = refunded.get(key, [])
            idx = next((i for i in range(len(back) - 1, -1, -1) if back[i][1] == delta), None)
            if idx is not None:
                name = back.pop(idx)[0]
            else:
                guess = unique_price.get(int(delta), [])
                name = guess[0] if len(guess) == 1 else None
            rows.append((rn, sid, t, name, int(delta), "spend_only"))
            bought.setdefault(key, []).append((name, int(delta)))
    df = pl.DataFrame(
        rows,
        schema={
            "round_num": pl.Int32,
            "steamid": pl.UInt64,
            "tick": pl.Int32,
            "item": pl.String,
            "price": pl.Int32,
            "source": pl.String,
        },
        orient="row",
    )
    return df.sort("round_num", "steamid", "tick").with_columns(
        seq=pl.int_range(pl.len()).over("round_num", "steamid").cast(pl.Int32)
    )


def _at(labels: pl.DataFrame, samples: pl.DataFrame, label: str, cols: list[str]) -> pl.DataFrame:
    return (
        labels.filter(pl.col("label") == label)
        .join(samples, on="tick")
        .select("round_num", "steamid", *[pl.col(c).alias(f"{c}_{label}") for c in cols])
    )


def build_player_rounds(
    raw_rounds: pl.DataFrame,
    samples: pl.DataFrame,
    teams: pl.DataFrame,
    kills_r: pl.DataFrame,
    purchases: pl.DataFrame,
    prices: PriceTable,
) -> pl.DataFrame:
    labels = sample_ticks(raw_rounds)
    samples = samples.with_columns(pl.col("steamid").cast(pl.UInt64), pl.col("tick").cast(pl.Int32))
    base = teams.select("round_num", "steamid", "side", "team_key")
    fe = _at(labels, samples, "fe", ["start_balance", "balance", "current_equip_value", "round_start_equip_value"])
    s1 = _at(labels, samples, "s1", ["balance", "armor_value", "has_helmet", "has_defuser"])
    e0 = _at(labels, samples, "e0", ["balance", "cash_spent_this_round", "is_alive"])
    e1 = _at(labels, samples, "e1", ["balance"])
    oe = _at(labels, samples, "oe", ["balance"])
    pr = base
    for part in (fe, s1, e0, e1, oe):
        pr = pr.join(part, on=["round_num", "steamid"], how="left")
    pr = pr.with_columns(
        money_start=pl.coalesce("start_balance_fe", "balance_s1"),
        money_spent=pl.col("cash_spent_this_round_e0"),
        money_freeze_end=pl.col("balance_fe"),
        money_before_end=pl.col("balance_e0"),
    ).with_columns(
        in_round_income=pl.col("money_before_end") - pl.col("money_start") + pl.col("money_spent"),
        round_end_payment=pl.col("balance_e1") - pl.col("balance_e0"),
        post_round_payment=pl.col("balance_oe") - pl.col("balance_e1"),
        money_end=pl.coalesce("balance_oe", "balance_e1"),
        equip_value_round_start=pl.col("round_start_equip_value_fe"),
        equip_value_freeze_end=pl.col("current_equip_value_fe"),
        armor_start=pl.col("armor_value_s1"),
        helmet_start=pl.col("has_helmet_s1"),
        kit_start=pl.col("has_defuser_s1"),
        survived=pl.col("is_alive_e0"),
    )

    # Kills (enemy kills only) and deaths up to the round-end tick.
    k = kills_r.join(raw_rounds.select("round_num", "end_tick"), on="round_num").filter(
        pl.col("tick") <= pl.col("end_tick")
    )
    kc = (
        k.filter(pl.col("attacker_side") != pl.col("victim_side"))
        .group_by("round_num", pl.col("attacker_steamid").cast(pl.UInt64).alias("steamid"))
        .agg(kills=pl.len().cast(pl.Int32))
    )
    dc = k.group_by("round_num", pl.col("victim_steamid").cast(pl.UInt64).alias("steamid")).agg(
        deaths=pl.len().cast(pl.Int32)
    )
    pr = pr.join(kc, on=["round_num", "steamid"], how="left").join(dc, on=["round_num", "steamid"], how="left")
    pr = pr.with_columns(pl.col("kills").fill_null(0), pl.col("deaths").fill_null(0))

    # Inventory at freeze start (carried over from the previous round, or the default loadout). Knives and
    # unknown items are left out; names come from the definition indexes in config/item_prices.yaml.
    s1_inv = _at(labels, samples, "s1", ["inventory_as_ids"]) if "inventory_as_ids" in samples.columns else None
    if s1_inv is not None:
        inv_rows = []
        for rn, sid, ids in s1_inv.iter_rows():
            names = [n for n in (prices.name(int(i)) for i in (ids or [])) if n]
            primary = next((n for n in names if prices.slots.get(n) == "primary"), None)
            inv_rows.append((rn, sid, names, primary))
        inv = pl.DataFrame(
            inv_rows,
            schema={
                "round_num": pl.Int32,
                "steamid": pl.UInt64,
                "inventory_start": pl.List(pl.String),
                "primary_start": pl.String,
            },
            orient="row",
        )
        pr = pr.join(inv, on=["round_num", "steamid"], how="left")
    else:
        pr = pr.with_columns(inventory_start=pl.lit(None, pl.List(pl.String)), primary_start=pl.lit(None, pl.String))

    # Armor / kit bought and whether every dollar spent is accounted for by named purchases.
    agg = purchases.group_by("round_num", "steamid").agg(
        purchase_total=pl.col("price").sum().cast(pl.Int32),
        unnamed=(pl.col("item").is_null()).sum().cast(pl.Int32),
        armor_items=pl.col("item").filter(pl.col("item").is_in(["vest", "vesthelm", "helmet"]) & (pl.col("price") > 0)),
        kit=pl.col("item").filter((pl.col("item") == "defuser") & (pl.col("price") > 0)).len() > 0,
    )
    pr = pr.join(agg, on=["round_num", "steamid"], how="left").with_columns(
        pl.col("purchase_total").fill_null(0), pl.col("unnamed").fill_null(0), pl.col("kit").fill_null(False)
    )
    pr = pr.with_columns(
        armor_bought=pl.when(pl.col("armor_items").list.contains("vesthelm"))
        .then(pl.lit("vesthelm"))
        .when(pl.col("armor_items").list.contains("vest") & pl.col("armor_items").list.contains("helmet"))
        .then(pl.lit("vesthelm"))
        .when(pl.col("armor_items").list.contains("vest"))
        .then(pl.lit("vest"))
        .when(pl.col("armor_items").list.contains("helmet"))
        .then(pl.lit("helmet"))
        .otherwise(pl.lit("none")),
        kit_bought=pl.col("kit"),
        unexplained_spend=(pl.col("money_spent") - pl.col("purchase_total")).cast(pl.Int32),
    ).with_columns(
        spend_explained=pl.col("unexplained_spend") == 0,
        unnamed_purchases=pl.col("unnamed"),
    )
    cols = [
        "round_num",
        "steamid",
        "side",
        "team_key",
        "money_start",
        "money_spent",
        "money_freeze_end",
        "in_round_income",
        "money_before_end",
        "round_end_payment",
        "post_round_payment",
        "money_end",
        "equip_value_round_start",
        "equip_value_freeze_end",
        "armor_start",
        "helmet_start",
        "kit_start",
        "armor_bought",
        "kit_bought",
        "spend_explained",
        "unexplained_spend",
        "unnamed_purchases",
        "inventory_start",
        "primary_start",
        "survived",
        "kills",
        "deaths",
    ]
    return pr.select(cols).sort("round_num", "team_key", "steamid")


def _mode(values: list[int]) -> int | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return Counter(vals).most_common(1)[0][0]


def build_team_rounds(player_rounds: pl.DataFrame, rounds: pl.DataFrame) -> pl.DataFrame:
    g = player_rounds.group_by("round_num", "team_key").agg(
        side=pl.col("side").first(),
        players=pl.len().cast(pl.Int32),
        money_start_total=pl.col("money_start").sum().cast(pl.Int32),
        money_spent_total=pl.col("money_spent").sum().cast(pl.Int32),
        equip_value_freeze_end_total=pl.col("equip_value_freeze_end").sum().cast(pl.Int32),
        _rep=pl.col("round_end_payment"),
        _prp=pl.col("post_round_payment"),
    )
    g = g.with_columns(
        round_end_payment=pl.col("_rep").map_elements(lambda s: _mode(list(s)), return_dtype=pl.Int32),
        post_round_payment=pl.col("_prp").map_elements(lambda s: _mode(list(s)), return_dtype=pl.Int32),
    ).drop("_rep", "_prp")
    g = (
        g.join(rounds.select("round_num", "winner_team_key"), on="round_num", how="left")
        .with_columns(won=pl.col("team_key") == pl.col("winner_team_key"))
        .drop("winner_team_key")
    )
    return g.sort("round_num", "team_key")


def economy_checks(
    rounds: pl.DataFrame,
    player_rounds: pl.DataFrame,
    kills_r: pl.DataFrame,
    bomb_r: pl.DataFrame,
    rules: EconomyRules,
    max_rounds: int,
) -> pl.DataFrame:
    """Check every money change against the resolved rules (analytics.economy, D-084). Failures are data."""
    from stratmax.analytics.economy import money_checks

    return money_checks(rounds, player_rounds, kills_r, bomb_r, rules, max_rounds)


# --- inputs ----------------------------------------------------------------------------------------------------


def input_coverage(ticks: pl.DataFrame, inputs: pl.DataFrame, raw_rounds: pl.DataFrame) -> pl.DataFrame:
    """Share of a player's alive, live-play ticks (freeze end → round end) that have a user command."""
    live = raw_rounds.select("round_num", pl.col("freeze_end_tick").cast(pl.Int32), pl.col("end_tick").cast(pl.Int32))
    live = live.filter(pl.col("freeze_end_tick").is_not_null()).sort("freeze_end_tick")
    alive = (
        ticks.filter(pl.col("is_alive"))
        .select("tick", "steamid")
        .sort("tick")
        .join_asof(live, left_on="tick", right_on="freeze_end_tick", strategy="backward")
        .filter(pl.col("round_num").is_not_null() & (pl.col("tick") <= pl.col("end_tick")))
        .select("round_num", "tick", "steamid")
    )
    has = inputs.select("tick", "steamid").unique().with_columns(has=pl.lit(True))
    cov = (
        alive.join(has, on=["tick", "steamid"], how="left")
        .group_by("round_num", "steamid")
        .agg(input_coverage=(pl.col("has").fill_null(False).sum() / pl.len()).cast(pl.Float64))
    )
    return cov


def history_window_ticks(event_ticks: list[int], window: int) -> list[int]:
    out: set[int] = set()
    for t in event_ticks:
        out.update(range(t - window, t + window + 1))
    return sorted(x for x in out if x >= 0)


# --- identity ---------------------------------------------------------------------------------------------------


def fingerprint(map_name: str, steamids: list[int], rounds: pl.DataFrame, max_rounds: int) -> str:
    """Content-only match identity (D-008): the demo header has no date and file names are unreliable."""
    seq = ";".join(f"{w}:{r}" for w, r in rounds.sort("round_num").select("winner_side", "reason").iter_rows())
    ids = ",".join(str(s) for s in sorted(set(int(x) for x in steamids)))
    payload = f"{map_name}|{ids}|{seq}|{max_rounds}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def match_id_from_fingerprint(fp: str) -> str:
    return f"m_{fp[:16]}"


def shared_players(a: list[int], b: list[int]) -> int:
    return len(set(a) & set(b))
