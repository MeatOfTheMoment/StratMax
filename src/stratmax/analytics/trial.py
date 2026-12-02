"""Trials (Phase 7c): trial rounds next to the usual lineup's, and the fit report next to what happened."""

from __future__ import annotations

from typing import Any

THIN = "insufficient"
# fit report KPI -> its threshold in pressure.observe_differences and how it is called
CHECKS = {
    "adr": ("adr", "ADR"),
    "kast": ("kast_pct", "KAST %"),
    "opening_share": ("opening_duel_share", "share of rounds in the first duel"),
    "opening_win_pct": ("opening_win_pct", "opening duel win %"),
}


def roles_check(before: dict[str, Any], during: dict[str, Any]) -> list[dict[str, Any]]:
    """Role labels per side in the fit report (without the trial matches) and in the trial."""
    out = []
    for side in ("CT", "T"):
        b, d = before.get(side), during.get(side)
        row = {
            "what": f"{side} role",
            "expected": sorted(x["role"] for x in b["labels"]) if b else None,
            "seen": sorted(x["role"] for x in d["labels"]) if d else None,
            "n_before": b["evidence"]["rounds"] if b else 0,
            "n_trial": d["evidence"]["rounds"] if d else 0,
        }
        if not b or not d or THIN in (b["confidence"], d["confidence"]):
            row["reading"] = "too few rounds to check"
        elif row["expected"] == row["seen"]:
            row["reading"] = "as expected"
        else:
            row["reading"] = "different from what the fit report showed"
        out.append(row)
    return out


def numbers_check(before: dict[str, Any], during: dict[str, Any], limits: dict[str, float]) -> list[dict[str, Any]]:
    """The player's own numbers before and in the trial. A change is only called one when it passes the observation
    thresholds and neither side is thin. before/during: {kpi: {value, n, confidence}}."""
    out = []
    for k, (limit, text) in CHECKS.items():
        b, d = before.get(k), during.get(k)
        if not b or not d or b["value"] is None or d["value"] is None:
            continue
        row = {"what": text, "before": b["value"], "trial": d["value"], "n_before": b["n"], "n_trial": d["n"]}
        if THIN in (b["confidence"], d["confidence"]):
            row["reading"] = "too few rounds to check"
        elif abs(d["value"] - b["value"]) >= limits[limit]:
            row["reading"] = "higher in the trial" if d["value"] > b["value"] else "lower in the trial"
        else:
            row["reading"] = "about the same"
        out.append(row)
    return out


def overlap_check(before: list[dict[str, Any]], during: list[dict[str, Any]], limit: float) -> list[dict[str, Any]]:
    """Conflicts the fit report expected, and how often the two really set up in the same places in the trial."""
    seen = {(o["map"], o["side"], o["with"]): o for o in during}
    out = []
    for o in before:
        if o["replaced"] or o["overlap"] < limit or o["confidence"] == THIN:
            continue
        d = seen.get((o["map"], o["side"], o["with"]))
        row = {
            "what": f"{o['map']} {o['side']}: same spots as {o['with']}",
            "expected": o["overlap"],
            "seen": d["overlap"] if d else None,
            "n_before": o["n"],
            "n_trial": d["n"] if d else 0,
        }
        if not d or d["confidence"] == THIN:
            row["reading"] = "too few rounds to check"
        else:
            row["reading"] = "still overlaps" if d["overlap"] >= limit else "overlaps less in the trial"
        out.append(row)
    return out


def team_differences(trial: dict[str, Any], usual: dict[str, Any], limits: dict[str, float], where: str) -> list[str]:
    """Round win rate and opening duels: written only when large and neither side is thin. A handful of rounds is thin
    for opening duels too, although each round has one."""
    out = []
    if THIN in (trial["round_wins"]["confidence"], usual["round_wins"]["confidence"]):
        return out
    pairs = (
        ("round win %", trial["round_wins"], usual["round_wins"], limits["round_win_pct"]),
        ("opening duel win %", trial["opening_duels"], usual["opening_duels"], limits["opening_win_pct"]),
    )
    for text, t, u, limit in pairs:
        if t["win_pct"] is None or u["win_pct"] is None or THIN in (t["confidence"], u["confidence"]):
            continue
        if abs(t["win_pct"] - u["win_pct"]) >= limit:
            how = "higher" if t["win_pct"] > u["win_pct"] else "lower"
            out.append(
                f"{where}: {text} {how} with the trial lineup ({t['win_pct']:.0f} vs {u['win_pct']:.0f}; "
                f"n={t['n']} vs {u['n']}, {t['confidence']} and {u['confidence']})"
            )
    return out
