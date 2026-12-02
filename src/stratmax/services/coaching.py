"""Drawings on rounds and playlists of rounds (Phase 9d, D-106).

Both are coaching material, not private notes: they live in the catalog (`round_drawings`, `playlists`,
`playlist_items`) and an AI client may read them. Drawings are shapes in game coordinates (so they line up with every
radar and floor), optionally tied to a time range in the round. Playlists are named lists of rounds or moments, made by
hand, from the review page's filters, from the mistake log, or by an AI client (marked as such).
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from typing import Any

import polars as pl

from stratmax.services.analysis import AnalysisError, Query
from stratmax.services.core import App, resolve_match_id
from stratmax.storage import catalog, parquet
from stratmax.version import CATALOG_SCHEMA_VERSION

SHAPES = {
    "line": "a line through the points",
    "arrow": "a line through the points with an arrow head at the last one (a route, a push, a rotation)",
    "zone": "a filled outline through the points (an area to hold, clear or smoke)",
    "text": "a label at the first point",
}
COLOURS = ("yellow", "white", "red", "cyan", "green", "magenta")
AUTHORS = ("owner", "ai")
MAX_SHAPES = 200
MAX_POINTS = 200
MAX_TEXT = 200
MAX_ITEMS = 200
MOMENT_BEFORE_S = 5.0  # a playlist item made from a flagged moment starts this long before it ...
MOMENT_AFTER_S = 5.0  # ... and ends this long after it
COORD_LIMIT = 20000.0  # no CS2 map is larger than this in any direction


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _ready(app: App) -> None:
    with catalog.read(app.layout, app.timeout) as con:
        v = con.execute("SELECT value FROM schema_meta WHERE key = 'catalog_schema_version'").fetchone()
    if v is None or int(v[0]) < CATALOG_SCHEMA_VERSION:
        catalog.migrate(app.layout, app.timeout)


def _round_ticks(app: App, match_id: str, rn: int) -> dict[str, Any]:
    with catalog.read(app.layout, app.timeout) as con:
        r = con.execute(
            "SELECT r.start_tick, r.freeze_end_tick, r.end_tick, coalesce(r.official_end_tick, r.end_tick), "
            "m.tick_rate, m.map_name, r.demo_round FROM rounds r JOIN matches m USING (match_id) "
            "WHERE r.match_id = ? AND r.round_num = ?",
            [match_id, rn],
        ).fetchone()
    if r is None:
        raise AnalysisError(f"match {match_id} has no round {rn}")
    keys = ("start", "freeze_end", "end", "last", "tick_rate", "map", "cs2_round")
    return dict(zip(keys, r, strict=True))


def _seconds(rt: dict[str, Any], tick: int | None) -> float | None:
    return None if tick is None else round((tick - rt["freeze_end"]) / rt["tick_rate"], 1)


def _tick_range(rt: dict[str, Any], from_tick: Any, to_tick: Any) -> tuple[int | None, int | None]:
    def tick(v: Any) -> int | None:
        if v is None or v == "":
            return None
        try:
            t = int(v)
        except (TypeError, ValueError) as exc:
            raise AnalysisError(f"a tick must be a whole number, not {v!r}") from exc
        return min(max(t, rt["start"]), rt["last"])

    a, b = tick(from_tick), tick(to_tick)
    if a is not None and b is not None and b < a:
        raise AnalysisError("the end of the time range is before its start")
    return a, b


def seconds_to_ticks(app: App, match_id: str, rn: int, from_s: float | None, to_s: float | None):
    """Seconds after freeze end (as the review page and the AI speak) -> ticks of that round."""
    rt = _round_ticks(app, match_id, rn)
    conv = lambda s: None if s is None else round(rt["freeze_end"] + float(s) * rt["tick_rate"])  # noqa: E731
    return _tick_range(rt, conv(from_s), conv(to_s))


# --- drawings ---------------------------------------------------------------------------------------------------------
def clean_shapes(shapes: Any) -> list[dict[str, Any]]:
    """Checks shapes from the page or an AI client; keeps only known fields. Raises AnalysisError when invalid."""
    if not isinstance(shapes, list):
        raise AnalysisError("shapes must be a list")
    if len(shapes) > MAX_SHAPES:
        raise AnalysisError(f"at most {MAX_SHAPES} shapes in one drawing")
    out = []
    for i, s in enumerate(shapes, 1):
        if not isinstance(s, dict):
            raise AnalysisError(f"shape {i} is not an object")
        kind = s.get("kind")
        if kind not in SHAPES:
            raise AnalysisError(f"shape {i}: kind must be one of {', '.join(SHAPES)}, not {kind!r}")
        pts = s.get("points")
        if not isinstance(pts, list) or not pts or len(pts) > MAX_POINTS:
            raise AnalysisError(f"shape {i}: give 1 to {MAX_POINTS} points as [x, y] in game units")
        clean_pts = []
        for p in pts:
            if not (isinstance(p, list | tuple) and len(p) == 2):
                raise AnalysisError(f"shape {i}: each point is [x, y]")
            try:
                x, y = float(p[0]), float(p[1])
            except (TypeError, ValueError) as exc:
                raise AnalysisError(f"shape {i}: points must be numbers") from exc
            if not (math.isfinite(x) and math.isfinite(y)) or max(abs(x), abs(y)) > COORD_LIMIT:
                raise AnalysisError(f"shape {i}: a point is off the map")
            clean_pts.append([round(x, 1), round(y, 1)])
        need = {"line": 2, "arrow": 2, "zone": 3, "text": 1}[kind]
        if len(clean_pts) < need:
            raise AnalysisError(f"shape {i}: a {kind} needs at least {need} points")
        text = str(s.get("text") or "")[:MAX_TEXT]
        if kind == "text" and not text.strip():
            raise AnalysisError(f"shape {i}: a text shape needs text")
        colour = s.get("colour") or "yellow"
        if colour not in COLOURS:
            raise AnalysisError(f"shape {i}: colour must be one of {', '.join(COLOURS)}")
        level = s.get("level") or "upper"
        if level not in ("upper", "lower"):
            raise AnalysisError(f"shape {i}: level must be upper or lower")
        shape = {"kind": kind, "points": clean_pts, "colour": colour, "level": level}
        if text:
            shape["text"] = text
        out.append(shape)
    return out


def _drawing_row(r: tuple, rt: dict[str, Any]) -> dict[str, Any]:
    did, mid, rn, ft, tt, title, shapes, author, created, updated = r
    return {
        "id": did,
        "match_id": mid,
        "round": rn,
        "from_tick": ft,
        "to_tick": tt,
        "from_s": _seconds(rt, ft),
        "to_s": _seconds(rt, tt),
        "title": title,
        "shapes": json.loads(shapes or "[]"),
        "author": author,
        "created": created.isoformat(sep=" ", timespec="minutes") if created else None,
        "updated": updated.isoformat(sep=" ", timespec="minutes") if updated else None,
    }


DRAWING_COLS = "drawing_id, match_id, round_num, from_tick, to_tick, title, shapes, author, created_at, updated_at"


def round_drawings(app: App, match: str, rn: int) -> list[dict[str, Any]]:
    _ready(app)
    mid = resolve_match_id(app, match)
    rt = _round_ticks(app, mid, rn)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            f"SELECT {DRAWING_COLS} FROM round_drawings WHERE match_id = ? AND round_num = ? "  # noqa: S608
            "ORDER BY coalesce(from_tick, 0), drawing_id",
            [mid, rn],
        ).fetchall()
    return [_drawing_row(r, rt) for r in rows]


def save_drawing(
    app: App,
    match: str,
    rn: int,
    shapes: Any,
    title: str | None = None,
    from_tick: Any = None,
    to_tick: Any = None,
    author: str = "owner",
    drawing_id: int | None = None,
) -> dict[str, Any]:
    """Create a drawing on a round, or replace the shapes, title and time range of an existing one."""
    _ready(app)
    if author not in AUTHORS:
        raise AnalysisError(f"author must be one of {', '.join(AUTHORS)}")
    mid = resolve_match_id(app, match)
    rt = _round_ticks(app, mid, int(rn))
    clean = clean_shapes(shapes)
    if not clean:
        raise AnalysisError("a drawing needs at least one shape")
    ft, tt = _tick_range(rt, from_tick, to_tick)
    title = (str(title).strip()[:120] or None) if title else None
    now = _now()
    with catalog.write(app.layout, app.timeout) as con:
        if drawing_id is not None:
            old = con.execute(
                "SELECT match_id, round_num FROM round_drawings WHERE drawing_id = ?", [int(drawing_id)]
            ).fetchone()
            if old is None or (old[0], old[1]) != (mid, int(rn)):
                raise AnalysisError(f"no drawing {drawing_id} on this round")
            con.execute(
                "UPDATE round_drawings SET from_tick = ?, to_tick = ?, title = ?, shapes = ?, updated_at = ? "
                "WHERE drawing_id = ?",
                [ft, tt, title, json.dumps(clean), now, int(drawing_id)],
            )
            did = int(drawing_id)
        else:
            did = con.execute(
                "INSERT INTO round_drawings (match_id, round_num, from_tick, to_tick, title, shapes, author, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING drawing_id",
                [mid, int(rn), ft, tt, title, json.dumps(clean), author, now, now],
            ).fetchone()[0]
    return {"saved": did, "drawings": round_drawings(app, mid, int(rn))}


def delete_drawing(app: App, drawing_id: int) -> dict[str, Any]:
    _ready(app)
    with catalog.write(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT match_id, round_num FROM round_drawings WHERE drawing_id = ?", [int(drawing_id)]
        ).fetchone()
        if row is None:
            raise AnalysisError(f"no drawing {drawing_id}")
        con.execute("DELETE FROM round_drawings WHERE drawing_id = ?", [int(drawing_id)])
    return {"deleted": int(drawing_id), "match_id": row[0], "round": row[1]}


def _near_zones(app: App, mid: str, rn: int, map_name: str, points: list[list[float]]) -> list[str | None]:
    """For an AI reader: the zone of the stored player position nearest to each point (within 400 units)."""
    from stratmax.services.analysis import Analysis

    with catalog.read(app.layout, app.timeout) as con:
        row = con.execute(
            "SELECT path FROM match_artifacts WHERE match_id = ? AND table_name = 'ticks'", [mid]
        ).fetchone()
    if not row or not points:
        return [None] * len(points)
    path = (app.layout.root / row[0]).as_posix().replace("'", "''")
    t = parquet.query(
        f"SELECT X, Y, Z, last_place_name FROM read_parquet('{path}') "  # noqa: S608 (fixed fragments, integers)
        f"WHERE round_num = {int(rn)} AND is_alive AND tick % 32 = 0"
    )
    if t.height == 0:
        return [None] * len(points)
    zm = Analysis(app).zone_maps([map_name])[map_name]
    t = zm.assign(t.filter(pl.col("X").is_not_null()))
    xs, ys, zones = t["X"].to_list(), t["Y"].to_list(), t["zone"].to_list()
    out = []
    for px, py in points:
        best, bd = None, 400.0**2
        for x, y, z in zip(xs, ys, zones, strict=True):
            d = (x - px) ** 2 + (y - py) ** 2
            if d < bd:
                best, bd = z, d
        out.append(zm.display_name(best) if best else None)
    return out


def drawings_for_ai(app: App, match: str, rn: int) -> dict[str, Any]:
    """The drawings of one round with the zones their shapes start and end in, for an AI client."""
    mid = resolve_match_id(app, match)
    rt = _round_ticks(app, mid, int(rn))
    rows = round_drawings(app, mid, int(rn))
    for d in rows:
        for s in d["shapes"]:
            ends = [s["points"][0], s["points"][-1]] if len(s["points"]) > 1 else [s["points"][0]]
            names = _near_zones(app, mid, int(rn), rt["map"], ends)
            s["near"] = names if len(names) > 1 else names[:1]
    return {
        "match_id": mid,
        "round": int(rn),
        "cs2_round": rt["cs2_round"],
        "map": rt["map"],
        "drawings": rows,
        "shape_kinds": SHAPES,
        "notes": [
            "drawings are the user's coaching material, not private notes; points are game coordinates (x, y)",
            "from_s / to_s are seconds after freeze end (null = whole round); `near` names the zone of the stored "
            "player position closest to a shape's first and last point (within 400 units), when there is one",
        ],
    }


# --- playlists --------------------------------------------------------------------------------------------------------
def _playlist_id(con, ref: str | int) -> tuple[int, str]:
    if isinstance(ref, int) or str(ref).isdigit():
        row = con.execute("SELECT playlist_id, name FROM playlists WHERE playlist_id = ?", [int(ref)]).fetchone()
        if row:
            return int(row[0]), row[1]
    row = con.execute(
        "SELECT playlist_id, name FROM playlists WHERE lower(name) = lower(?)", [str(ref).strip()]
    ).fetchone()
    if row is None:
        names = [r[0] for r in con.execute("SELECT name FROM playlists ORDER BY name").fetchall()]
        raise AnalysisError(f"no playlist {ref!r}" + (f"; playlists: {', '.join(names)}" if names else ""))
    return int(row[0]), row[1]


def list_playlists(app: App) -> dict[str, Any]:
    _ready(app)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT p.playlist_id, p.name, p.description, p.made_by, p.recipe, p.created_at, count(i.seq) "
            "FROM playlists p LEFT JOIN playlist_items i USING (playlist_id) "
            "GROUP BY ALL ORDER BY p.created_at DESC"
        ).fetchall()
    return {
        "playlists": [
            {
                "id": r[0],
                "name": r[1],
                "description": r[2],
                "made_by": r[3],
                "made_from": json.loads(r[4]) if r[4] else None,
                "created": r[5].isoformat(sep=" ", timespec="minutes") if r[5] else None,
                "items": r[6],
            }
            for r in rows
        ]
    }


def get_playlist(app: App, ref: str | int) -> dict[str, Any]:
    _ready(app)
    with catalog.read(app.layout, app.timeout) as con:
        pid, _name = _playlist_id(con, ref)
        p = con.execute(
            "SELECT playlist_id, name, description, made_by, recipe, created_at FROM playlists WHERE playlist_id = ?",
            [pid],
        ).fetchone()
        items = con.execute(
            "SELECT i.seq, i.match_id, i.round_num, i.from_tick, i.to_tick, i.comment, m.map_name, m.team_a_name, "
            "m.team_b_name, m.played_at, r.freeze_end_tick, m.tick_rate, r.demo_round, r.score_a_before, "
            "r.score_b_before, (SELECT count(*) FROM round_drawings d WHERE d.match_id = i.match_id "
            "AND d.round_num = i.round_num) FROM playlist_items i LEFT JOIN matches m USING (match_id) "
            "LEFT JOIN rounds r ON r.match_id = i.match_id AND r.round_num = i.round_num "
            "WHERE i.playlist_id = ? ORDER BY i.seq",
            [pid],
        ).fetchall()
    out = []
    for it in items:
        seq, mid, rn, ft, tt, comment, mp, ta, tb, played, fe, rate, demo_round, sa, sb, nd = it

        def sec(t, fe=fe, rate=rate):
            return None if t is None or fe is None else round((t - fe) / rate, 1)

        out.append(
            {
                "seq": seq,
                "match_id": mid,
                "round": rn,
                "cs2_round": demo_round,
                "map": mp,
                "teams": f"{ta} vs {tb}" if ta else None,
                "score_before": [sa, sb],
                "played_at": played.date().isoformat() if played else None,
                "from_tick": ft,
                "to_tick": tt,
                "from_s": sec(ft),
                "to_s": sec(tt),
                "comment": comment,
                "drawings": nd,
                "missing": mp is None,  # the match was deleted
            }
        )
    return {
        "id": p[0],
        "name": p[1],
        "description": p[2],
        "made_by": p[3],
        "made_from": json.loads(p[4]) if p[4] else None,
        "created": p[5].isoformat(sep=" ", timespec="minutes") if p[5] else None,
        "items": out,
        "notes": ["from_s / to_s are seconds after freeze end; no range = the whole round"],
    }


def _insert_items(con, pid: int, items: list[dict[str, Any]]) -> int:
    start = con.execute("SELECT coalesce(max(seq), 0) FROM playlist_items WHERE playlist_id = ?", [pid]).fetchone()[0]
    have = con.execute("SELECT count(*) FROM playlist_items WHERE playlist_id = ?", [pid]).fetchone()[0]
    if have + len(items) > MAX_ITEMS:
        raise AnalysisError(f"a playlist holds at most {MAX_ITEMS} items (this one has {have})")
    for i, it in enumerate(items, 1):
        con.execute(
            "INSERT INTO playlist_items VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                pid,
                start + i,
                it["match_id"],
                int(it["round"]),
                it.get("from_tick"),
                it.get("to_tick"),
                (str(it.get("comment") or "").strip()[:500] or None),
            ],
        )
    return len(items)


def _moment_comment(e: dict[str, Any]) -> str:
    kind = e["type"].replace("_", " ")
    return f"{kind}: {e.get('player') or ''}. {e.get('explanation') or ''}".strip()


def _items_from_filters(
    app: App, filters, mistake_types: list[str] | None, limit: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from stratmax.services import mapviews as MV

    sel = MV.select_rounds(app, filters)
    rounds = sel.rounds.sort(["played_at", "match_id", "round_num"])
    recipe: dict[str, Any] = {"filters": filters.described(), "who": sel.name}
    if not mistake_types:
        items = [
            {"match_id": m, "round": int(r), "comment": None}
            for m, r in rounds.select("match_id", "round_num").iter_rows()
        ]
        recipe["rounds_fitting"] = len(items)
        return items[:limit], recipe
    from stratmax.services.mistakes import mistake_log

    q = Query(map_name=filters.map_name, match_type=filters.match_type, match=filters.match, scope=filters.scope)
    log = mistake_log(app, None, q, list(mistake_types), limit=100000)
    pr = sel.fr.player_rounds.with_columns(pl.col("round_num").cast(pl.Int64)).join(
        rounds.select("match_id", "round_num", "team_key"), on=["match_id", "round_num", "team_key"]
    )
    if sel.steamid is not None:
        pr = pr.filter(pl.col("steamid") == sel.steamid)
    keep = {(m, int(r), int(s)) for m, r, s in pr.select("match_id", "round_num", "steamid").iter_rows()}
    rates = dict(rounds.select("match_id", "tick_rate").unique().iter_rows())
    order = {(m, int(r)): i for i, (m, r) in enumerate(rounds.select("match_id", "round_num").iter_rows())}
    entries = [e for e in log["entries"] if (e["match_id"], int(e["round"]), int(e["steamid"])) in keep]
    entries.sort(key=lambda e: (order[(e["match_id"], int(e["round"]))], e["tick"]))
    items = []
    for e in entries:
        rate = float(rates.get(e["match_id"], 64.0))
        items.append(
            {
                "match_id": e["match_id"],
                "round": int(e["round"]),
                "from_tick": int(e["tick"] - MOMENT_BEFORE_S * rate),
                "to_tick": int(e["tick"] + MOMENT_AFTER_S * rate),
                "comment": _moment_comment(e),
            }
        )
    recipe["mistake_types"] = list(mistake_types)
    recipe["moments_fitting"] = len(items)
    return items[:limit], recipe


def create_playlist(
    app: App,
    name: str,
    description: str | None = None,
    made_by: str = "owner",
    filters=None,
    mistake_types: list[str] | None = None,
    limit: int = 100,
    items: list[dict[str, Any]] | None = None,
    recipe: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A new playlist: empty (made by hand), every round that fits `filters` (MapFilters, the review page's filters),
    or every flagged moment of `mistake_types` in those rounds (5 s before to 5 s after each)."""
    _ready(app)
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise AnalysisError("give the playlist a name (at most 80 characters)")
    if made_by not in AUTHORS:
        raise AnalysisError(f"made_by must be one of {', '.join(AUTHORS)}")
    if mistake_types and filters is None:
        raise AnalysisError("a playlist of flagged moments needs a map (and optionally a team or player)")
    limit = max(1, min(int(limit), MAX_ITEMS))
    if items is not None:  # ready-made items (e.g. the rounds where a play was run)
        items = items[:limit]
    elif filters is None:
        items = []
    else:
        items, recipe = _items_from_filters(app, filters, mistake_types, limit)
    if filters is not None and not items:
        raise AnalysisError(
            "no flagged moments of these kinds in the picked rounds, so the playlist would be empty"
            if mistake_types
            else "no rounds fit these filters, so the playlist would be empty"
        )
    now = _now()
    with catalog.write(app.layout, app.timeout) as con:
        if con.execute("SELECT 1 FROM playlists WHERE lower(name) = lower(?)", [name]).fetchone():
            raise AnalysisError(f"there is already a playlist called {name!r}")
        pid = con.execute(
            "INSERT INTO playlists (name, description, made_by, recipe, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING playlist_id",
            [
                name,
                (description or "").strip()[:500] or None,
                made_by,
                json.dumps(recipe) if recipe else None,
                now,
                now,
            ],
        ).fetchone()[0]
        _insert_items(con, pid, items)
    out = get_playlist(app, pid)
    if recipe:
        fitting = recipe.get("moments_fitting", recipe.get("rounds_fitting", len(items)))
        if fitting > len(items):
            out["notes"].append(f"{len(items)} of {fitting} fitting items kept (limit {limit})")
    return out


def add_to_playlist(
    app: App,
    ref: str | int,
    match: str,
    rn: int,
    from_tick: Any = None,
    to_tick: Any = None,
    comment: str | None = None,
) -> dict[str, Any]:
    _ready(app)
    mid = resolve_match_id(app, match)
    rt = _round_ticks(app, mid, int(rn))
    ft, tt = _tick_range(rt, from_tick, to_tick)
    with catalog.write(app.layout, app.timeout) as con:
        pid, _ = _playlist_id(con, ref)
        _insert_items(
            con, pid, [{"match_id": mid, "round": int(rn), "from_tick": ft, "to_tick": tt, "comment": comment}]
        )
        con.execute("UPDATE playlists SET updated_at = ? WHERE playlist_id = ?", [_now(), pid])
    return get_playlist(app, pid)


def remove_item(app: App, ref: str | int, seq: int) -> dict[str, Any]:
    _ready(app)
    with catalog.write(app.layout, app.timeout) as con:
        pid, _ = _playlist_id(con, ref)
        con.execute("DELETE FROM playlist_items WHERE playlist_id = ? AND seq = ?", [pid, int(seq)])
    return get_playlist(app, pid)


def move_item(app: App, ref: str | int, seq: int, delta: int) -> dict[str, Any]:
    """Swap an item with its neighbour (delta -1 = earlier, +1 = later)."""
    _ready(app)
    with catalog.write(app.layout, app.timeout) as con:
        pid, _ = _playlist_id(con, ref)
        seqs = [
            r[0]
            for r in con.execute("SELECT seq FROM playlist_items WHERE playlist_id = ? ORDER BY seq", [pid]).fetchall()
        ]
        if int(seq) in seqs:
            i = seqs.index(int(seq))
            j = i + (1 if int(delta) > 0 else -1)
            if 0 <= j < len(seqs):
                a, b = seqs[i], seqs[j]
                con.execute("UPDATE playlist_items SET seq = -1 WHERE playlist_id = ? AND seq = ?", [pid, a])
                con.execute("UPDATE playlist_items SET seq = ? WHERE playlist_id = ? AND seq = ?", [a, pid, b])
                con.execute("UPDATE playlist_items SET seq = ? WHERE playlist_id = ? AND seq = -1", [b, pid])
    return get_playlist(app, pid)


def delete_playlist(app: App, ref: str | int) -> dict[str, Any]:
    _ready(app)
    with catalog.write(app.layout, app.timeout) as con:
        pid, name = _playlist_id(con, ref)
        con.execute("DELETE FROM playlist_items WHERE playlist_id = ?", [pid])
        con.execute("DELETE FROM playlists WHERE playlist_id = ?", [pid])
    return {"deleted": name}


__all__ = [
    "COLOURS",
    "SHAPES",
    "add_to_playlist",
    "clean_shapes",
    "create_playlist",
    "delete_drawing",
    "delete_playlist",
    "drawings_for_ai",
    "get_playlist",
    "list_playlists",
    "move_item",
    "remove_item",
    "round_drawings",
    "save_drawing",
    "seconds_to_ticks",
]
