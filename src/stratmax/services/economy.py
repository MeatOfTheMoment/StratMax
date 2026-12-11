"""Phase 5 economy services: money checks on stored matches, buy types and the owner's buy-type review sheet."""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics.economy import money_checks, round_flags
from stratmax.ingest.pipeline import insert_frame, store_ruleset
from stratmax.queries.load import _catalog_frame
from stratmax.services.core import App, resolve_match_id
from stratmax.settings.gamedata import load_economy_rules, resolve_economy_rules
from stratmax.storage import catalog


def _match_inputs(app: App, mid: str) -> dict[str, Any]:
    with catalog.read(app.layout, app.timeout) as con:
        m = con.execute("SELECT played_at, max_rounds, game_build FROM matches WHERE match_id = ?", [mid]).fetchall()[0]
        rounds = _catalog_frame(con, "rounds", [mid])
        pr = _catalog_frame(con, "player_rounds", [mid])
        convars = dict(con.execute("SELECT name, value FROM match_convars WHERE match_id = ?", [mid]).fetchall())
        arts = dict(con.execute("SELECT table_name, path FROM match_artifacts WHERE match_id = ?", [mid]).fetchall())
    tables = {}
    for t in ("kills", "bomb"):
        tables[t] = pl.read_parquet(app.layout.root / arts[t]) if t in arts else pl.DataFrame()
    if tables["kills"].height:  # FACEIT's removals after the match are not deaths (D-152)
        from stratmax.analytics.stats import mark_match_end_deaths

        tables["kills"] = mark_match_end_deaths(tables["kills"], rounds)
    return {
        "played_at": m[0],
        "max_rounds": int(m[1] or 24),
        "game_build": m[2] or "",
        "rounds": rounds,
        "player_rounds": pr,
        "convars": convars,
        **tables,
    }


def recheck(app: App, refs: list[str] | None = None) -> list[dict[str, Any]]:
    """Re-run the money checks on stored matches with the current config/economy_defaults.yaml (no re-parse).

    Stores the resolved ruleset and the checks, and returns per match how many checks passed and which rounds
    have money that the rules do not explain.
    """
    with catalog.read(app.layout, app.timeout) as con:
        ids = (
            [resolve_match_id(app, r) for r in refs]
            if refs
            else [r[0] for r in con.execute("SELECT match_id FROM matches ORDER BY played_at").fetchall()]
        )
    out = []
    for mid in ids:
        d = _match_inputs(app, mid)
        kills = d["kills"]
        if kills.height and "server_slay" in kills.columns:
            kills = kills.filter(~pl.col("server_slay").fill_null(False))
        rs = resolve_economy_rules(load_economy_rules(app.settings.config_dir, d["played_at"]), d["convars"])
        checks = money_checks(d["rounds"], d["player_rounds"], kills, d["bomb"], rs.rules, d["max_rounds"])
        failed = checks.filter(~pl.col("ok"))
        with catalog.write(app.layout, app.timeout) as con:
            con.execute("DELETE FROM economy_checks WHERE match_id = ?", [mid])
            insert_frame(con, "economy_checks", checks, match_id=mid)
            store_ruleset(con, rs, d["game_build"])
            con.execute(
                "UPDATE matches SET economy_ruleset_id = ?, economy_checks_total = ?, economy_checks_failed = ? "
                "WHERE match_id = ?",
                [rs.ruleset_id, checks.height, failed.height, mid],
            )
        flags = round_flags(checks).filter(~pl.col("explained"))
        out.append(
            {
                "match_id": mid,
                "ruleset_id": rs.ruleset_id,
                "overrides": rs.overrides,
                "checks": checks.height,
                "passed": checks.height - failed.height,
                "rounds": d["rounds"].filter(~pl.col("is_knife").fill_null(False)).height,
                "rounds_not_explained": [{"round": rn, "failed": list(f)} for rn, _ok, f in flags.iter_rows()],
                "failures": failed.select("round_num", "team_key", "check_name", "expected", "observed", "detail")
                .rename({"round_num": "round", "team_key": "team", "check_name": "check"})
                .to_dicts(),
            }
        )
    return out


# --- buy-type review (Phase 5a "done when": the owner agrees with >= 90 % of rounds on 2 demos) -------------------

REVIEW_COLUMNS = [
    "round",
    "cs2_round",
    "score",
    "team",
    "side",
    "buy_type",
    "equipment_per_player",
    "spent_per_player",
    "left_per_player",
    "players_bought",
    "players_saved",
    "mixed_buy",
    "loss_bonus_if_lost",
    "opponent_buy_type",
    "won",
    "money_explained",
    "your_call",
    "note",
]


def buy_review(app: App, ref: str, export: bool = False) -> dict[str, Any]:
    """Every round of one match with both teams' buy types and the money behind them.

    With export, also writes a CSV (data/exports/buy-review-<match>.csv) with an empty `your_call` column: write the
    buy type you would call it where you disagree, so the thresholds in config/buy_types.yaml can be checked.
    """
    from stratmax.analytics.economy import loss_levels
    from stratmax.queries.load import MatchFilter, load_frames, select_matches
    from stratmax.services.analysis import Analysis

    mid = resolve_match_id(app, ref)
    a = Analysis(app)
    matches = select_matches(app.layout, MatchFilter(scope="all", match_ids=(mid,)), app.timeout)
    fr = load_frames(app.layout, matches, (), app.timeout)
    buys = a.buy_rounds(fr)
    m = matches.row(0, named=True)
    with catalog.read(app.layout, app.timeout) as con:
        names = dict(con.execute("SELECT team_key, team_name FROM match_teams WHERE match_id = ?", [mid]).fetchall())
        convars = dict(con.execute("SELECT name, value FROM match_convars WHERE match_id = ?", [mid]).fetchall())
        checks = _catalog_frame(con, "economy_checks", [mid])
        played_at, max_rounds = con.execute(
            "SELECT played_at, max_rounds FROM matches WHERE match_id = ?", [mid]
        ).fetchall()[0]
    from stratmax.services.myteam import MyTeamView

    rec, _players = MyTeamView(app).recognise(matches)
    my_key = rec["my_team_key"].first() if rec.height else None
    mine = {"A": my_key == "A", "B": my_key == "B"}
    rs = resolve_economy_rules(load_economy_rules(app.settings.config_dir, played_at), convars)
    levels = {(rn, tk): amt for rn, tk, _lv, amt in loss_levels(fr.rounds, rs.rules, int(max_rounds or 24)).iter_rows()}
    unexplained = {(rn, tk) for rn, tk, ok in checks.select("round_num", "team_key", "ok").iter_rows() if not ok}
    rounds = {r["round_num"]: r for r in fr.rounds.iter_rows(named=True)}
    rows = []
    for b in buys.sort("round_num", "team_key").iter_rows(named=True):
        r = rounds[b["round_num"]]
        tk = b["team_key"]
        rows.append(
            {
                "round": b["round_num"],
                "cs2_round": r.get("demo_round"),
                "score": f"{r['score_a_before']}-{r['score_b_before']}",
                "team": names.get(tk) or f"team {tk}",
                "side": fr.team_rounds.filter((pl.col("round_num") == b["round_num"]) & (pl.col("team_key") == tk))[
                    "side"
                ].first(),
                "buy_type": b["buy_type"],
                "equipment_per_player": int(b["equipment_avg"]),
                "spent_per_player": int(b["spent_avg"]),
                "left_per_player": int(b["left_avg"]),
                "players_bought": b["players_bought"],
                "players_saved": b["players_saved"],
                "mixed_buy": b["mixed_buy"],
                "loss_bonus_if_lost": levels.get((b["round_num"], tk)),
                "opponent_buy_type": b["opp_buy_type"],
                "won": r["winner_team_key"] == tk,
                "money_explained": (b["round_num"], tk) not in unexplained,
                "your_call": "",
                "note": "",
            }
        )
    res: dict[str, Any] = {
        "match_id": mid,
        "map": m["map_name"],
        "teams": {k: {"name": v, "my_team": bool(mine.get(k))} for k, v in names.items()},
        "score": "A-B before the round (A = the team that started on CT)",
        "counts": buys.group_by("buy_type").len().sort("buy_type").rows(),
        "rows": rows,
        "how_to_review": (
            "For each row, write the buy type you would call it in your_call only where you disagree "
            "(pistol, bonus, full_eco, semi_eco, force, half_buy, full_buy). The goal is agreeing with 90 % of rows."
        ),
    }
    if export:
        out = app.layout.root / "exports" / f"buy-review-{mid}.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows, schema_overrides={"cs2_round": pl.Int32}).select(REVIEW_COLUMNS).write_csv(out)
        res["exported_to"] = str(out)
    return res


# --- buy decisions (Phase 5b, D-086) -----------------------------------------------------------------------------


def _match_rules(app: App, match_ids: list[str]) -> tuple[dict[str, Any], dict[str, int]]:
    """Resolved economy rules and max rounds per match."""
    if not match_ids:
        return {}, {}
    marks = ", ".join("?" for _ in match_ids)
    with catalog.read(app.layout, app.timeout) as con:
        info = con.execute(
            f"SELECT match_id, played_at, max_rounds FROM matches WHERE match_id IN ({marks})",  # noqa: S608
            match_ids,
        ).fetchall()
        cv = con.execute(
            f"SELECT match_id, name, value FROM match_convars WHERE match_id IN ({marks})",  # noqa: S608
            match_ids,
        ).fetchall()
    convars: dict[str, dict[str, str]] = {}
    for m, n, v in cv:
        convars.setdefault(m, {})[n] = v
    rules = {
        m: resolve_economy_rules(load_economy_rules(app.settings.config_dir, p), convars.get(m, {})).rules
        for m, p, _mx in info
    }
    return rules, {m: int(mx or 24) for m, _p, mx in info}


def economy_context(a, fr) -> dict[str, Any]:
    """Every team-round of the loaded matches with money, outcome and next round (analytics.decisions)."""
    from stratmax.analytics import decisions as D
    from stratmax.analytics.economy import loss_levels, with_overtime_money

    ids = fr.matches["match_id"].to_list()
    rules, max_rounds = _match_rules(a.app, ids)
    any_rules = next(iter(rules.values()))
    ot_max = int(any_rules.get("match", "overtime_max_rounds", 6))
    buys = a.buy_rounds(fr)
    pr = with_overtime_money(fr.player_rounds, fr.rounds, int(any_rules.v("match", "overtime_start_money")), ot_max)
    lv = pl.concat(
        [
            loss_levels(fr.rounds.filter(pl.col("match_id") == m), rules[m], max_rounds[m]).with_columns(
                match_id=pl.lit(m)
            )
            for m in ids
        ]
    )
    er = D.economy_rounds(buys, pr, fr.rounds, lv, max_rounds, ot_max)
    cfg = a.buy_settings.full
    sim = D.SimRules(
        win_reward=int(any_rules.v("round_win", "elimination")),
        max_money=int(any_rules.v("match", "max_money")),
        full_buy_money=cfg.full_buy_from,
        force_left=cfg.force_left_max // 2,
    )
    return {"er": er, "sim": sim, "rules": rules}


def buy_decisions(app: App, team: str = "my team", q=None) -> dict[str, Any]:
    """How a team's save/buy decisions turned out: win rates against each opponent buy, the next round's money and
    buy against the simulated other choice, damage to the opponent's economy, and saves vs retakes after a plant."""
    from stratmax.analytics import decisions as D
    from stratmax.analytics import team as T
    from stratmax.analytics.stats import without_server_slays
    from stratmax.services.analysis import Analysis, AnalysisError, Query
    from stratmax.services.teams import _i64, _team_frames

    a = Analysis(app)
    q = q or Query()
    name, pairs, fr = _team_frames(a, team, q, ("kills", "damages", "bomb"))
    ctx = economy_context(a, fr)
    er = ctx["er"].join(pairs, on=["match_id", "team_key"])
    if q.side:
        er = er.filter(pl.col("side") == q.side.upper())
    if er.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    dec = D.decisions(er, ctx["sim"])
    # a decision is an event (a round with a real choice): confidence and the minimum to compare use those thresholds
    level = a.cfg.confidence.events.level
    min_n = a.cfg.confidence.events.insufficient_below
    failed = D.failed_buys(er, ctx["sim"])

    # saves vs retakes after a plant (CT), with the equipment kept and the next buy
    bomb = _i64(fr.tables.get("bomb", pl.DataFrame()))
    plants = bomb.filter(pl.col("event") == "finish_plant") if bomb.height else bomb
    ct = _i64(er.filter(pl.col("side") == "CT").select("match_id", "round_num", "team_key"))
    pp = (
        T.post_plant(
            ct,
            plants,
            _i64(fr.player_rounds),
            _i64(without_server_slays(fr.tables["kills"])),
            _i64(fr.tables["damages"]),
            _i64(fr.rounds),
        )
        if ct.height and plants.height
        else pl.DataFrame()
    )
    after_plant = {}
    if pp.height:
        pp = pp.join(
            _i64(er.select("match_id", "round_num", "team_key", "gear_kept", "next_buy_type", "players")),
            on=["match_id", "round_num", "team_key"],
            how="left",
        )
        for (d,), g in pp.group_by(["decision"]):
            nxt = g.filter(pl.col("next_buy_type").is_not_null())
            after_plant[d] = {
                "rounds": g.height,
                "won": int(g["won"].sum()),
                "confidence": level(g.height),
                "equipment_kept_per_round": round(float(g["gear_kept"].mean())),
                "next_round_full_buy_pct": D._pct(int((nxt["next_buy_type"] == "full_buy").sum()), nxt.height),
            }
    rounds = er.height
    body = {
        "team": name,
        "decisions": D.summarize(dec, level, min_n),
        "failed_buys": {
            "rounds": failed.height,
            "by_kind": dict(failed.group_by("kind").len().sort("kind").rows()) if failed.height else {},
            "list": failed.sort("match_id", "round_num").to_dicts(),
        },
        "after_plant_CT": after_plant or {"missing": "no CT rounds with a plant in these matches"},
        "simulation": {
            "full_buy_money_per_player": ctx["sim"].full_buy_money,
            "force_keeps_per_player": ctx["sim"].force_left,
            "win_reward": ctx["sim"].win_reward,
            "how": "the other choice is simulated one round ahead with each match's economy rules; it shows the "
            "money we'd likely have had, not whether that round would have been won",
        },
        "rounds_list": dec.sort("match_id", "round_num").to_dicts() if dec.height else [],
    }
    notes = [
        "results are observations with sample sizes; a choice is not called good or bad from a handful of rounds",
        "after_plant_CT: 'went in' here means damaging a Terrorist after the plant (team habits also use positions)",
    ]
    used = fr.matches.filter(pl.col("match_id").is_in(er["match_id"].unique().to_list()))
    return a.envelope(q, used, rounds, body, notes)


# --- Phase 5c (D-087): purchase effectiveness, team economy habits, economy report, decision lookup -------------


def _loadouts(app: App, fr) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Loadouts of every player-round, the raw item transfers and the buy-end tick per round."""
    from stratmax.analytics import buys as B
    from stratmax.settings.gamedata import load_price_table

    ids = fr.matches["match_id"].to_list()
    marks = ", ".join("?" for _ in ids)
    with catalog.read(app.layout, app.timeout) as con:
        purchases = _catalog_frame(con, "purchases", ids)
        transfers = _catalog_frame(con, "item_transfers", ids)
        buytime = dict(
            con.execute(
                "SELECT match_id, value FROM match_convars WHERE name = 'mp_buytime' "  # noqa: S608
                f"AND match_id IN ({marks})",
                ids,
            ).fetchall()
        )
    rates = dict(fr.tick_rates.iter_rows())

    def buy_end(s: dict) -> int:
        secs = float(buytime.get(s["match_id"], 20) or 20)
        return int((s["freeze_end_tick"] or 0) + secs * float(rates.get(s["match_id"], 64)))

    ends = (
        fr.rounds.select("match_id", "round_num", "freeze_end_tick")
        .with_columns(
            buy_end_tick=pl.struct("match_id", "freeze_end_tick").map_elements(buy_end, return_dtype=pl.Int64)
        )
        .drop("freeze_end_tick")
    )
    slots = load_price_table(app.settings.config_dir).slots
    loads = B.loadouts(fr.player_rounds, purchases, transfers, slots, ends)
    return loads, transfers, ends


def buy_effectiveness(app: App, player: str, q=None) -> dict[str, Any]:
    """What a player's loadouts returned, per economy level (low = everything but a full buy) and loadout."""
    from stratmax.analytics import buys as B
    from stratmax.services.analysis import STAT_TABLES, Analysis, AnalysisError, Query

    a = Analysis(app)
    q = q or Query()
    sid, name = a.resolve_player(player)
    fr = a.context(q, STAT_TABLES)
    facts = a.apply(a.facts(fr).filter(pl.col("steamid") == sid), q)
    if facts.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    loads, _t, _e = _loadouts(app, fr)
    f = facts.with_columns(pl.col("round_num").cast(pl.Int32), pl.col("steamid").cast(pl.UInt64)).join(
        loads.select(
            "match_id", "round_num", "steamid", "loadout", "primary", "primary_source", "money_spent", "grenades"
        ),
        on=["match_id", "round_num", "steamid"],
        how="left",
    )
    lv = a.cfg.confidence.events
    body = {
        "player": {"steamid": str(sid), "name": name},
        "by_economy": B.effectiveness(f, lv.level, lv.insufficient_below),
        "weapons_received": int((f["primary_source"] == "dropped").sum()),
    }
    used = fr.matches.filter(pl.col("match_id").is_in(f["match_id"].unique().to_list()))
    notes = [
        "economy level: low = pistol, bonus, ecos, force and half-buy rounds; high = full buy rounds",
        "loadout = primary weapon (bought, carried or dropped by a teammate) + armor; grenades bought per round",
        "value per $1,000 = damage per $1,000 the player spent (a weapon received from a teammate costs them nothing)",
    ]
    return a.envelope(q, used, f.height, body, notes)


def _team_economy(app: App, team: str, q):
    from stratmax.analytics import decisions as D
    from stratmax.services.analysis import Analysis, AnalysisError
    from stratmax.services.teams import _team_frames

    a = Analysis(app)
    name, pairs, fr = _team_frames(a, team, q, ())
    ctx = economy_context(a, fr)
    er = ctx["er"].join(pairs, on=["match_id", "team_key"])
    if q.side:
        er = er.filter(pl.col("side") == q.side.upper())
    if er.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    return a, name, pairs, fr, ctx, er, D.decisions(er, ctx["sim"])


def team_economy_habits(app: App, team: str = "my team", q=None) -> dict[str, Any]:
    """Force vs save per money level, favourite force buys, save quality, drops, reactions to pistol rounds."""
    from stratmax.analytics import buys as B
    from stratmax.services.analysis import Query
    from stratmax.services.teams import _names

    q = q or Query()
    a, name, pairs, fr, _ctx, er, dec = _team_economy(app, team, q)
    loads, transfers, ends = _loadouts(app, fr)
    team_pr = (
        fr.player_rounds.join(pairs, on=["match_id", "team_key"])
        .select("match_id", "round_num", "steamid", "team_key")
        .with_columns(pl.col("steamid").cast(pl.UInt64))
    )
    keep = er.select("match_id", "round_num", "team_key", "buy_type")
    tl = loads.join(team_pr, on=["match_id", "round_num", "steamid"]).join(
        keep, on=["match_id", "round_num", "team_key"]
    )
    from stratmax.settings.gamedata import load_price_table

    slots = load_price_table(app.settings.config_dir).slots
    drops = B.team_drops(transfers, team_pr, ends, slots).join(
        keep.select("match_id", "round_num").unique(), on=["match_id", "round_num"]
    )
    if drops.height:
        names = _names(a, sorted({int(x) for x in [*drops["giver"].to_list(), *drops["receiver"].to_list()]}))
        drops = drops.with_columns(
            giver=pl.col("giver").map_elements(lambda s: names.get(int(s), str(s)), return_dtype=pl.String),
            receiver=pl.col("receiver").map_elements(lambda s: names.get(int(s), str(s)), return_dtype=pl.String),
        )
    body = {"team": name, **B.team_habits(er, dec, tl, drops, a.cfg.confidence.events.level)}
    used = fr.matches.filter(pl.col("match_id").is_in(er["match_id"].unique().to_list()))
    notes = [
        "drops = a weapon one player owned and a teammate picked up during the buy time",
        "save quality: money kept in eco rounds, and equipment still held by survivors of lost buy rounds",
    ]
    return a.envelope(q, used, er.height, body, notes)


def economy_report(app: App, team: str = "my team", q=None) -> dict[str, Any]:
    """A team's economy at a glance: buy types and win rates, matchups, decisions, failed buys, money checks."""
    from stratmax.services.analysis import Query

    q = q or Query()
    a, name, _pairs, fr, _ctx, er, _dec = _team_economy(app, team, q)
    level = a.cfg.confidence.events.level
    by_buy = {}
    for (bt,), g in er.group_by(["buy_type"]):
        wins = int(g["won"].sum())
        by_buy[bt] = {
            "rounds": g.height,
            "won": wins,
            "win_pct": round(wins / g.height * 100, 1),
            "confidence": level(g.height),
            "money_per_player": round(float(g["money_avg"].mean())),
            "equipment_per_player": round(float(g["equipment_avg"].mean())),
        }
    matchups = {
        f"{bt} vs {ob}": {"rounds": g.height, "won": int(g["won"].sum())}
        for (bt, ob), g in er.group_by(["buy_type", "opp_buy_type"])
    }
    full = buy_decisions(app, team, q)
    ids = er["match_id"].unique().to_list()
    marks = ", ".join("?" for _ in ids)
    with catalog.read(app.layout, app.timeout) as con:
        chk = con.execute(
            "SELECT count(*), sum(CASE WHEN ok THEN 1 ELSE 0 END) FROM economy_checks "  # noqa: S608
            f"WHERE match_id IN ({marks})",
            ids,
        ).fetchall()[0]
    body = {
        "team": name,
        "by_buy_type": dict(sorted(by_buy.items())),
        "matchups": dict(sorted(matchups.items(), key=lambda kv: -kv[1]["rounds"])),
        "decisions": full["decisions"],
        "failed_buys": {k: v for k, v in full["failed_buys"].items() if k != "list"},
        "after_plant_CT": full["after_plant_CT"],
        "money_checks": {
            "checks": chk[0],
            "passed": chk[1],
            "what": "every money change checked against the rules; a failed check is a round whose money couldn't be "
            "fully explained (e.g. a reconnect), and the results stay valid",
        },
    }
    used = fr.matches.filter(pl.col("match_id").is_in(ids))
    return a.envelope(q, used, er.height, body, full["notes"])


def evaluate_buy_decision(
    app: App,
    team: str,
    map_name: str | None,
    money_per_player: int,
    loss_level: int | None = None,
    score: str | None = None,
    after_pistol_loss: bool = False,
    scope: str = "default",
) -> dict[str, Any]:
    """How similar past decisions turned out (this team, and every team in scope), save vs buy side by side,
    plus what next round's money would be after each choice."""
    from stratmax.analytics import decisions as D
    from stratmax.services.analysis import Analysis, AnalysisError, Query
    from stratmax.services.teams import resolve_team

    a = Analysis(app)
    q = Query(map_name=map_name, scope=scope)
    fr = a.context(q, ())
    ctx = economy_context(a, fr)
    dec_all = D.decisions(ctx["er"], ctx["sim"])
    if dec_all.height == 0:
        raise AnalysisError("no save/buy decisions in these matches")
    kind = "after_pistol_loss" if after_pistol_loss else "short_money"
    state = score if score in ("ahead", "behind", "close") else None
    level = a.cfg.confidence.events.level
    min_n = a.cfg.confidence.events.insufficient_below

    def block(dec: pl.DataFrame) -> dict[str, Any]:
        sim = D.similar(dec, kind, money_per_player, loss_level, state) if dec.height else dec
        s = D.summarize(sim, level, min_n) if sim.height else []
        return {
            "similar_rounds": sim.height,
            "summary": s[0] if s else None,
            "examples": sim.sort("match_id", "round_num").head(10).to_dicts() if sim.height else [],
        }

    name, pairs = resolve_team(a, team, fr.matches["match_id"].to_list())
    mine = dec_all.join(pairs, on=["match_id", "team_key"])
    sim = ctx["sim"]
    lb = None
    if loss_level:
        ladder = next(iter(ctx["rules"].values())).v("round_loss", "ladder")
        lb = int(ladder[min(max(loss_level, 1), len(ladder)) - 1])
    body = {
        "situation": {
            "team": name,
            "decision": kind,
            "money_per_player": money_per_player,
            "loss_level": loss_level,
            "loss_bonus_if_lost": lb,
            "score": state,
        },
        "next_round_money": {
            "save_and_lose": None if lb is None else min(money_per_player + lb, sim.max_money),
            "force_and_lose": None if lb is None else min(sim.force_left + lb, sim.max_money),
            "force_and_win": min(sim.force_left + sim.win_reward, sim.max_money),
            "full_buy_needs_per_player": sim.full_buy_money,
        },
        "this_team": block(mine),
        "all_teams_in_scope": block(dec_all),
    }
    # say what a null means rather than leave it unexplained (D-151)
    not_given = []
    if loss_level is None:
        not_given.append("loss_level: similar rounds use any loss-bonus level; pass loss_level (1-5) to narrow them")
    if state is None:
        not_given.append("score: similar rounds use any score; pass score (ahead, behind or close) to narrow them")
    if not_given:
        body["situation"]["not_given"] = not_given
    if lb is None:
        body["next_round_money"]["missing"] = (
            "save_and_lose and force_and_lose need the loss-bonus level: pass loss_level (1-5)"
        )
    notes = [
        "similar = same decision type, money within $1,000, the same loss-bonus level, and the same score state when "
        "that still leaves rounds",
        "past results are observations with sample sizes, not a recommendation",
        "in examples, next_* fields are null when there was no next round in the same half (the half or the match "
        "ended); alt_next_money_if_won is null after a buy (the other choice, saving, is modelled as a likely loss)",
    ]
    return a.envelope(q, fr.matches, int(body["all_teams_in_scope"]["similar_rounds"]), body, notes, kind="events")
