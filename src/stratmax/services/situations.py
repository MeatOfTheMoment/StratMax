"""Situation search (Phase 12g, D-115): find the moments in stored rounds that look like a sketched situation.

The user places the team's players ("ours"), the opponents ("theirs"), smokes and molotovs on the map and sets
filters. For every fitting round (the same selection as heatmaps and the overlay, D-105, with its benchmark rules)
StratMax looks at every half second and asks: can each sketched player be paired with a different alive player of
that side standing within the tolerance, is a smoke / fire burning within the tolerance of each sketched one, and do
the alive counts fit? The round's best moment (smallest total distance) is its match. Results carry their counts and
a stats strip with sample sizes; contributing factors at most, never causes.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from itertools import permutations
from typing import Any

import numpy as np
import polars as pl

from stratmax.services.analysis import Analysis, AnalysisError
from stratmax.services.core import App
from stratmax.services.mapviews import ROUND_KEYS, MapFilters, _i64, _read_ticks, _tick_paths, select_rounds

STEP_S = 0.5
MAX_MARKERS = 5  # per side
MAX_UTILITY = 10
PHASES = ("any", "pre_plant", "post_plant")


@dataclass
class Sketch:
    ours: list[tuple[float, float, float]] = field(default_factory=list)
    theirs: list[tuple[float, float, float]] = field(default_factory=list)
    smokes: list[tuple[float, float, float]] = field(default_factory=list)
    fires: list[tuple[float, float, float]] = field(default_factory=list)
    tolerance: float = 300.0
    phase: str = "any"
    from_s: float | None = None  # seconds after freeze end
    to_s: float | None = None
    site: str | None = None  # the round's plant site (A/B)
    alive_ours: tuple[int, int] = (0, 5)
    alive_theirs: tuple[int, int] = (0, 5)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Sketch:
        def pts(k: str, cap: int) -> list[tuple[float, float, float]]:
            raw = d.get(k) or []
            if not isinstance(raw, list) or len(raw) > cap:
                raise AnalysisError(f"{k}: at most {cap} markers")
            out = []
            for p in raw:
                try:
                    x, y = float(p[0]), float(p[1])
                    z = float(p[2]) if len(p) > 2 and p[2] is not None else None
                except (TypeError, ValueError, IndexError) as exc:
                    raise AnalysisError(f"{k}: markers are [x, y, z]") from exc
                out.append((x, y, z if z is not None else np.nan))
            return out

        def rng(k: str) -> tuple[int, int]:
            v = d.get(k) or [0, 5]
            try:
                a, b = int(v[0]), int(v[1])
            except (TypeError, ValueError, IndexError) as exc:
                raise AnalysisError(f"{k} is [least, most]") from exc
            if not 0 <= a <= b <= 5:
                raise AnalysisError(f"{k}: 0 to 5 players")
            return a, b

        s = cls(
            ours=pts("ours", MAX_MARKERS),
            theirs=pts("theirs", MAX_MARKERS),
            smokes=pts("smokes", MAX_UTILITY),
            fires=pts("fires", MAX_UTILITY),
            tolerance=float(d.get("tolerance") or 300),
            phase=str(d.get("phase") or "any"),
            from_s=None if d.get("from_s") in (None, "") else float(d["from_s"]),
            to_s=None if d.get("to_s") in (None, "") else float(d["to_s"]),
            site=(str(d["site"]).upper() if d.get("site") else None),
            alive_ours=rng("alive_ours"),
            alive_theirs=rng("alive_theirs"),
        )
        if not 50 <= s.tolerance <= 2000:
            raise AnalysisError("tolerance must be 50 to 2000 units")
        if s.phase not in PHASES:
            raise AnalysisError(f"phase must be one of {', '.join(PHASES)}")
        if s.site not in (None, "A", "B"):
            raise AnalysisError("site must be A or B")
        return s


def _dist(pos: np.ndarray, marks: np.ndarray) -> np.ndarray:
    """pos [T, P, 3] (NaN = dead), marks [M, 3] (z may be NaN: then height is ignored) -> distances [T, P, M]."""
    d = pos[:, :, None, :] - marks[None, None, :, :]
    dz = np.where(np.isnan(d[..., 2]), 0.0, d[..., 2] * 2)  # height counts twice, as in the playbook (D-107)
    out = np.sqrt(d[..., 0] ** 2 + d[..., 1] ** 2 + dz**2)
    return np.where(np.isnan(out), np.inf, out)


def match_side(pos: np.ndarray, marks: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    """For each time: can every marker get its own player within `tol`, and the smallest total distance.

    Returns (ok [T], cost [T]); with no markers every time is ok at cost 0."""
    t = pos.shape[0]
    if len(marks) == 0:
        return np.ones(t, dtype=bool), np.zeros(t)
    p, m = pos.shape[1], len(marks)
    if p < m:
        return np.zeros(t, dtype=bool), np.full(t, np.inf)
    d = _dist(pos, marks)  # [T, P, M]
    perms = np.array(list(permutations(range(p), m)))  # [K, M]: player for each marker
    pick = d[:, perms, np.arange(m)]  # [T, K, M]
    feasible = (pick <= tol).all(axis=2)
    cost = np.where(feasible, pick.sum(axis=2), np.inf).min(axis=1)
    return np.isfinite(cost), cost


def match_utility(
    active: list[np.ndarray], marks: np.ndarray, tol: float, times: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """active: per burning smoke/fire [x, y, z, from_tick, to_tick]. Each mark needs one within tol at that time."""
    t = len(times)
    if len(marks) == 0:
        return np.ones(t, dtype=bool), np.zeros(t)
    ok, cost = np.ones(t, dtype=bool), np.zeros(t)
    for mk in marks:
        best = np.full(t, np.inf)
        for a in active:
            dz = 0.0 if np.isnan(mk[2]) else (a[2] - mk[2]) * 2
            d = float(np.sqrt((a[0] - mk[0]) ** 2 + (a[1] - mk[1]) ** 2 + dz**2))
            if d <= tol:
                on = (times >= a[3]) & (times <= a[4])
                best = np.where(on, np.minimum(best, d), best)
        ok &= np.isfinite(best)
        cost = cost + np.where(np.isfinite(best), best, 0)
    return ok, cost


def _utility(app: App, ids: list[str]) -> pl.DataFrame:
    from stratmax.queries.load import MatchFilter, load_frames, select_matches

    m = select_matches(app.layout, MatchFilter(scope="all", match_ids=tuple(ids)), app.timeout)
    fr = load_frames(app.layout, m, ("smokes", "fires"), app.timeout)
    parts = []
    for name, kind in (("smokes", "smoke"), ("fires", "fire")):
        t = fr.tables.get(name, pl.DataFrame())
        if t.height:
            parts.append(
                _i64(t).select(*ROUND_KEYS, kind=pl.lit(kind), x="x", y="y", z="z", start="start_tick", end="end_tick")
            )
    return pl.concat(parts) if parts else pl.DataFrame()


def search(app: App, f: MapFilters, sketch: Sketch, limit: int = 50) -> dict[str, Any]:
    a = Analysis(app)
    sel = select_rounds(app, f)
    rounds = sel.rounds
    if sketch.site:
        bomb = _i64(sel.fr.tables.get("bomb", pl.DataFrame()))
        sites = (
            bomb.filter(pl.col("event") == "finish_plant").select(*ROUND_KEYS, "bombsite").unique(ROUND_KEYS)
            if bomb.height
            else pl.DataFrame(schema={"match_id": pl.String, "round_num": pl.Int64, "bombsite": pl.String})
        )
        rounds = rounds.join(sites, on=ROUND_KEYS).filter(pl.col("bombsite") == sketch.site)
    if rounds.height == 0:
        raise AnalysisError("no rounds fit these filters")
    bomb = _i64(sel.fr.tables.get("bomb", pl.DataFrame()))
    plants = (
        bomb.filter(pl.col("event") == "finish_plant").group_by(ROUND_KEYS).agg(pl.col("tick").min())
        if bomb.height
        else pl.DataFrame(schema={"match_id": pl.String, "round_num": pl.Int64, "tick": pl.Int64})
    )
    plant_tick = {(m, int(r)): int(t) for m, r, t in plants.select(*ROUND_KEYS, "tick").iter_rows()}
    reasons = {(m, int(r)): reason for m, r, reason in _i64(sel.fr.rounds).select(*ROUND_KEYS, "reason").iter_rows()}
    pr = _i64(sel.fr.player_rounds).select(*ROUND_KEYS, "steamid", "team_key")
    util = _utility(app, rounds["match_id"].unique().to_list())
    marks = {k: np.array(getattr(sketch, k), dtype=float).reshape(-1, 3) for k in ("ours", "theirs", "smokes", "fires")}
    found, checked = [], 0
    paths = _tick_paths(app, rounds["match_id"].unique().to_list())
    for (mid,), rows in rounds.group_by(["match_id"], maintain_order=True):
        path = paths.get(mid)
        if not path:
            continue
        rate = float(rows["tick_rate"][0])
        every = max(1, round(rate * STEP_S))
        ticks = _read_ticks(path, rows["round_num"].to_list(), every, "tick, steamid, X, Y, Z, is_alive, round_num")
        for r in rows.to_dicts():
            rn, fe, end = int(r["round_num"]), int(r["freeze_end_tick"]), int(r["end_tick"])
            lo = fe + (round(sketch.from_s * rate) if sketch.from_s is not None else 0)
            hi = min(end, fe + round(sketch.to_s * rate)) if sketch.to_s is not None else end
            plant = plant_tick.get((mid, rn))
            if sketch.phase == "pre_plant" and plant is not None:
                hi = min(hi, plant)
            if sketch.phase == "post_plant":
                if plant is None:
                    continue
                lo = max(lo, plant)
            t = ticks.filter((pl.col("round_num") == rn) & pl.col("tick").is_between(lo, hi))
            if t.height == 0:
                continue
            checked += 1
            members = pr.filter((pl.col("match_id") == mid) & (pl.col("round_num") == rn))
            team = {int(s): k == r["team_key"] for s, k in members.select("steamid", "team_key").iter_rows()}
            grid = np.array(sorted(t["tick"].unique().to_list()))
            at = {tk: i for i, tk in enumerate(grid)}
            side_pos = {}
            for ours in (True, False):
                sids = [s for s, o in team.items() if o == ours]
                arr = np.full((len(grid), max(1, len(sids)), 3), np.nan)
                idx = {s: j for j, s in enumerate(sids)}
                for tk, sid, x, y, z, alive, _ in t.iter_rows():
                    j = idx.get(int(sid))
                    if j is not None and alive and x is not None:
                        arr[at[tk], j] = (x, y, z)
                side_pos[ours] = arr
            alive_o = (~np.isnan(side_pos[True][..., 0])).sum(axis=1)
            alive_t = (~np.isnan(side_pos[False][..., 0])).sum(axis=1)
            ok = (alive_o >= sketch.alive_ours[0]) & (alive_o <= sketch.alive_ours[1])
            ok &= (alive_t >= sketch.alive_theirs[0]) & (alive_t <= sketch.alive_theirs[1])
            o_ok, o_cost = match_side(side_pos[True], marks["ours"], sketch.tolerance)
            t_ok, t_cost = match_side(side_pos[False], marks["theirs"], sketch.tolerance)
            ru = util.filter((pl.col("match_id") == mid) & (pl.col("round_num") == rn)) if util.height else util
            act: dict[str, list[np.ndarray]] = {"smoke": [], "fire": []}
            for kind, x, y, z, st, en in (
                ru.select("kind", "x", "y", "z", "start", "end").iter_rows() if ru.height else []
            ):
                act[kind].append(np.array([x, y, z, st, en], dtype=float))
            s_ok, s_cost = match_utility(act["smoke"], marks["smokes"], sketch.tolerance, grid)
            f_ok, f_cost = match_utility(act["fire"], marks["fires"], sketch.tolerance, grid)
            ok &= o_ok & t_ok & s_ok & f_ok
            if not ok.any():
                continue
            cost = np.where(ok, o_cost + t_cost + s_cost + f_cost, np.inf)
            i = int(cost.argmin())
            n_marks = sum(len(v) for v in marks.values())
            found.append(
                {
                    "match_id": mid,
                    "round": rn,
                    "cs2_round": r["demo_round"],
                    "played_at": r["played_at"].date().isoformat() if r["played_at"] else None,
                    "opponent": r["opponent"],
                    "side": r["side"],
                    "buy": r["buy_type"],
                    "their_buy": r["opp_buy_type"],
                    "won": bool(r["won"]),
                    "reason": reasons.get((mid, rn)),
                    "at_s": round((int(grid[i]) - fe) / rate, 1),
                    "mean_distance": round(float(cost[i]) / n_marks) if n_marks else 0,
                    "alive": [int(alive_o[i]), int(alive_t[i])],
                    "planted": plant is not None and int(grid[i]) >= plant,
                }
            )
    found.sort(key=lambda x: (x["mean_distance"], x["played_at"] or ""))
    n = len(found)
    won = sum(x["won"] for x in found)
    lv = a.cfg.confidence.rounds.level
    return {
        "map": f.map_name,
        "who": {"name": sel.name, "player": sel.steamid is not None, "my_team": sel.is_my_team},
        "filters": f.described(),
        "sketch": {
            "ours": len(sketch.ours),
            "theirs": len(sketch.theirs),
            "smokes": len(sketch.smokes),
            "fires": len(sketch.fires),
            "tolerance": sketch.tolerance,
            "phase": sketch.phase,
            "window_s": [sketch.from_s, sketch.to_s],
            "site": sketch.site,
            "alive_ours": list(sketch.alive_ours),
            "alive_theirs": list(sketch.alive_theirs),
        },
        "stats": {
            "rounds_checked": checked,
            "rounds_found": n,
            "share": round(n / checked, 3) if checked else None,
            "won": won,
            "win_rate": round(won / n, 3) if n else None,
            "confidence": lv(n),
            "ended_by": dict(Counter(x["reason"] for x in found).most_common()),
            "planted_at_moment": sum(x["planted"] for x in found),
            "median_time_s": float(np.median([x["at_s"] for x in found])) if found else None,
        },
        "rounds": found[:limit],
        "notes": [
            *sel.notes,
            f"every {STEP_S} s of each fitting round is compared with the sketch; a round counts once, at its closest "
            "moment; each sketched player needs its own player of that side within the tolerance",
            "win rate and endings are observations over the rounds found, with n; contributing factors at most",
        ],
    }


__all__ = ["PHASES", "Sketch", "match_side", "match_utility", "search"]
