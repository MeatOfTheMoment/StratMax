"""Map editor (Phase 9b, D-104): zones, jump spots and low-contrast spots edited on the review page.

Reads and writes the versioned files in `mapdata/<map>/`. Zone edits become a new dated file (zones@<today>.yaml, with
the same `valid_from`, so every match uses it and the older file stays as history); an edit later the same day
replaces that day's file. Jump spots and low-contrast spots are edited in place, header comments kept. Nothing here
reads notes.
"""

from __future__ import annotations

import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl
import yaml

from stratmax.maps import zone_file as ZF
from stratmax.maps.jumps import _newest as newest_jumps_file
from stratmax.maps.jumps import load_jump_spots
from stratmax.maps.zones import _FILE as ZONE_FILE
from stratmax.maps.zones import ZoneMap, from_dict, load_zone_map
from stratmax.queries.load import MatchFilter, norm_map, position_samples_many, select_matches
from stratmax.services.core import App
from stratmax.services.review import map_info
from stratmax.settings.loader import ConfigError

SAMPLE_EVERY_TICKS = 64  # one position per player per second
SAMPLE_MATCHES = 8  # the newest matches on the map
SAMPLE_CAP = 60_000
KINDS = ("jump", "boost", "ladder")
_MAP = re.compile(r"^de_[a-z0-9_]{1,30}$")
LOW_CONTRAST_HEADER = """\
# Low-contrast spots on {map}: places where players are hard to see against the background
# (for example for a colourblind teammate). Used by the vision check (Phase 3b, D-059) to compare a player's fights
# there with their fights elsewhere. Marked by the owner (map editor on the review page, D-104); StratMax does not
# guess these.
#
# Each entry names a zone id from zones@<date>.yaml and, optionally, why (the owner's words).
"""


def _map(name: str) -> str:
    m = norm_map(name) or ""
    if not _MAP.match(m):
        raise ConfigError(f"unknown map {name!r}")
    return m


def _mapdata(app: App) -> Path:
    return app.settings.mapdata_dir


def newest_zone_file(app: App, m: str) -> tuple[Path | None, str | None]:
    folder = _mapdata(app) / m
    files = sorted(
        (mm.group(1), f) for f in (folder.iterdir() if folder.is_dir() else []) if (mm := ZONE_FILE.match(f.name))
    )
    return (files[-1][1], files[-1][0]) if files else (None, None)


def editable_maps(app: App) -> list[str]:
    root = _mapdata(app)
    return sorted(p.name for p in root.iterdir() if p.is_dir() and _MAP.match(p.name)) if root.is_dir() else []


def position_sample(app: App, m: str) -> pl.DataFrame:
    """Alive players' positions (one per second) from the newest stored matches on the map, all scopes: only used to
    show where people stand, never for anyone's profile."""
    matches = select_matches(app.layout, MatchFilter(scope="all", map_name=m), app.timeout)
    if matches.height == 0:
        return pl.DataFrame(schema={"X": pl.Float32, "Y": pl.Float32, "Z": pl.Float32, "last_place_name": pl.String})
    if "played_at" in matches.columns:
        matches = matches.sort("played_at", descending=True, nulls_last=True)
    parts = position_samples_many(
        app.layout, matches["match_id"].head(SAMPLE_MATCHES).to_list(), SAMPLE_EVERY_TICKS, app.timeout
    )
    parts = [p.select("X", "Y", "Z", "last_place_name") for p in parts if p.height]
    df = pl.concat(parts) if parts else pl.DataFrame()
    if df.height > SAMPLE_CAP:
        df = df.sample(SAMPLE_CAP, seed=1)
    return df.filter(pl.col("X").is_not_null() & pl.col("Y").is_not_null() & pl.col("Z").is_not_null())


def editor_state(app: App, map_name: str) -> dict[str, Any]:
    m = _map(map_name)
    path, version = newest_zone_file(app, m)
    doc: dict[str, Any] = {"map": m, "valid_from": "2023-09-27", "places": {}, "polygons": []}
    if path is not None:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or doc
        doc["valid_from"] = str(doc.get("valid_from") or "2023-09-27")
        doc["places"] = doc.get("places") or {}
        doc["polygons"] = doc.get("polygons") or []
    spots, jversion = load_jump_spots(_mapdata(app), m)
    low = _low_contrast(app, m)
    sample = position_sample(app, m)
    places = sorted(p for p in sample["last_place_name"].unique().to_list() if p) if sample.height else []
    names = {p: i for i, p in enumerate(places)}
    return {
        "map": m,
        "maps": editable_maps(app),
        "info": map_info(m),
        "zones": {"version": version, "file": path.name if path else None, "doc": doc},
        "jumps": {"version": jversion, "spots": spots},
        "low_contrast": low,
        # positions as [x, y, z, place index]; the page colours them by zone and outlines follow them
        "positions": {
            "places": places,
            "points": [
                [round(x), round(y), round(z), names.get(p, -1)]
                for x, y, z, p in sample.select("X", "Y", "Z", "last_place_name").iter_rows()
            ],
        },
    }


def _clean_doc(m: str, doc: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ConfigError("the zone document is not an object")
    out = {"map": m, "valid_from": str(doc.get("valid_from") or "2023-09-27")}
    date.fromisoformat(out["valid_from"])
    places = {}
    for pname, spec in (doc.get("places") or {}).items():
        if not isinstance(spec, dict):
            raise ConfigError(f"place {pname!r} is not an object")
        s = {k: (str(v).strip() if v is not None else None) for k, v in spec.items() if k in ZF.PLACE_KEYS}
        places[str(pname)] = {k: v for k, v in s.items() if v}
    out["places"] = places
    polys = []
    for p in doc.get("polygons") or []:
        if not isinstance(p, dict):
            raise ConfigError("a drawn zone is not an object")
        q: dict[str, Any] = {
            "zone": str(p.get("zone") or "").strip(),
            "name": str(p.get("name") or "").strip(),
            "within": [str(w) for w in (p.get("within") or [])],
            "z": [float(v) for v in (p.get("z") or [])],
            "polygon": [[float(a), float(b)] for a, b in (p.get("polygon") or [])],
        }
        if p.get("area"):
            q["area"] = str(p["area"]).strip()
        if any(not math.isfinite(v) for v in q["z"] + [c for pt in q["polygon"] for c in pt]):
            raise ConfigError(f"zone {q['name']!r} has a corner or height that is not a number")
        polys.append(q)
    out["polygons"] = polys
    ZF.check(out)
    return out


def _zone_names(zm: ZoneMap) -> dict[str, str]:
    out = {spec["zone"]: spec.get("name", spec["zone"]) for spec in zm.places.values()}
    out |= {p.zone: p.name for p in zm.polygons}
    return out


def preview_zones(app: App, map_name: str, doc: dict[str, Any]) -> dict[str, Any]:
    """How many sampled stored positions would land in a different zone with the edited zones."""
    m = _map(map_name)
    new_doc = _clean_doc(m, doc)
    old = load_zone_map(_mapdata(app), m)
    new = from_dict(new_doc, m, "edited")
    sample = position_sample(app, m)
    if sample.height == 0:
        return {"positions": 0, "changed": 0, "moves": [], "note": "no stored matches on this map"}
    a = old.assign(sample)["zone"]
    b = new.assign(sample)["zone"]
    moved = pl.DataFrame({"old": a, "new": b}).filter(pl.col("old").ne_missing(pl.col("new")))
    on, nn = _zone_names(old), _zone_names(new)
    moves = [
        {"from": on.get(o, o), "to": nn.get(n, n), "positions": c}
        for o, n, c in moved.group_by("old", "new")
        .len()
        .sort(["len", "old", "new"], descending=[True, False, False], nulls_last=True)
        .head(12)
        .rows()
    ]
    return {
        "positions": sample.height,
        "changed": moved.height,
        "share": round(moved.height / sample.height, 4),
        "moves": moves,
        "note": f"one position per player per second from the newest {SAMPLE_MATCHES} matches on the map",
    }


def save_zones(app: App, map_name: str, doc: dict[str, Any], base_version: str | None) -> dict[str, Any]:
    m = _map(map_name)
    new_doc = _clean_doc(m, doc)
    path, version = newest_zone_file(app, m)
    if version != base_version:
        raise ConfigError("the zone file changed since the editor loaded it; reload the page and make the change again")
    today = date.today().isoformat()
    text_before = path.read_text(encoding="utf-8") if path else ""
    comments = ZF.read_comments(text_before) if path else ZF.Comments(header=[f"# {m} zones (map editor, D-104)."])
    stamp = f"# Edited in the map editor on {today}."
    extra = [] if stamp in comments.header else ["#", stamp] if comments.header else [stamp]
    text = ZF.render(new_doc, comments, extra)
    target = _mapdata(app) / m / f"zones@{today}.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    ZF.write_atomic(target, text)
    zm = load_zone_map(_mapdata(app), m)  # reads back the way every report will
    return {
        "file": f"mapdata/{m}/{target.name}",
        "version": zm.version,
        "previous": f"mapdata/{m}/{path.name}" if path and path != target else None,
        "zones": len(zm.polygons),
        "places": len(zm.places),
    }


# --- import and export of zone files (owner, 2026-12-02, D-123) ------------------------------------------------------
IMPORT_MAX_BYTES = 1_000_000
IMPORT_MAX_ZONES = 500
IMPORT_MAX_CORNERS = 200


def export_zones(app: App, map_name: str) -> tuple[str, str]:
    """The map's current zone file as it is saved (comments kept): (download name, text)."""
    m = _map(map_name)
    path, version = newest_zone_file(app, m)
    if path is None:
        raise ConfigError(f"{m} has no zone file yet: draw zones in the editor first")
    return f"stratmax-{m}-zones-{version}.yaml", path.read_text(encoding="utf-8")


def import_zones(app: App, map_name: str, text: str) -> dict[str, Any]:
    """Read a zone file someone shared (untrusted text): parsed with yaml.safe_load only, size and counts limited,
    checked like a save. Nothing is written: the editor shows the zones as unsaved changes to check and save."""
    m = _map(map_name)
    if not isinstance(text, str) or not text.strip():
        raise ConfigError("the file is empty")
    if len(text.encode("utf-8")) > IMPORT_MAX_BYTES:
        raise ConfigError("the file is larger than 1 MB: not a zone file")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"not a readable YAML file ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or not ("places" in data or "polygons" in data):
        raise ConfigError("not a StratMax zone file (no places or polygons)")
    given = norm_map(str(data.get("map") or m)) or ""
    if given != m:
        raise ConfigError(f"this zone file is for {given}, not {m}: pick that map first")
    polys = data.get("polygons") or []
    if not isinstance(polys, list) or len(polys) > IMPORT_MAX_ZONES:
        raise ConfigError(f"too many zones in the file (at most {IMPORT_MAX_ZONES})")
    if any(isinstance(p, dict) and len(p.get("polygon") or []) > IMPORT_MAX_CORNERS for p in polys):
        raise ConfigError(f"a zone has more than {IMPORT_MAX_CORNERS} corners")
    try:
        doc = _clean_doc(m, data)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"the file has a value StratMax cannot read ({exc})") from exc
    return {
        "doc": doc,
        "zones": len(doc["polygons"]),
        "places": len(doc["places"]),
        "preview": preview_zones(app, m, doc),
    }


def save_jumps(app: App, map_name: str, spots: list[dict[str, Any]], base_version: str | None) -> dict[str, Any]:
    """Replace the spots of the newest jumps file (header comments kept)."""
    m = _map(map_name)
    path = newest_jumps_file(_mapdata(app), m)
    if path is None:
        raise ConfigError(f"no jump spots file for {m} yet (draft one with `stratmax jumps discover`)")
    _, version = load_jump_spots(_mapdata(app), m)
    if version != base_version:
        raise ConfigError("the jump spots file changed since the editor loaded it; reload the page")
    text = path.read_text(encoding="utf-8")
    header = "".join(ln for ln in text.splitlines(keepends=True) if ln.startswith("#"))
    data = yaml.safe_load(text) or {}
    old = {str(s.get("id")): s for s in data.get("spots") or []}
    out, ids = [], set()
    for s in spots:
        sid = str(s.get("id") or "").strip()
        if not re.match(r"^j\d{1,4}$", sid) or sid in ids:
            raise ConfigError(f"jump spot id {sid!r} is missing or used twice")
        ids.add(sid)
        name = str(s.get("name") or "").strip()
        if not name or len(name) > 60:
            raise ConfigError(f"spot {sid}: a name needs 1 to 60 characters")
        kind = str(s.get("kind") or "").strip()
        if kind not in KINDS and kind != str(old.get(sid, {}).get("kind")):
            raise ConfigError(f"spot {name!r}: kind must be jump, boost or ladder")
        try:
            t = [round(float(v)) for v in s["takeoff"]]
            la = [round(float(v)) for v in s["landing"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"spot {name!r} needs takeoff and landing [x, y, z]") from exc
        if len(t) != 3 or len(la) != 3:
            raise ConfigError(f"spot {name!r} needs takeoff and landing [x, y, z]")
        purpose = str(s.get("purpose") or "").strip()[:200] or None
        base = dict(old.get(sid, {}))
        moved = [round(float(v)) for v in base.get("takeoff") or []] != t or [
            round(float(v)) for v in base.get("landing") or []
        ] != la
        base.update({"id": sid, "name": name, "purpose": purpose, "takeoff": t, "landing": la, "kind": kind})
        if moved or "gain" not in base:  # the drafted gain and heading are kept until the spot is moved
            base["gain"] = la[2] - t[2]
            base["heading"] = round(math.degrees(math.atan2(la[1] - t[1], la[0] - t[0])))
        out.append(base)
    data["spots"] = out
    body = header + yaml.safe_dump(data, sort_keys=False, width=110, default_flow_style=None, allow_unicode=True)
    ZF.write_atomic(path, body)
    return {"file": f"mapdata/{m}/{path.name}", "spots": len(out)}


def _low_contrast(app: App, m: str) -> list[dict[str, Any]]:
    path = _mapdata(app) / m / "low_contrast.yaml"
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [
        {"zone": str(s["zone"]), "why": s.get("why")}
        for s in raw.get("spots") or []
        if isinstance(s, dict) and s.get("zone")
    ]


def save_low_contrast(app: App, map_name: str, spots: list[dict[str, Any]]) -> dict[str, Any]:
    m = _map(map_name)
    zm = load_zone_map(_mapdata(app), m)
    known = set(_zone_names(zm)) | set(_zone_names(zm).values())
    out, seen = [], set()
    for s in spots:
        z = str(s.get("zone") or "").strip()
        if z not in known:
            raise ConfigError(f"{z!r} is not a zone on {m}")
        if z in seen:
            continue
        seen.add(z)
        why = str(s.get("why") or "").strip()[:200]
        out.append({"zone": z, "why": why} if why else {"zone": z})
    path = _mapdata(app) / m / "low_contrast.yaml"
    header = LOW_CONTRAST_HEADER.format(map=m.removeprefix("de_").title())
    if path.exists():
        kept = "".join(
            ln
            for ln in path.read_text(encoding="utf-8").splitlines(keepends=True)
            if ln.startswith("#") and "Empty until the owner marks" not in ln
        )
        header = kept or header
    body = header + yaml.safe_dump({"spots": out}, sort_keys=False, width=110, allow_unicode=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    ZF.write_atomic(path, body)
    return {"file": f"mapdata/{m}/low_contrast.yaml", "spots": len(out)}
