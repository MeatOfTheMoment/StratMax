"""Playbook (Phase 9e, D-107): known setups and plays, and how well a round matches one. Pure functions.

A play is a template for one map and side: slots (one per player or role) with a position at set times after freeze end,
optional grenades (type, landing spot, time window), an optional target site, and tolerances. A round matches a play
when its players can be paired with the slots (the pairing with the smallest total distance) and they stood near the
slots' positions at those times, the grenades landed where and when the play says, and the bomb went to the target
site. Every part is scored 0..1 and reported, so a match is never a black box and nothing is forced.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from itertools import permutations
from typing import Any

import polars as pl

SIDES = ("T", "CT")
NADE_TYPES = ("smoke", "fire", "flash", "he")  # fire = molotov or incendiary
GRENADE_TYPE = {"flashbang": "flash", "he": "he", "hegrenade": "he", "he_grenade": "he"}
WEIGHTS = {"positions": 0.6, "utility": 0.25, "site": 0.15}
DEAD_DISTANCE = 1e6  # a player who was dead (or not there) at a slot time is "infinitely" far from it


class PlayError(ValueError):
    """A play file or a change to it that can't be used."""


@dataclass
class Slot:
    name: str
    at: dict[float, tuple[float, float, float]]  # seconds after freeze end -> x, y, z
    player: str | None = None  # a fixed player (name or steamid); None = whoever fits best
    buy: str | None = None  # what this slot buys (strat board, 12f)
    job: str | None = None  # what this slot does in the play


@dataclass
class Nade:
    type: str
    land: tuple[float, float, float]
    window: tuple[float, float]  # seconds after freeze end in which it should land
    label: str | None = None


@dataclass
class Play:
    id: str
    name: str
    map: str
    side: str
    team: str = "my team"
    slots: list[Slot] = field(default_factory=list)
    utility: list[Nade] = field(default_factory=list)
    target_site: str | None = None
    buys: list[str] = field(default_factory=list)
    variant_of: str | None = None
    notes: str | None = None
    private: bool = False
    distance: float = 500.0  # a slot counts as "in place" within this many units; the score falls to 0 at 1.5 x
    utility_distance: float = 350.0
    time_tolerance: float = 4.0  # seconds a grenade may land outside its window
    threshold: float = 0.7
    examples: list[dict[str, Any]] = field(default_factory=list)
    shapes: list[dict[str, Any]] = field(default_factory=list)  # strat board drawings (checked by the service)
    created: str | None = None
    updated: str | None = None

    @property
    def times(self) -> list[float]:
        return sorted({t for s in self.slots for t in s.at})


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:60] or "play"


def _num(v: Any, what: str) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError) as exc:
        raise PlayError(f"{what} must be a number, not {v!r}") from exc
    if not math.isfinite(f) or abs(f) > 20000:
        raise PlayError(f"{what} is out of range")
    return f


def _point(v: Any, what: str) -> tuple[float, float, float]:
    if not isinstance(v, list | tuple) or len(v) not in (2, 3):
        raise PlayError(f"{what} must be [x, y] or [x, y, z]")
    x, y = _num(v[0], what), _num(v[1], what)
    z = _num(v[2], what) if len(v) == 3 else 0.0
    return (round(x, 1), round(y, 1), round(z, 1))


def from_dict(d: dict[str, Any]) -> Play:
    """A play from its YAML/JSON form, checked."""
    if not isinstance(d, dict):
        raise PlayError("a play must be a mapping")
    name = str(d.get("name") or "").strip()
    if not name or len(name) > 80:
        raise PlayError("a play needs a name (at most 80 characters)")
    side = str(d.get("side") or "").upper()
    if side not in SIDES:
        raise PlayError("side must be T or CT")
    mp = str(d.get("map") or "").strip().lower()
    if not mp.startswith("de_"):
        raise PlayError("map must be a map name like de_nuke")
    slots = []
    for i, s in enumerate(d.get("slots") or [], 1):
        if not isinstance(s, dict):
            raise PlayError(f"slot {i} must be a mapping")
        at = {}
        for t, p in (s.get("at") or {}).items():
            sec = _num(t, f"slot {i} time")
            if not 0 <= sec <= 200:
                raise PlayError(f"slot {i}: times are seconds after freeze end (0-200)")
            at[round(sec, 1)] = _point(p, f"slot {i} position")
        if not at:
            raise PlayError(f"slot {i} needs at least one position")
        slots.append(
            Slot(
                str(s.get("name") or f"slot {i}")[:40],
                at,
                str(s["player"]) if s.get("player") else None,
                str(s["buy"])[:120] if s.get("buy") else None,
                str(s["job"])[:300] if s.get("job") else None,
            )
        )
    if not 1 <= len(slots) <= 5:
        raise PlayError("a play has 1 to 5 slots")
    nades = []
    for i, u in enumerate(d.get("utility") or [], 1):
        if not isinstance(u, dict) or u.get("type") not in NADE_TYPES:
            raise PlayError(f"grenade {i}: type must be one of {', '.join(NADE_TYPES)}")
        w = u.get("window") or [0, 200]
        if not isinstance(w, list | tuple) or len(w) != 2:
            raise PlayError(f"grenade {i}: window is [from, to] seconds after freeze end")
        a, b = _num(w[0], f"grenade {i} window"), _num(w[1], f"grenade {i} window")
        if b < a:
            raise PlayError(f"grenade {i}: the window ends before it starts")
        nades.append(Nade(u["type"], _point(u.get("land"), f"grenade {i} landing"), (a, b), u.get("label")))
    if len(nades) > 20:
        raise PlayError("at most 20 grenades in a play")
    site = d.get("target_site")
    site = str(site).upper() if site else None
    if site not in (None, "A", "B"):
        raise PlayError("target_site must be A or B")
    tol = d.get("tolerance") or {}
    p = Play(
        id=str(d.get("id") or slug(name)),
        name=name,
        map=mp,
        side=side,
        team=str(d.get("team") or "my team"),
        slots=slots,
        utility=nades,
        target_site=site,
        buys=[str(b) for b in d.get("buys") or []],
        variant_of=d.get("variant_of"),
        notes=(str(d["notes"])[:2000] if d.get("notes") else None),
        private=bool(d.get("private", False)),
        distance=_num(tol.get("distance", 500), "distance tolerance"),
        utility_distance=_num(tol.get("utility_distance", 350), "grenade distance tolerance"),
        time_tolerance=_num(tol.get("time", 4), "time tolerance"),
        threshold=_num(d.get("threshold", 0.7), "threshold"),
        examples=[{"match_id": str(e["match_id"]), "round": int(e["round"])} for e in d.get("examples") or []],
        shapes=[s for s in d.get("shapes") or [] if isinstance(s, dict)][:200],
        created=d.get("created"),
        updated=d.get("updated"),
    )
    if not (50 <= p.distance <= 3000 and 50 <= p.utility_distance <= 3000):
        raise PlayError("distance tolerances must be 50 to 3000 units")
    if not 0.05 <= p.threshold <= 1:
        raise PlayError("threshold must be between 0.05 and 1")
    if not re.fullmatch(r"[a-z0-9-]{1,60}", p.id):
        raise PlayError("a play id is lower-case letters, digits and dashes")
    return p


def to_dict(p: Play) -> dict[str, Any]:
    """The play as stored (YAML) and as sent to the page and the AI. `private` stays in so redaction can see it."""
    return {
        "id": p.id,
        "name": p.name,
        "map": p.map,
        "side": p.side,
        "team": p.team,
        "variant_of": p.variant_of,
        "target_site": p.target_site,
        "buys": p.buys,
        "notes": p.notes,
        "private": p.private,
        "threshold": p.threshold,
        "tolerance": {"distance": p.distance, "utility_distance": p.utility_distance, "time": p.time_tolerance},
        "slots": [
            {
                "name": s.name,
                "player": s.player,
                "buy": s.buy,
                "job": s.job,
                "at": {float(t): list(xyz) for t, xyz in sorted(s.at.items())},
            }
            for s in p.slots
        ],
        "utility": [
            {"type": u.type, "land": list(u.land), "window": list(u.window), **({"label": u.label} if u.label else {})}
            for u in p.utility
        ],
        "examples": p.examples,
        "shapes": p.shapes,
        "created": p.created,
        "updated": p.updated,
    }


# --- round data -------------------------------------------------------------------------------------------------------
def landings(smokes: pl.DataFrame, fires: pl.DataFrame, grenades: pl.DataFrame) -> pl.DataFrame:
    """Where and when each grenade went off: match_id, round_num, type (smoke/fire/flash/he), tick, x, y, z,
    thrower_steamid. Smokes and fires from their own tables, flashes and HEs from the last point of their flight."""
    cols = ["match_id", "round_num", "type", "tick", "x", "y", "z", "thrower_steamid"]
    parts = []
    if smokes.height:
        parts.append(
            smokes.select(
                "match_id",
                "round_num",
                type=pl.lit("smoke"),
                tick="start_tick",
                x="x",
                y="y",
                z="z",
                thrower_steamid="thrower_steamid",
            )
        )
    if fires.height:
        parts.append(
            fires.select(
                "match_id",
                "round_num",
                type=pl.lit("fire"),
                tick="start_tick",
                x="x",
                y="y",
                z="z",
                thrower_steamid="thrower_steamid",
            )
        )
    if grenades.height:
        g = (
            grenades.with_columns(t=pl.col("type").str.to_lowercase().replace_strict(GRENADE_TYPE, default=None))
            .filter(pl.col("t").is_not_null())
            .sort("tick")
            .group_by("match_id", "entity_id", "entity_serial", "start_tick", maintain_order=True)
            .last()
        )
        parts.append(
            g.select(
                "match_id", "round_num", type="t", tick="tick", x="x", y="y", z="z", thrower_steamid="thrower_steamid"
            )
        )
    if not parts:
        return pl.DataFrame(schema={c: pl.Float64 for c in cols}).cast(
            {
                "match_id": pl.String,
                "round_num": pl.Int64,
                "type": pl.String,
                "tick": pl.Int64,
                "thrower_steamid": pl.UInt64,
            }
        )
    return pl.concat(
        [
            p.with_columns(
                pl.col("round_num").cast(pl.Int64),
                pl.col("tick").cast(pl.Int64),
                pl.col("thrower_steamid").cast(pl.UInt64),
                *(pl.col(c).cast(pl.Float64) for c in "xyz"),
            )
            for p in parts
        ]
    ).select(cols)


def _dist2(a: tuple[float, float, float] | list[float], b: tuple[float, float, float] | list[float]) -> float:
    # height counts half: stacked floors (Nuke) must not look like the same spot, small steps shouldn't matter much
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + ((a[2] - b[2]) * 2) ** 2)


def assign(play: Play, players: dict[str, dict[float, tuple | None]], names: dict[str, str] | None = None):
    """Pairs players with slots: the pairing with the smallest total distance over every slot time. A slot with a
    fixed player is only paired with that player (by steamid or name). Returns {slot index: steamid or None}."""
    names = names or {}
    sids = list(players)
    k = len(play.slots)

    def cost(si: int, sid: str | None) -> float:
        if sid is None:
            return DEAD_DISTANCE * len(play.slots[si].at)
        s = play.slots[si]
        if s.player and s.player not in (sid, names.get(sid)):
            return DEAD_DISTANCE * 10 * len(s.at)
        total = 0.0
        for t, xyz in s.at.items():
            pos = players[sid].get(t)
            total += DEAD_DISTANCE if pos is None else _dist2(pos, xyz)
        return total

    pool = sids + [None] * max(0, k - len(sids))
    best, best_cost = None, math.inf
    for perm in permutations(pool, k):
        c = sum(cost(i, sid) for i, sid in enumerate(perm))
        if c < best_cost:
            best, best_cost = perm, c
    return {i: sid for i, sid in enumerate(best or [None] * k)}


def score_round(
    play: Play,
    players: dict[str, dict[float, tuple | None]],
    nades: list[dict[str, Any]],
    plant_site: str | None,
    names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """How well one round of one team matches a play.

    players: steamid -> {time: (x, y, z) or None when dead}; nades: the team's grenades this round as
    {type, t (seconds after freeze end), x, y, z, by}; plant_site: "A", "B" or None."""
    names = names or {}
    pairing = assign(play, players, names)
    slot_rows, pos_scores = [], []
    for i, s in enumerate(play.slots):
        sid = pairing[i]
        checks = []
        for t, xyz in sorted(s.at.items()):
            pos = players.get(sid, {}).get(t) if sid else None
            d = None if pos is None else _dist2(pos, xyz)
            sc = 0.0 if d is None else _falloff(d, play.distance)
            pos_scores.append(sc)
            checks.append(
                {
                    "t": t,
                    "distance": None if d is None else round(d),
                    "in_place": d is not None and d <= play.distance,
                    "dead": sid is not None and pos is None,
                }
            )
        slot_rows.append(
            {"slot": s.name, "player": names.get(sid, sid) if sid else None, "steamid": sid, "checks": checks}
        )
    nade_rows, nade_scores = [], []
    used: set[int] = set()
    for u in play.utility:
        best = None
        for j, n in enumerate(nades):
            if j in used or n["type"] != u.type:
                continue
            d = _dist2((n["x"], n["y"], n["z"]), u.land)
            late = max(0.0, u.window[0] - n["t"], n["t"] - u.window[1])
            if d <= u_dist(play) * 1.5 and late <= play.time_tolerance * 2 and (best is None or d < best[1]):
                best = (j, d, late)
        if best is None:
            nade_scores.append(0.0)
            nade_rows.append({"type": u.type, "label": u.label, "found": False})
            continue
        j, d, late = best
        used.add(j)
        sc = _falloff(d, u_dist(play)) * (1.0 if late <= play.time_tolerance else 0.5)
        nade_scores.append(sc)
        nade_rows.append(
            {
                "type": u.type,
                "label": u.label,
                "found": True,
                "distance": round(d),
                "t": nades[j]["t"],
                "late_s": round(late, 1),
                "by": nades[j].get("by"),
            }
        )
    parts = {"positions": sum(pos_scores) / len(pos_scores) if pos_scores else 0.0}
    if play.utility:
        parts["utility"] = sum(nade_scores) / len(nade_scores)
    if play.target_site:
        parts["site"] = 1.0 if plant_site == play.target_site else (0.25 if plant_site is None else 0.0)
    total = sum(WEIGHTS[k] * v for k, v in parts.items()) / sum(WEIGHTS[k] for k in parts)
    return {
        "play": play.id,
        "score": round(total, 3),
        "matches": total >= play.threshold,
        "parts": {k: round(v, 3) for k, v in parts.items()},
        "slots": slot_rows,
        "utility": nade_rows,
        "plant_site": plant_site,
    }


def _falloff(d: float, tol: float) -> float:
    """1 within the tolerance, falling straight to 0 at 1.5 x the tolerance."""
    return max(0.0, min(1.0, 3 - 2 * d / tol))


def u_dist(play: Play) -> float:
    return play.utility_distance


def template_from_round(
    name: str,
    map_name: str,
    side: str,
    times: list[float],
    players: dict[str, dict[float, tuple | None]],
    names: dict[str, str],
    nades: list[dict[str, Any]],
    plant_site: str | None,
    nade_types: tuple[str, ...] = ("smoke", "fire"),
    team: str = "my team",
) -> Play:
    """A play from one real round: one slot per player alive at the first time (named after the player), their
    positions at each time while alive, the smokes and fires (by default) with a window of +-3 s around when they
    landed, and the planted site as target."""
    slots = []
    for sid, at in players.items():
        pts = {t: p for t, p in at.items() if p is not None}
        if pts and times and min(times) in pts:
            slots.append(
                Slot(names.get(sid, sid), {round(t, 1): tuple(round(v, 1) for v in p) for t, p in pts.items()})
            )
    if not slots:
        raise PlayError("nobody on that team was alive at the first time; pick earlier times")
    util = [
        Nade(
            n["type"],
            (round(n["x"], 1), round(n["y"], 1), round(n["z"], 1)),
            (max(0.0, round(n["t"] - 3, 1)), round(n["t"] + 3, 1)),
            f"{n['type']} {i} ({n.get('by')})",
        )
        for i, n in enumerate(nades, 1)
        if n["type"] in nade_types and 0 <= n["t"] <= max(times) + 5
    ]
    return Play(
        id=slug(name),
        name=name,
        map=map_name,
        side=side,
        team=team,
        slots=slots[:5],
        utility=util[:20],
        target_site=plant_site if side == "T" else None,
    )


def spread(play: Play, rounds: list[dict[str, dict[float, tuple | None]]], names: dict[str, str] | None = None):
    """How far each slot's players stood from the template in example rounds: per slot the median and the largest
    distance over all times, and a suggested distance tolerance (twice the largest slot median, 300 to 1200 units)."""
    per_slot: dict[str, list[float]] = {s.name: [] for s in play.slots}
    for pl_ in rounds:
        pairing = assign(play, pl_, names)
        for i, s in enumerate(play.slots):
            sid = pairing[i]
            for t, xyz in s.at.items():
                pos = pl_.get(sid, {}).get(t) if sid else None
                if pos is not None:
                    per_slot[s.name].append(_dist2(pos, xyz))
    out, typical = [], []
    for nm, ds in per_slot.items():
        ds.sort()
        if ds:
            med = ds[len(ds) // 2]
            typical.append(med)
            out.append({"slot": nm, "median": round(med), "largest": round(ds[-1]), "n": len(ds)})
        else:
            out.append({"slot": nm, "median": None, "largest": None, "n": 0})
    suggest = min(1200, max(300, round(max(typical, default=0) * 2 / 50) * 50))
    return {"slots": out, "suggested_distance": suggest, "examples": len(rounds)}


__all__ = [
    "NADE_TYPES",
    "Nade",
    "Play",
    "PlayError",
    "Slot",
    "assign",
    "from_dict",
    "landings",
    "score_round",
    "slug",
    "spread",
    "template_from_round",
    "to_dict",
]
