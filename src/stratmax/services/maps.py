"""Map services: zone review pictures and zone coverage on stored demos."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from stratmax.maps.picture import zone_picture
from stratmax.maps.zones import load_zone_map
from stratmax.queries.load import MatchFilter, norm_map, position_samples_many, select_matches
from stratmax.services.core import App


def zones_picture(app: App, map_name: str, out: Path | None = None) -> dict[str, Any]:
    m = norm_map(map_name)
    zm = load_zone_map(app.settings.mapdata_dir, m)
    matches = select_matches(app.layout, MatchFilter(scope="all", map_name=m), app.timeout)
    parts = position_samples_many(app.layout, matches["match_id"].to_list(), 16, app.timeout)
    samples = pl.concat([p for p in parts if p.height]) if any(p.height for p in parts) else None
    out = out or app.settings.project_root / "docs" / "maps" / f"{m}-zones.png"
    res = zone_picture(zm, out, samples)
    res["zone_file"] = f"mapdata/{m}/zones@{zm.version}.yaml" if zm.has_file else None
    res["matches_used"] = matches.height
    if samples is not None:
        assigned = zm.assign(samples)
        res["position_samples"] = assigned.height
        res["share_by_source"] = {
            k: round(v / assigned.height, 4)
            for k, v in assigned.group_by("zone_source").len().sort("zone_source").rows()
        }
    return res


def ensure_map_files() -> dict:
    """awpy's map files, downloaded once when missing (the installer runs this, D-117)."""
    from stratmax.maps.assets import ensure_map_assets

    return ensure_map_assets()
