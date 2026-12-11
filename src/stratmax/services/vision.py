"""Vision check service (Phase 3b, D-059): a player's fights at the owner-marked low-contrast spots of a map against
their fights elsewhere, with their shareable vision notes and how advice should be worded."""

from __future__ import annotations

from typing import Any

import polars as pl

from stratmax.analytics import vision as V
from stratmax.analytics.stats import without_server_slays
from stratmax.queries.load import norm_map
from stratmax.services.analysis import Analysis, AnalysisError, Query, _named, _positions
from stratmax.services.core import App
from stratmax.services.notes import WORDING, Notes
from stratmax.settings.yamlcache import load_yaml

ADVICE = (
    "when a player has a vision note, do not rely on colours in advice (say 'the player by the yellow box', not 'the "
    "red player'); suggest crosshair, HUD and teammate colours that suit the noted colourblind type, and say which "
    "spots were marked as low contrast"
)


def low_contrast_spots(app: App, map_name: str) -> tuple[list[dict[str, Any]], bool]:
    """(spots, file exists) from mapdata/<map>/low_contrast.yaml. Spots name zone ids or zone names."""
    path = app.settings.mapdata_dir / map_name / "low_contrast.yaml"
    if not path.exists():
        return [], False
    raw = load_yaml(path) or {}
    spots = [s for s in raw.get("spots") or [] if isinstance(s, dict) and s.get("zone")]
    return spots, True


def vision_check(app: App, player: str, q: Query, zone: str | None = None) -> dict[str, Any]:
    """Fights by zone (each with the rounds it came from), and at the marked low-contrast spots vs elsewhere.

    With zone (id or name), only that zone, with every fight listed even when there are fewer than 3.
    """
    if not q.map_name:
        raise AnalysisError("the vision check needs a map (spots are per map), e.g. map=nuke")
    a = Analysis(app)
    sid, name = a.resolve_player(player)
    fr = a.context(q, ("kills",))
    zs, zm = _positions(a, fr, sid)
    zs = a.apply(zs, q)
    pr = a.apply(fr.player_rounds.filter(pl.col("steamid") == sid), q)
    if pr.height == 0:
        raise AnalysisError(f"{name} has no rounds that fit these filters")
    fights = V.player_fights(without_server_slays(fr.tables["kills"]), fr.player_rounds, sid).join(
        pr.select("match_id", pl.col("round_num")), on=["match_id", "round_num"]
    )
    # trace every fight to its round: side, the opponent's full name and the time in the round
    m = fr.matches.select("match_id", "team_a_name", "team_b_name")
    ctx = (
        pr.select("match_id", pl.col("round_num").cast(pl.Int64), "side", "team_key")
        .join(m, on="match_id", how="left")
        .join(
            fr.rounds.select("match_id", pl.col("round_num").cast(pl.Int64), "freeze_end_tick").join(
                fr.tick_rates, on="match_id", how="left"
            ),
            on=["match_id", "round_num"],
            how="left",
        )
        .select(
            "match_id",
            "round_num",
            "side",
            "freeze_end_tick",
            "tick_rate",
            opponent=pl.when(pl.col("team_key") == "A").then(pl.col("team_b_name")).otherwise(pl.col("team_a_name")),
        )
    )
    fz = (
        V.with_zone(fights, zs)
        .join(ctx, on=["match_id", "round_num"], how="left")
        .with_columns(seconds=(pl.col("tick") - pl.col("freeze_end_tick")) / pl.col("tick_rate"))
    )

    def level(kind: str, n: int) -> str:
        return getattr(a.cfg.confidence, kind).level(n)

    map_name = norm_map(q.map_name)
    spots, has_file = low_contrast_spots(app, map_name)
    z = next(iter(zm.values()), None)
    ids = {}
    if z is not None:
        for spec in z.places.values():
            ids[spec.get("name", spec["zone"]).lower()] = spec["zone"]
            ids[spec["zone"].lower()] = spec["zone"]
        for p in z.polygons:
            ids[p.name.lower()] = p.zone
            ids[p.zone.lower()] = p.zone
    marked = {ids.get(str(s["zone"]).lower(), str(s["zone"])) for s in spots}
    only = None
    if zone:
        key = zone.strip().lower()
        hit = ids.get(key) or next((zz for zz in fz["zone"].drop_nulls().unique().to_list() if zz.lower() == key), None)
        if hit is None:
            known = sorted({z.display_name(x) or x for x in fz["zone"].drop_nulls().unique().to_list()}) if z else []
            raise AnalysisError(f"no zone called {zone!r} on {map_name}. Zones with fights: {', '.join(known)}")
        only = {hit}
    notes = Notes(app).for_player(sid, ("vision",))
    body: dict[str, Any] = {
        "player": {"steamid": str(sid), "name": name},
        "map": map_name,
        "fights_overall": V.rate(fz, level),
        "fights_by_zone": _named(V.by_zone(fz, level, zones=only), zm),
    }
    out_notes = [
        "a fight won is an enemy kill by the player; a fight lost is their death to an enemy; the zone is where the "
        "player stood; fights_in lists each fight with its match, round, side, opponent and seconds after freeze end",
    ]
    if marked:
        cmp = V.compare_spots(fz, marked, level)
        cmp["by_spot"] = _named(cmp["by_spot"], zm)
        body["low_contrast"] = {
            "spots": [{"zone": ids.get(str(s["zone"]).lower(), s["zone"]), "why": s.get("why")} for s in spots],
            **cmp,
        }
    else:
        body["low_contrast"] = {
            "missing": (
                f"no low-contrast spots are marked for {map_name} yet"
                + ("" if has_file else " (no low_contrast.yaml)")
                + "; the owner marks them in mapdata/<map>/low_contrast.yaml"
            )
        }
    if notes:
        body["vision_notes"] = notes
        body["advice_wording"] = ADVICE
        out_notes.append(WORDING)
    used = fr.matches.filter(pl.col("match_id").is_in(pr["match_id"].unique().to_list()))
    return a.envelope(q, used, pr.height, body, out_notes)


__all__ = ["ADVICE", "low_contrast_spots", "vision_check"]
