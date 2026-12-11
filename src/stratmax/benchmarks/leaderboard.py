"""Leaderboards (Phase 15, D-145): my players ranked among a benchmark preset's players on one stat. Pure functions.

The field is the preset's benchmark players with at least the preset's minimum rounds; my players are measured on
their own matches and placed in that field (they are never part of it, and the field never feeds their numbers).
"""

from __future__ import annotations

from typing import Any

TOP, BOTTOM = 10, 3


def _better(a: float, b: float, higher_is_better: bool) -> bool:
    return a > b if higher_is_better else a < b


def rank_of(value: float, field: list[float], higher_is_better: bool) -> int:
    """1 + how many field values are strictly better (a tie shares the better rank)."""
    return 1 + sum(1 for v in field if _better(v, value, higher_is_better))


def board(
    field: list[dict[str, Any]],
    mine: list[dict[str, Any]],
    higher_is_better: bool,
    min_rounds: int,
    level,
    top: int = TOP,
    bottom: int = BOTTOM,
) -> dict[str, Any]:
    """field rows: name, team, value, n, rounds; mine rows: name, value, n, rounds (steamid optional).

    Returns the ranked field (top, bottom and my players where they fall), my players' places and the median. Field
    rows without a value or under `min_rounds` are left out; my players under it are listed as not ranked."""
    f = [r for r in field if r.get("value") is not None and (r.get("rounds") or 0) >= min_rounds]
    f.sort(key=lambda r: r["value"], reverse=higher_is_better)
    vals = [r["value"] for r in f]
    for r in f:
        r["rank"] = rank_of(r["value"], vals, higher_is_better)
    places, not_ranked = [], []
    for m in mine:
        row = {k: m.get(k) for k in ("name", "steamid", "value", "n", "rounds")}
        if m.get("value") is None or (m.get("rounds") or 0) < min_rounds:
            why = "no value" if m.get("value") is None else f"{m.get('rounds') or 0} rounds, under {min_rounds}"
            not_ranked.append({**row, "why": why})
            continue
        rank = rank_of(m["value"], vals, higher_is_better)
        beaten = sum(1 for v in vals if _better(m["value"], v, higher_is_better))
        ties = sum(1 for v in vals if v == m["value"])
        places.append(
            {
                **row,
                "rank": rank,
                "of": len(vals) + 1,
                "grade": round((beaten + 0.5 * ties) / len(vals) * 100) if vals else None,
                "confidence": level(int(m.get("n") or 0)),
            }
        )
    places.sort(key=lambda r: (r["rank"], -r["value"] if higher_is_better else r["value"]))
    # field and my players in one order (mine before field rows they tie), then the field rows nobody needs to see
    # (not in the top, the bottom or next to one of my players) fold into "gap" rows
    merged: list[dict[str, Any]] = [dict(r, mine=False) for r in f]
    for p in places:
        at = next((i for i, r in enumerate(merged) if not r["mine"] and r["rank"] >= p["rank"]), len(merged))
        merged.insert(
            at,
            {"name": p["name"], "team": "your team", "value": p["value"], "n": p["n"], "rank": p["rank"], "mine": True},
        )
    keep = set()
    for i, r in enumerate(merged):
        if r["mine"]:
            keep.update((i - 1, i, i + 1))
    field_i = [i for i, r in enumerate(merged) if not r["mine"]]
    keep.update(field_i[:top])
    keep.update(field_i[len(field_i) - bottom :] if bottom else [])
    rows: list[dict[str, Any]] = []
    for i, r in enumerate(merged):
        if i in keep:
            rows.append(r)
        elif rows and "gap" in rows[-1]:
            rows[-1]["gap"] += 1
        else:
            rows.append({"gap": 1})
    for r in rows:
        if "gap" not in r:
            r["confidence"] = level(int(r.get("n") or 0))
    median = None
    if vals:
        s = sorted(vals)
        mid = len(s) // 2
        median = s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2
    return {
        "field": len(vals),
        "median": None if median is None else round(median, 2),
        "best": vals[0] if vals else None,
        "rows": rows,
        "mine": places,
        "not_ranked": not_ranked,
    }


__all__ = ["BOTTOM", "TOP", "board", "rank_of"]
