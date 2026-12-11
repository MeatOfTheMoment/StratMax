"""Veto walkthrough (Phase 14, D-143): pure scoring of maps and the step-by-step veto.

A map row (dict):
    map, pool_rank (1 = our favourite, None = not in our pool),
    us: {rounds, won, ...} from our stored demos (today's lineup or every lineup, `lineup` says which),
    them_demo: {rounds, won} from their stored demos,
    them_faceit: {played, won} FACEIT lifetime map record (scoreboard only), them_recent: {played, won}.
Our suggestions use the edge; their steps only get a hint from their own map records (FACEIT has no ban order).
"""

from __future__ import annotations

from typing import Any


def shrink(won: float, n: float, prior: float) -> float:
    """The share pulled towards 50 % as if `prior` more rounds (or matches) had been split evenly."""
    return (won + 0.5 * prior) / (n + prior) if n + prior > 0 else 0.5


def _pct(won: int, n: int) -> str:
    return f"{won / n:.0%}" if n else "-"


def edge(row: dict[str, Any], s: Any, pool_size: int) -> dict[str, Any]:
    """How good the map looks for us against them: share points above 50 %, with every part and its reason."""
    us = row.get("us") or {}
    un, uw = int(us.get("rounds") or 0), int(us.get("won") or 0)
    ours = shrink(uw, un, s.prior_rounds) - 0.5
    why = []
    lineup = f", {us['lineup']}" if us.get("lineup") else ""
    why.append(f"we won {_pct(uw, un)} of {un} rounds{lineup}" if un else "we have no stored rounds here")
    td, tf = row.get("them_demo") or {}, row.get("them_faceit") or {}
    tn, tw = int(td.get("rounds") or 0), int(td.get("won") or 0)
    fn, fw = int(tf.get("played") or 0), int(tf.get("won") or 0)
    if tn >= s.their_demo_min_rounds:
        theirs, source = shrink(tw, tn, s.prior_rounds) - 0.5, "demos"
        why.append(f"they won {_pct(tw, tn)} of {tn} rounds in their stored demos")
    elif fn:
        theirs, source = (shrink(fw, fn, s.prior_matches) - 0.5) * s.faceit_scale, "faceit"
        why.append(f"they are {fw}-{fn - fw} on it on FACEIT (lifetime, scoreboard only)")
    else:
        theirs, source = 0.0, None
        why.append("nothing known about them here" + (f" ({tn} rounds in their demos)" if tn else ""))
    rank = row.get("pool_rank")
    bonus = s.pool_bonus * (pool_size - rank + 1) / pool_size if rank and pool_size else 0.0
    if rank:
        why.append(f"our pool #{rank}")
    thin = s.thin_penalty if un < s.thin_rounds else 0.0
    if thin and un:
        why.append(f"we have only {un} rounds here")
    total = ours - theirs + bonus - thin
    return {
        "score": round(total * 100, 1),
        "ours": round(ours * 100, 1),
        "theirs": round(theirs * 100, 1),
        "their_source": source,
        "pool_bonus": round(bonus * 100, 1),
        "thin_penalty": round(thin * 100, 1),
        "reasons": why,
        "n_ours": un,
        "n_theirs": tn if source == "demos" else fn,
    }


def their_strength(row: dict[str, Any], s: Any) -> tuple[float, int, str]:
    """Their own record on a map (no data of ours): (share above 50 %, how often played, the reason)."""
    td, tf = row.get("them_demo") or {}, row.get("them_faceit") or {}
    tn, tw = int(td.get("rounds") or 0), int(td.get("won") or 0)
    fn, fw = int(tf.get("played") or 0), int(tf.get("won") or 0)
    rp = int((row.get("them_recent") or {}).get("played") or 0)
    if fn:
        return (
            (shrink(fw, fn, s.prior_matches) - 0.5) * s.faceit_scale,
            fn,
            f"FACEIT lifetime {fw}-{fn - fw}" + (f", {rp} of their recent league maps" if rp else ""),
        )
    if tn:
        return shrink(tw, tn, s.prior_rounds) - 0.5, int(td.get("matches") or 0), f"{_pct(tw, tn)} of {tn} demo rounds"
    return 0.0, 0, "never seen on it (no FACEIT record, no demos)"


def their_hint(rows: list[dict[str, Any]], remaining: list[str], action: str, s: Any) -> dict[str, Any]:
    """A hint for their step from their map records only: a ban = the map they play least, then their worst;
    a pick = their best map among those played often enough."""
    by = {r["map"]: r for r in rows}
    cands = [(m, *their_strength(by[m], s)) for m in remaining]
    if action == "ban":
        m, _st, n, why = min(cands, key=lambda c: (c[2], c[1]))
        text = f"they play it least ({why})" if n == 0 or n < s.their_pick_min_matches else f"their weakest ({why})"
    else:
        often = [c for c in cands if c[2] >= s.their_pick_min_matches] or cands
        m, _st, n, why = max(often, key=lambda c: (c[1], c[2]))
        text = f"their best record ({why})"
    return {"map": m, "reason": text}


def sequence(fmt: list[Any], pool_size: int) -> list[tuple[str, str]]:
    """The steps for this pool: the configured ones, cut when one map is left, or extended by alternating bans."""
    steps = [(x.who, x.action) for x in fmt][: max(pool_size - 1, 0)]
    while len(steps) < pool_size - 1:
        steps.append(("first" if len(steps) % 2 == 0 else "second", "ban"))
    return steps


def walk(
    rows: list[dict[str, Any]],
    fmt: list[Any],
    first: str,
    choices: list[str | None],
    s: Any,
) -> dict[str, Any]:
    """The veto step by step. `first` = "us" or "them" (who bans first); `choices[i]` overrides step i (a map name,
    or None to take the suggestion). Our steps: lowest edge banned, highest picked. Their steps: a hint only."""
    pool = [r["map"] for r in rows]
    size = len([r for r in rows if r.get("pool_rank")])
    edges = {r["map"]: edge(r, s, size) for r in rows}
    remaining = list(pool)
    steps, notes = [], []
    for i, (who, action) in enumerate(sequence(fmt, len(pool))):
        actor = "us" if (who == "first") == (first == "us") else "them"
        if actor == "us":
            pick = max if action == "pick" else min
            m = pick(remaining, key=lambda x: (edges[x]["score"], -pool.index(x)))
            e = edges[m]
            word = "best" if action == "pick" else "worst"
            sug = {"map": m, "reason": f"our {word} edge left ({e['score']:+.1f}): " + "; ".join(e["reasons"])}
        else:
            sug = their_hint(rows, remaining, action, s)
        choice = choices[i] if i < len(choices) else None
        if choice and choice not in remaining:
            notes.append(f"step {i + 1}: {choice} is not left in the pool, so the suggestion is used")
            choice = None
        chosen = choice or sug["map"]
        steps.append(
            {
                "step": i + 1,
                "actor": actor,
                "action": action,
                "suggestion": sug,
                "map": chosen,
                "set_by_user": bool(choice),
                "assumed": actor == "them" and not choice,
                "options": list(remaining),
            }
        )
        remaining.remove(chosen)
    left = remaining[0] if remaining else None
    picks = [x["map"] for x in steps if x["action"] == "pick"]
    played = [*picks, *([left] if left else [])]
    return {
        "steps": steps,
        "left": left,
        "played": played,
        "edges": edges,
        "notes": notes,
        "assumed_steps": [x["step"] for x in steps if x["assumed"]],
    }


def side_choice(row: dict[str, Any], s: Any) -> dict[str, Any] | None:
    """Which side to start on if we choose: our CT against their T and our T against their CT (shrunk, with n)."""
    us, th = row.get("us") or {}, row.get("them_demo") or {}
    out = {}
    for ours, theirs in (("CT", "T"), ("T", "CT")):
        u, t = us.get(ours) or {}, th.get(theirs) or {}
        un, tn = int(u.get("rounds") or 0), int(t.get("rounds") or 0)
        if not un:
            return None
        e = shrink(int(u.get("won") or 0), un, s.prior_rounds) - (
            shrink(int(t.get("won") or 0), tn, s.prior_rounds) if tn else 0.5
        )
        out[ours] = {"edge": round(e * 100, 1), "n_ours": un, "n_theirs": tn}
    best = max(out, key=lambda k: out[k]["edge"])
    return {"start": best, "by_side": out, "close": abs(out["CT"]["edge"] - out["T"]["edge"]) < 2.0}
