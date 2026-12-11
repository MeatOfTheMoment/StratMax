"""Their plays (Phase 15, D-145): a team's rounds on one map and side grouped into recurring plays. Pure functions.

Two rounds are compared the way the strat board compares a round with a play (Phase 9e): where the players stand at set
times after freeze end (the cheapest pairing of one round's players with the other's), where the smokes and fires land
and which site the bomb goes to, with the strat board's weights. The distance is 0 for the same round and 1 for
nothing alike. Rounds are then grouped by average linkage; a group with enough rounds is a recurring play. A group is
a pattern with a count, not a claim about what the team meant to do.
"""

from __future__ import annotations

from itertools import permutations
from typing import Any

import numpy as np

from stratmax.analytics.playbook import WEIGHTS

SLOTS = 5
PERMS = np.array(list(permutations(range(SLOTS))), dtype=np.intp)  # 120 pairings of five players
BOTH_DEAD = 0.25  # share of the cap when both paired players are dead at a time (alike, but not by position)
NADES = ("smoke", "fire")


def positions(players: dict[str, dict[float, tuple | None]], times: list[float]) -> np.ndarray:
    """(5, len(times), 3) positions (height counts double, as in the strat board's distance); NaN = dead or missing.
    More than five players (a disconnect and a replacement): the five alive the longest are kept."""
    rows = []
    for at in players.values():
        rows.append([at.get(t) for t in times])
    rows.sort(key=lambda r: -sum(p is not None for p in r))
    out = np.full((SLOTS, len(times), 3), np.nan)
    for i, r in enumerate(rows[:SLOTS]):
        for j, p in enumerate(r):
            if p is not None:
                out[i, j] = (p[0], p[1], 2 * p[2])
    return out


def landings(nades: list[dict[str, Any]], until: float, types: tuple[str, ...] = NADES) -> dict[str, np.ndarray]:
    """type -> (k, 3) landing spots of the round's smokes and fires that landed by `until` seconds after freeze end."""
    out = {}
    for t in types:
        pts = [
            (n["x"], n["y"], 2 * n["z"]) for n in nades if n["type"] == t and n.get("t") is not None and n["t"] <= until
        ]
        if pts:
            out[t] = np.array(pts, dtype=float)
    return out


def _position_part(a: np.ndarray, all_p: np.ndarray, cap: float) -> np.ndarray:
    """Distance (0-1) of round positions `a` (5, T, 3) to every round in `all_p` (N, 5, T, 3)."""
    diff = a[None, :, None, :, :] - all_p[:, None, :, :, :]  # (N, 5, 5, T, 3)
    d = np.sqrt((diff**2).sum(-1))  # NaN where either is dead
    alive_a = ~np.isnan(a[..., 0])  # (5, T)
    alive_b = ~np.isnan(all_p[..., 0])  # (N, 5, T)
    both = alive_a[None, :, None, :] & alive_b[:, None, :, :]
    none = ~alive_a[None, :, None, :] & ~alive_b[:, None, :, :]
    c = np.where(both, np.minimum(np.nan_to_num(d, nan=cap), cap) / cap, np.where(none, BOTH_DEAD, 1.0))
    c = c.mean(-1)  # (N, 5, 5): pair cost averaged over the times
    picked = c[:, np.arange(SLOTS)[None, :], PERMS]  # (N, 120, 5)
    return picked.sum(-1).min(-1) / SLOTS


def _utility_part(a: dict[str, np.ndarray], b: dict[str, np.ndarray], cap: float) -> float:
    """Each landing matched to the nearest landing of the same type in the other round (capped), both ways averaged;
    0 when neither round has any, 1 when only one has."""
    costs = []
    for x, y in ((a, b), (b, a)):
        for t, pts in x.items():
            other = y.get(t)
            if other is None:
                costs.extend([1.0] * len(pts))
                continue
            d = np.sqrt(((pts[:, None, :] - other[None, :, :]) ** 2).sum(-1)).min(1)
            costs.extend(np.minimum(d, cap) / cap)
    return float(np.mean(costs)) if costs else 0.0


def _site_part(a: str | None, b: str | None) -> float:
    if a == b:
        return 0.0
    return 0.5 if a is None or b is None else 1.0


def distance_matrix(
    rounds: list[dict[str, Any]],
    times: list[float],
    side: str,
    position_cap: float = 1200.0,
    utility_cap: float = 600.0,
) -> np.ndarray:
    """N x N distances (0-1) between rounds given as {players: {sid: {t: xyz|None}}, nades: [{type, t, x, y, z}],
    plant: "A"/"B"/None}. The site counts only on T."""
    n = len(rounds)
    times = sorted(times)
    if n == 0:
        return np.zeros((0, 0))
    p = np.stack([positions(r["players"], times) for r in rounds])
    u = [landings(r.get("nades") or [], times[-1] + 5) for r in rounds]
    site = side == "T"
    w_sum = WEIGHTS["positions"] + WEIGHTS["utility"] + (WEIGHTS["site"] if site else 0.0)
    out = np.zeros((n, n))
    for i in range(n):
        pos = _position_part(p[i], p[i:], position_cap)
        for k, j in enumerate(range(i, n)):
            if j == i:
                continue
            v = WEIGHTS["positions"] * pos[k] + WEIGHTS["utility"] * _utility_part(u[i], u[j], utility_cap)
            if site:
                v += WEIGHTS["site"] * _site_part(rounds[i].get("plant"), rounds[j].get("plant"))
            out[i, j] = out[j, i] = v / w_sum
    return out


def cluster(d: np.ndarray, threshold: float) -> list[list[int]]:
    """Average-linkage groups: the two closest groups merge while their average distance is below `threshold`.
    Returns the groups (round indexes, ascending), largest first."""
    n = d.shape[0]
    if n == 0:
        return []
    work = d.astype(float).copy()
    np.fill_diagonal(work, np.inf)
    members = {i: [i] for i in range(n)}
    while len(members) > 1:
        i, j = divmod(int(np.argmin(work)), n)
        if not work[i, j] < threshold:
            break
        si, sj = len(members[i]), len(members[j])
        row = (si * work[i] + sj * work[j]) / (si + sj)  # Lance-Williams update for average linkage
        work[i], work[:, i] = row, row
        work[i, i] = np.inf
        work[j], work[:, j] = np.inf, np.inf
        members[i] = sorted(members[i] + members.pop(j))
    return sorted(members.values(), key=lambda m: (-len(m), m[0]))


def medoid(d: np.ndarray, members: list[int]) -> int:
    """The member with the smallest average distance to the other members (the most typical round)."""
    if len(members) == 1:
        return members[0]
    sub = d[np.ix_(members, members)]
    return members[int(np.argmin(sub.sum(1)))]


def spread(d: np.ndarray, members: list[int]) -> float:
    """Average distance between the members (0 = identical rounds)."""
    if len(members) < 2:
        return 0.0
    sub = d[np.ix_(members, members)]
    k = len(members)
    return float(sub.sum() / (k * (k - 1)))


def groups(
    rounds: list[dict[str, Any]],
    times: list[float],
    side: str,
    threshold: float = 0.40,
    min_rounds: int = 3,
    position_cap: float = 1200.0,
    utility_cap: float = 600.0,
    by_site: bool = True,
) -> dict[str, Any]:
    """The recurring plays among `rounds`: {plays: [{members, medoid, spread}], other: [indexes], distances}.

    by_site (T only): rounds are grouped within each planted site ("A", "B", no plant) and never across, so an execute
    onto A and one onto B that start alike stay apart, and the site part of the distance no longer has to do that."""
    d = distance_matrix(rounds, times, side, position_cap, utility_cap)
    pools = [list(range(len(rounds)))]
    if by_site and side == "T":
        sites: dict[str, list[int]] = {}
        for i, r in enumerate(rounds):
            sites.setdefault(r.get("plant") or "", []).append(i)
        pools = [sites[k] for k in sorted(sites)]
    plays, other = [], []
    for idx in pools:
        for g in cluster(d[np.ix_(idx, idx)], threshold):
            m = [idx[k] for k in g]
            if len(m) >= min_rounds:
                plays.append({"members": m, "medoid": medoid(d, m), "spread": round(spread(d, m), 3)})
            else:
                other.extend(m)
    plays.sort(key=lambda p: (-len(p["members"]), p["members"][0]))
    return {"plays": plays, "other": sorted(other), "distances": d}


__all__ = ["cluster", "distance_matrix", "groups", "landings", "medoid", "positions", "spread"]
