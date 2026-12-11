"""Team habits (Phase 3c, D-066): setups and stacks, site split, execute composition, retake vs save.

Definitions (all from stored positions every 0.25 s, bomb events, kills and damage; provisional, tuned with the owner):
- setup: where each alive team member stood `setup_seconds` after freeze end (20 s by default, as for players);
  a team's formation is how many players stood in each area (zone file `area:`), e.g. "A2 B2 ramp1".
- stack: 3 or more CTs in the same bombsite area (A or B) at setup time.
- site hit (T side): the bombsite where the bomb was planted; without a plant, the first bombsite that two team
  members stood on (bombsite zones only). Hit time = when the second player reached that site (or the plant, if no
  entry was seen first).
- execute: for a site hit, how many team members were on that site within 10 s of the hit and which grenades the
  team threw in the 15 s before it (up to 2 s after).
- retake vs save (CT side, rounds with a plant): "retake" when a CT of the team who was alive at the plant stood on
  the planted bombsite or damaged a T after it; "save" when none did and at least one survived; "caught" when all
  died after the plant without either (hunted down); "nobody alive" when all were dead at the plant. Read it with the
  man advantage at the plant.
Functions are pure and take polars frames.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import polars as pl

from stratmax.analytics.buy_types import FULL_BUY_TYPES

KEYS = ["match_id", "round_num"]
SITES = ("A", "B")
STACK_MIN = 3
EXECUTE_ON_SITE_S = 10.0
EXECUTE_UTILITY_BEFORE_S = 15.0
EXECUTE_UTILITY_AFTER_S = 2.0


def setup_snapshot(zs: pl.DataFrame, setup_seconds: float) -> pl.DataFrame:
    """Each player's zone at the first sample at or after `setup_seconds` (alive players only).

    zs: match_id, round_num, steamid, team_key, side, tick, seconds, zone
    """
    return (
        zs.filter((pl.col("seconds") >= setup_seconds) & pl.col("zone").is_not_null())
        .sort("tick")
        .group_by(*KEYS, "steamid", maintain_order=True)
        .first()
        .select(*KEYS, "team_key", "side", "steamid", "zone")
    )


def _formation_text(counts: dict[str, int], order: list[str]) -> str:
    parts = [f"{a}{counts[a]}" for a in order if counts.get(a)]
    return " ".join(parts) if parts else "-"


def formations(snap: pl.DataFrame, area_of: dict[str, str]) -> pl.DataFrame:
    """Per (match, round, team): alive players at setup time, their zones, the area formation and any stack."""
    rows = []
    order_pref = ["A", "B", "mid", "ramp", "outside", "ct_side", "t_side"]
    for (mid, rn, tk, side), g in snap.group_by([*KEYS, "team_key", "side"]):
        zones = sorted(g["zone"].to_list())
        counts: dict[str, int] = {}
        for z in zones:
            a = area_of.get(z, "other")
            counts[a] = counts.get(a, 0) + 1
        order = [a for a in order_pref if a in counts] + sorted(a for a in counts if a not in order_pref)
        stack = next((s for s in SITES if counts.get(s, 0) >= STACK_MIN), None)
        rows.append((mid, rn, tk, side, len(zones), zones, _formation_text(counts, order), stack))
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "team_key": pl.String,
            "side": pl.String,
            "alive_at_setup": pl.Int64,
            "zones": pl.List(pl.String),
            "formation": pl.String,
            "stack": pl.String,
        },
        orient="row",
    )


def site_entries(zs: pl.DataFrame, site_of: dict[str, str]) -> pl.DataFrame:
    """Per (match, round, team, site): seconds/tick when the second team member first stood on that bombsite."""
    on = zs.filter(pl.col("zone").is_in(list(site_of))).with_columns(
        site=pl.col("zone").replace_strict(site_of, default=None, return_dtype=pl.String)
    )
    first = on.group_by(*KEYS, "team_key", "site", "steamid").agg(
        seconds=pl.col("seconds").min(), tick=pl.col("tick").min()
    )
    second = (
        first.sort("seconds")
        .group_by(*KEYS, "team_key", "site", maintain_order=True)
        .agg(
            players=pl.len(),
            seconds=pl.col("seconds").get(1, null_on_oob=True),
            tick=pl.col("tick").get(1, null_on_oob=True),
        )
        .filter(pl.col("seconds").is_not_null())
    )
    return second.select(*KEYS, "team_key", "site", "seconds", "tick")


def site_hits(
    t_rounds: pl.DataFrame, plants: pl.DataFrame, entries: pl.DataFrame, tick_info: pl.DataFrame
) -> pl.DataFrame:
    """Per T round of the team: hit site, how it was found (plant / entry / none) and the hit time.

    t_rounds: match_id, round_num, team_key (rounds where the team was T)
    plants: match_id, round_num, tick, bombsite (finish_plant events)
    entries: from `site_entries`
    tick_info: match_id, round_num, freeze_end_tick, tick_rate
    """
    p = (
        plants.sort("tick")
        .group_by(KEYS, maintain_order=True)
        .first()
        .select(*KEYS, plant_tick="tick", plant_site="bombsite")
    )
    t = t_rounds.select(*KEYS, "team_key").join(p, on=KEYS, how="left").join(tick_info, on=KEYS, how="left")
    e = (
        entries.sort("seconds", "site")  # two sites reached on one tick: by name (D-150)
        .group_by(*KEYS, "team_key", maintain_order=True)
        .agg(
            first_site=pl.col("site").first(),
            first_s=pl.col("seconds").first(),
            sites=pl.col("site"),
            secs=pl.col("seconds"),
        )
    )
    t = t.join(e, on=[*KEYS, "team_key"], how="left")
    t = t.with_columns(plant_s=(pl.col("plant_tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate"))
    rows = []
    for r in t.iter_rows(named=True):
        site, source, secs = None, "none", None
        if r["plant_site"]:
            site, source, secs = r["plant_site"], "plant", r["plant_s"]
            if r["sites"]:
                at = [s for st, s in zip(r["sites"], r["secs"], strict=True) if st == site]
                if at and (secs is None or at[0] <= secs):
                    secs = at[0]
        elif r["first_site"]:
            site, source, secs = r["first_site"], "entry", r["first_s"]
        rows.append((r["match_id"], r["round_num"], r["team_key"], site, source, secs))
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "team_key": pl.String,
            "hit_site": pl.String,
            "hit_source": pl.String,
            "hit_seconds": pl.Float64,
        },
        orient="row",
    )


def execute_composition(
    hits: pl.DataFrame, zs: pl.DataFrame, throws: pl.DataFrame, site_of: dict[str, str]
) -> pl.DataFrame:
    """For rounds with a hit: players on that site within 10 s of the hit and grenades thrown around it.

    zs: the team's samples (match_id, round_num, steamid, team_key, seconds, zone)
    throws: the team's throws with match_id, round_num, team_key, seconds, type
    """
    h = hits.filter(pl.col("hit_site").is_not_null() & pl.col("hit_seconds").is_not_null())
    if h.height == 0:
        return pl.DataFrame()
    on = (
        zs.with_columns(
            site=pl.col("zone").replace_strict(site_of, default=None, return_dtype=pl.String),
            round_num=pl.col("round_num").cast(pl.Int64),
        )
        .join(h, on=[*KEYS, "team_key"])
        .filter(
            (pl.col("site") == pl.col("hit_site"))
            & (pl.col("seconds") >= pl.col("hit_seconds") - 0.5)
            & (pl.col("seconds") <= pl.col("hit_seconds") + EXECUTE_ON_SITE_S)
        )
        .group_by(*KEYS, "team_key")
        .agg(players_on_site=pl.col("steamid").n_unique())
    )
    util = (
        throws.with_columns(pl.col("round_num").cast(pl.Int64))
        .join(h, on=[*KEYS, "team_key"])
        .filter(
            (pl.col("seconds") >= pl.col("hit_seconds") - EXECUTE_UTILITY_BEFORE_S)
            & (pl.col("seconds") <= pl.col("hit_seconds") + EXECUTE_UTILITY_AFTER_S)
        )
        .group_by(*KEYS, "team_key")
        .agg(
            smokes=(pl.col("type") == "smoke").sum(),
            flashes=(pl.col("type") == "flashbang").sum(),
            molotovs=(pl.col("type") == "molotov").sum(),
            he=(pl.col("type") == "he").sum(),
        )
    )
    out = h.join(on, on=[*KEYS, "team_key"], how="left").join(util, on=[*KEYS, "team_key"], how="left")
    return out.with_columns(
        [pl.col(c).fill_null(0).cast(pl.Int64) for c in ("players_on_site", "smokes", "flashes", "molotovs", "he")]
    )


def post_plant(
    ct_rounds: pl.DataFrame,
    plants: pl.DataFrame,
    player_rounds: pl.DataFrame,
    kills: pl.DataFrame,
    damages: pl.DataFrame,
    rounds: pl.DataFrame,
    zs: pl.DataFrame | None = None,
    site_of: dict[str, str] | None = None,
) -> pl.DataFrame:
    """Per planted round where the team was CT: alive players at the plant and whether they retook or saved.

    ct_rounds: match_id, round_num, team_key; plants: match_id, round_num, tick
    player_rounds: match_id, round_num, steamid, team_key
    kills: match_id, round_num, tick, attacker_steamid, victim_steamid (server slays removed)
    damages: match_id, round_num, tick, attacker_steamid, victim_steamid
    rounds: match_id, round_num, end_tick, winner_team_key
    """
    p = (
        plants.sort("tick")
        .group_by(KEYS, maintain_order=True)
        .first()
        .select(*KEYS, plant_tick="tick", plant_site="bombsite")
    )
    base = (
        ct_rounds.select(*KEYS, "team_key")
        .join(p, on=KEYS)
        .join(rounds.select(*KEYS, "end_tick", "winner_team_key"), on=KEYS, how="left")
    )
    if base.height == 0:
        return pl.DataFrame()
    pr = player_rounds.select(*KEYS, pl.col("steamid").cast(pl.UInt64), "team_key")
    deaths = kills.select(*KEYS, "tick", steamid=pl.col("victim_steamid").cast(pl.UInt64)).filter(
        pl.col("steamid").is_not_null()
    )
    first_death = deaths.group_by(*KEYS, "steamid").agg(death_tick=pl.col("tick").min())
    people = pr.join(first_death, on=[*KEYS, "steamid"], how="left").join(
        base.select(*KEYS, "plant_tick", "end_tick"), on=KEYS
    )
    people = people.with_columns(
        alive_at_plant=pl.col("death_tick").is_null() | (pl.col("death_tick") > pl.col("plant_tick")),
        alive_at_end=pl.col("death_tick").is_null() | (pl.col("death_tick") > pl.col("end_tick")),
    )
    team_of = pr.rename({"steamid": "sid", "team_key": "tk"})
    d = (
        damages.select(
            *KEYS, "tick", a=pl.col("attacker_steamid").cast(pl.UInt64), v=pl.col("victim_steamid").cast(pl.UInt64)
        )
        .join(team_of.rename({"sid": "a", "tk": "a_team"}), on=[*KEYS, "a"], how="left")
        .join(team_of.rename({"sid": "v", "tk": "v_team"}), on=[*KEYS, "v"], how="left")
        .filter(
            pl.col("a_team").is_not_null() & pl.col("v_team").is_not_null() & (pl.col("a_team") != pl.col("v_team"))
        )
        .join(base.select(*KEYS, "plant_tick", "end_tick"), on=KEYS)
        .filter((pl.col("tick") > pl.col("plant_tick")) & (pl.col("tick") <= pl.col("end_tick")))
    )
    # a CT "went in" after the plant when they damaged a T or stood on the planted bombsite
    hit_t = d.select(*KEYS, steamid="a").unique().with_columns(went_in=pl.lit(True))
    hurt = d.select(*KEYS, steamid="v").unique().with_columns(was_hit=pl.lit(True))
    parts = [hit_t]
    if zs is not None and zs.height and site_of:
        on_site = (
            zs.select(*KEYS, pl.col("steamid").cast(pl.UInt64), "tick", "zone")
            .with_columns(
                pl.col("round_num").cast(pl.Int64),
                site=pl.col("zone").replace_strict(site_of, default=None, return_dtype=pl.String),
            )
            .join(base.select(*KEYS, "plant_tick", "end_tick", "plant_site"), on=KEYS)
            .filter(
                (pl.col("site") == pl.col("plant_site"))
                & (pl.col("tick") > pl.col("plant_tick"))
                & (pl.col("tick") <= pl.col("end_tick"))
            )
            .select(*KEYS, "steamid")
            .unique()
            .with_columns(went_in=pl.lit(True))
        )
        parts.append(on_site)
    went = pl.concat(parts).unique([*KEYS, "steamid"])
    people = (
        people.join(went, on=[*KEYS, "steamid"], how="left")
        .join(hurt, on=[*KEYS, "steamid"], how="left")
        .with_columns(pl.col("went_in").fill_null(False), pl.col("was_hit").fill_null(False))
    )
    rows = []
    for r in base.iter_rows(named=True):
        key = (r["match_id"], r["round_num"])
        g = people.filter((pl.col("match_id") == key[0]) & (pl.col("round_num") == key[1]))
        ours = g.filter(pl.col("team_key") == r["team_key"])
        theirs = g.filter(pl.col("team_key") != r["team_key"])
        ct_alive = int(ours["alive_at_plant"].sum())
        t_alive = int(theirs["alive_at_plant"].sum())
        mine_alive = ours.filter(pl.col("alive_at_plant"))
        if ct_alive == 0:
            decision = "nobody_alive"
        elif bool(mine_alive["went_in"].any()):
            decision = "retake"
        elif bool(mine_alive["alive_at_end"].any()):
            decision = "save"
        else:
            decision = "caught"  # all died after the plant without reaching the site or hurting a T
        rows.append((key[0], key[1], r["team_key"], ct_alive, t_alive, decision, r["winner_team_key"] == r["team_key"]))
    return pl.DataFrame(
        rows,
        schema={
            "match_id": pl.String,
            "round_num": pl.Int64,
            "team_key": pl.String,
            "ct_alive": pl.Int64,
            "t_alive": pl.Int64,
            "decision": pl.String,
            "won": pl.Boolean,
        },
        orient="row",
    )


# --- summaries ---------------------------------------------------------------------------------------------------


def _share(n: int, total: int) -> float | None:
    return round(n / total, 3) if total else None


def summarize_setups(form: pl.DataFrame, level: Callable[[str, int], str], top: int = 5) -> dict[str, Any]:
    """Formations from rounds where the whole team was alive at setup time (`full_team` column), plus how often
    each zone was held by at least one player."""
    out: dict[str, Any] = {}
    for side in ("CT", "T"):
        g_all = form.filter(pl.col("side") == side)
        g = g_all.filter(pl.col("full_team")) if "full_team" in g_all.columns else g_all
        n = g.height
        if g_all.height == 0:
            continue
        presence = (
            g_all.explode("zones")
            .unique(["match_id", "round_num", "zones"])
            .group_by("zones")
            .agg(rounds=pl.len())
            .sort("rounds", "zones", descending=[True, False])
        )
        common = g.group_by("formation").agg(rounds=pl.len()).sort("rounds", "formation", descending=[True, False])
        zone_sets = (
            g.with_columns(key=pl.col("zones").list.join(", "))
            .group_by("key")
            .agg(rounds=pl.len())
            .sort("rounds", "key", descending=[True, False])
        )
        entry: dict[str, Any] = {
            "rounds": n,
            "rounds_with_someone_dead_before_setup": g_all.height - n,
            "confidence": level("rounds", n),
            "zones_held": [
                {"zone": z, "rounds": int(k), "share": _share(int(k), g_all.height)}
                for z, k in presence.head(10).rows()
            ],
            "formations": [
                {"formation": f, "rounds": int(k), "share": _share(int(k), n)} for f, k in common.head(top).rows()
            ],
            "exact_setups": [
                {"zones": z.split(", "), "rounds": int(k), "share": _share(int(k), n)}
                for z, k in zone_sets.head(top).rows()
            ],
        }
        if side == "CT":
            stacks = {s: int((g["stack"] == s).sum()) for s in SITES}
            entry["stacks"] = {
                s: {"rounds": k, "share": _share(k, n), "confidence": level("rounds", n)} for s, k in stacks.items()
            }
        out[side] = entry
    return out


def summarize_site_split(hits: pl.DataFrame, buys: pl.DataFrame, level: Callable[[str, int], str]) -> dict[str, Any]:
    h = hits.join(buys.with_columns(pl.col("round_num").cast(pl.Int64)), on=[*KEYS, "team_key"], how="left")

    def block(g: pl.DataFrame) -> dict[str, Any]:
        n = g.height
        counts = {k or "no_hit": int(v) for k, v in g.group_by("hit_site").len().rows()}
        return {
            "rounds": n,
            "confidence": level("rounds", n),
            **{s: {"rounds": counts.get(s, 0), "share": _share(counts.get(s, 0), n)} for s in (*SITES, "no_hit")},
            "found_by": {k: int(v) for k, v in g.group_by("hit_source").len().sort("hit_source").rows()},
        }

    by_buy = {}
    for bt in FULL_BUY_TYPES:
        g = h.filter(pl.col("buy_type") == bt)
        if g.height:
            by_buy[bt] = block(g)
    return {"all": block(h), "by_buy_type": by_buy}


def summarize_executes(ex: pl.DataFrame, level: Callable[[str, int], str]) -> dict[str, Any]:
    out = {}
    if ex.height == 0:
        return out
    for site in SITES:
        g = ex.filter(pl.col("hit_site") == site)
        n = g.height
        if n == 0:
            continue
        out[site] = {
            "rounds": n,
            "confidence": level("rounds", n),
            "hit_seconds_median": round(float(g["hit_seconds"].median()), 1),
            "players_on_site_median": float(g["players_on_site"].median()),
            "utility_per_hit": {k: round(float(g[k].mean()), 2) for k in ("smokes", "flashes", "molotovs", "he")},
            "players_on_site_counts": {
                str(k): int(v) for k, v in g.group_by("players_on_site").len().sort("players_on_site").rows()
            },
        }
    return out


def summarize_post_plant(pp: pl.DataFrame, level: Callable[[str, int], str]) -> dict[str, Any]:
    if pp.height == 0:
        return {}

    def block(g: pl.DataFrame) -> dict[str, Any]:
        n = g.height
        dec = {k: int(v) for k, v in g.group_by("decision").len().rows()}
        rt = g.filter(pl.col("decision") == "retake")
        return {
            "rounds": n,
            "confidence": level("rounds", n),
            "retake": {"rounds": dec.get("retake", 0), "share": _share(dec.get("retake", 0), n)},
            "save": {"rounds": dec.get("save", 0), "share": _share(dec.get("save", 0), n)},
            "caught": {"rounds": dec.get("caught", 0), "share": _share(dec.get("caught", 0), n)},
            "nobody_alive": dec.get("nobody_alive", 0),
            "retakes_won": {
                "rounds": int(rt["won"].sum()),
                "of": rt.height,
                "share": _share(int(rt["won"].sum()), rt.height),
                "confidence": level("events", rt.height),
            },
        }

    alive = pp.filter(pl.col("ct_alive") > 0)
    return {
        "all": block(pp),
        "with_man_advantage_or_even": block(alive.filter(pl.col("ct_alive") >= pl.col("t_alive")))
        if alive.filter(pl.col("ct_alive") >= pl.col("t_alive")).height
        else None,
        "outnumbered": block(alive.filter(pl.col("ct_alive") < pl.col("t_alive")))
        if alive.filter(pl.col("ct_alive") < pl.col("t_alive")).height
        else None,
    }


__all__ = [
    "execute_composition",
    "formations",
    "post_plant",
    "setup_snapshot",
    "site_entries",
    "site_hits",
    "summarize_executes",
    "summarize_post_plant",
    "summarize_setups",
    "summarize_site_split",
]
