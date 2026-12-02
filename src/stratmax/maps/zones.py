"""Zones (decision D-010): versioned per-map data files, polygons first, the game's place names as fallback."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import numpy as np
import polars as pl
import yaml

from stratmax.settings.loader import ConfigError

_FILE = re.compile(r"^zones@(\d{4}-\d{2}-\d{2})\.yaml$")


@dataclass(frozen=True)
class PolygonZone:
    zone: str
    name: str
    polygon: tuple[tuple[float, float], ...]
    z_min: float
    z_max: float
    within: tuple[str, ...] = ()  # only refine spots whose game place name is one of these (empty = everywhere)
    area: str | None = None  # larger area (A, B, mid, outside...) for team habits; defaults to the place's area


@dataclass
class ZoneMap:
    map_name: str
    version: str | None  # file date, or None when no zone file exists (raw place names are used)
    places: dict[str, dict] = field(default_factory=dict)
    polygons: list[PolygonZone] = field(default_factory=list)
    digest: str = ""  # short hash of the file's content: cached tables are rebuilt when the file is edited (D-104)

    @property
    def has_file(self) -> bool:
        return self.version is not None

    def display_name(self, zone: str | None) -> str | None:
        if zone is None:
            return None
        for p in self.polygons:
            if p.zone == zone:
                return p.name
        for spec in self.places.values():
            if spec["zone"] == zone:
                return spec.get("name", zone)
        return zone

    def area_of(self) -> dict[str, str]:
        """zone id -> area (A, B, mid, outside, ...) for team habits (stacks); zones without an area are left out."""
        out = {spec["zone"]: str(spec["area"]) for spec in self.places.values() if spec.get("area")}
        for p in self.polygons:
            if p.area:
                out[p.zone] = p.area
        return out

    def site_of(self) -> dict[str, str]:
        """zone id -> bombsite letter for the bombsite zones themselves (places marked `site: A`)."""
        return {spec["zone"]: str(spec["site"]) for spec in self.places.values() if spec.get("site")}

    def assign(
        self, df: pl.DataFrame, x: str = "X", y: str = "Y", z: str = "Z", place: str = "last_place_name"
    ) -> pl.DataFrame:
        """Add `zone` and `zone_source` (polygon / place / game_place / unknown) to rows with a position."""
        place_col = pl.col(place).cast(pl.String) if place in df.columns else pl.lit(None, pl.String)
        if self.has_file:
            mapping = {k: v["zone"] for k, v in self.places.items()}
            known = place_col.replace_strict(mapping, default=None, return_dtype=pl.String)
            # a place the file doesn't list (new map version, unchecked file) keeps the game's own name
            raw = pl.when(place_col != "").then(place_col).otherwise(None)
            by_place = pl.coalesce(known, raw)
            src = pl.when(known.is_not_null()).then(pl.lit("place")).when(raw.is_not_null()).then(pl.lit("game_place"))
        else:
            by_place = pl.when(place_col != "").then(place_col).otherwise(None)
            src = pl.when(by_place.is_not_null()).then(pl.lit("game_place"))
        out = df.with_columns(zone=by_place, zone_source=src.otherwise(pl.lit("unknown")))
        if self.polygons and df.height:
            xs = out[x].to_numpy().astype(np.float64)
            ys = out[y].to_numpy().astype(np.float64)
            zs = out[z].to_numpy().astype(np.float64)
            zone = out["zone"].to_numpy().astype(object)
            source = out["zone_source"].to_numpy().astype(object)
            places = (
                out[place].cast(pl.String).fill_null("").to_numpy().astype(object)
                if place in out.columns
                else np.array([""] * len(xs), dtype=object)
            )
            done = np.zeros(len(xs), dtype=bool)
            for poly in self.polygons:
                hit = ~done & (zs >= poly.z_min) & (zs <= poly.z_max) & points_in_polygon(xs, ys, poly.polygon)
                if poly.within:
                    hit &= np.isin(places, list(poly.within))
                zone[hit] = poly.zone
                source[hit] = "polygon"
                done |= hit
            out = out.with_columns(
                zone=pl.Series(zone, dtype=pl.String), zone_source=pl.Series(source, dtype=pl.String)
            )
        return out


def points_in_polygon(xs: np.ndarray, ys: np.ndarray, poly: tuple[tuple[float, float], ...]) -> np.ndarray:
    """Vectorized even-odd ray casting."""
    inside = np.zeros(len(xs), dtype=bool)
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        crosses = (y1 > ys) != (y2 > ys)
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = x1 + (ys - y1) * (x2 - x1) / (y2 - y1)
        inside ^= crosses & (xs < xint)
    return inside


def _parse(path: Path, map_name: str, version: str) -> ZoneMap:
    raw = path.read_bytes()
    try:
        data = yaml.safe_load(raw.decode("utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: not valid YAML ({exc})") from exc
    zm = from_dict(data, map_name, version, str(path))
    zm.digest = hashlib.sha1(raw).hexdigest()[:8]  # noqa: S324 (a change marker, not security)
    return zm


def from_dict(data: dict, map_name: str, version: str | None, path: str = "zones") -> ZoneMap:
    """A zone map from the contents of a zone file (also used for the map editor's preview, D-104)."""
    places = data.get("places") or {}
    for name, spec in places.items():
        if not isinstance(spec, dict) or "zone" not in spec:
            raise ConfigError(f"{path}: place {name!r} needs a zone")
    polys = []
    for p in data.get("polygons") or []:
        try:
            pts = tuple((float(a), float(b)) for a, b in p["polygon"])
            zmin, zmax = (float(v) for v in p.get("z", [-1e9, 1e9]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(
                f"{path}: polygon {p.get('zone')!r} needs zone, polygon [[x, y], ...] and z [min, max]"
            ) from exc
        if len(pts) < 3:
            raise ConfigError(f"{path}: polygon {p.get('zone')!r} needs at least 3 points")
        within = p.get("within") or []
        within = (within,) if isinstance(within, str) else tuple(str(w) for w in within)
        unknown = [w for w in within if w not in places]
        if unknown:
            raise ConfigError(f"{path}: polygon {p['zone']!r} refines unknown place(s) {', '.join(unknown)}")
        area = p.get("area")
        if area is None and len(within) == 1:
            area = places[within[0]].get("area")
        polys.append(
            PolygonZone(
                str(p["zone"]),
                str(p.get("name", p["zone"])),
                pts,
                zmin,
                zmax,
                within,
                None if area is None else str(area),
            )
        )
    return ZoneMap(map_name, version, places, polys)


def load_zone_map(mapdata_dir: Path, map_name: str, when: date | datetime | None = None) -> ZoneMap:
    """The newest zone file for the map that is valid on `when` (or the newest overall)."""
    folder = mapdata_dir / map_name
    files = []
    if folder.is_dir():
        for f in folder.iterdir():
            m = _FILE.match(f.name)
            if m:
                files.append((date.fromisoformat(m.group(1)), f))
    if not files:
        return ZoneMap(map_name, None)
    files.sort()
    when_d = when.date() if isinstance(when, datetime) else when
    chosen = files[-1]
    if when_d is not None:
        valid = [(d, f) for d, f in files if _valid_from(f) <= when_d]
        chosen = valid[-1] if valid else files[0]
    return _parse(chosen[1], map_name, chosen[0].isoformat())


def _valid_from(path: Path) -> date:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    vf = data.get("valid_from")
    if isinstance(vf, str):
        return date.fromisoformat(vf)
    return vf if isinstance(vf, date) else date.min
