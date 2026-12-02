"""Jump spots per map (`mapdata/<map>/jumps@<date>.yaml`, D-072) and weapon movement data (config/weapon_movement.yaml).

Jump spots are game knowledge kept as data: StratMax drafts them from climbing jumps seen in the stored demos, the
owner names them (and deletes wrong ones); a newer dated file replaces an older one.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from stratmax.settings.loader import ConfigError

_FILE = re.compile(r"^jumps@(\d{4}-\d{2}-\d{2})\.yaml$")

HEADER = """# Jump spots on {map}, version {day}. Decision D-072.
#
# DRAFT by StratMax: places where players in the stored demos regularly jumped up onto something (at least {min}
# climbing jumps). Each spot: where the jump starts (takeoff x, y, z), where it lands, how much higher (gain), which
# way it goes (heading in degrees) and how many climbs were seen. Please give each spot a name and a purpose (e.g.
# "boost onto Hut roof", "jump to Heaven from Rafters") and delete spots that aren't real jump spots. Easiest: menu 4.4
# (or `stratmax jumps picture` + `stratmax jumps name`), which shows the spots numbered on the map. Positions are in
# Hammer units, like the zone files.
"""


def load_jump_spots(mapdata_dir: Path, map_name: str) -> tuple[list[dict[str, Any]], str | None]:
    """(spots, file version) from the newest jumps file of the map; ([], None) without a file."""
    folder = mapdata_dir / map_name
    files = sorted(
        (date.fromisoformat(m.group(1)), f)
        for f in (folder.iterdir() if folder.is_dir() else [])
        if (m := _FILE.match(f.name))
    )
    if not files:
        return [], None
    day, path = files[-1]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: not valid YAML ({exc})") from exc
    spots = []
    for i, s in enumerate(data.get("spots") or [], start=1):
        try:
            spot = {
                "id": str(s.get("id") or f"j{i}"),
                "name": str(s.get("name") or f"Jump spot {i}"),
                "purpose": s.get("purpose"),
                "takeoff": [float(v) for v in s["takeoff"]],
                "landing": [float(v) for v in s["landing"]],
                "gain": float(s["gain"]),
                "heading": float(s["heading"]),
                "climbs_seen": s.get("climbs_seen"),
                "kind": s.get("kind"),
                "zone_from": s.get("zone_from"),
                "zone_to": s.get("zone_to"),
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise ConfigError(f"{path}: spot {i} needs takeoff [x, y, z], landing [x, y, z], gain and heading") from exc
        spots.append(spot)
    return spots, day.isoformat()


def write_jump_spots(mapdata_dir: Path, map_name: str, spots: list[dict[str, Any]], min_climbs: int) -> Path:
    """Write a drafted jumps file dated today (never overwrites an existing file of the same date)."""
    day = date.today().isoformat()
    path = mapdata_dir / map_name / f"jumps@{day}.yaml"
    if path.exists():
        raise ConfigError(f"{path.name} already exists; edit it, or delete it to draft again")
    body = {
        "map": map_name,
        "spots": [
            {
                "id": f"j{i}",
                "name": f"Jump spot {i}",
                "purpose": None,
                "takeoff": s["takeoff"],
                "landing": s["landing"],
                "gain": s["gain"],
                "heading": s["heading"],
                "kind": "jump" if s["gain"] <= 70 else "boost or ladder (higher than a jump reaches)",
                "climbs_seen": s["climbs_seen"],
                "zone_from": s.get("zone_from"),
                "zone_to": s.get("zone_to"),
            }
            for i, s in enumerate(spots, start=1)
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    text = HEADER.format(map=map_name, day=day, min=min_climbs) + yaml.safe_dump(
        body, sort_keys=False, width=110, default_flow_style=None
    )
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _newest(mapdata_dir: Path, map_name: str) -> Path | None:
    folder = mapdata_dir / map_name
    files = sorted(
        (date.fromisoformat(m.group(1)), f)
        for f in (folder.iterdir() if folder.is_dir() else [])
        if (m := _FILE.match(f.name))
    )
    return files[-1][1] if files else None


def edit_jump_spot(
    mapdata_dir: Path,
    map_name: str,
    spot: str,
    name: str | None = None,
    purpose: str | None = None,
    kind: str | None = None,
    delete: bool = False,
) -> dict[str, Any]:
    """Name, describe, re-label or delete one spot (by id like "j3", its number "3", or its name) in the newest
    jumps file. The file's comment header is kept; the file is written in one step."""
    import os
    import tempfile

    path = _newest(mapdata_dir, map_name)
    if path is None:
        raise ConfigError(f"no jump spots file for {map_name} yet (draft one with `stratmax jumps discover`)")
    text = path.read_text(encoding="utf-8")
    header = "".join(ln for ln in text.splitlines(keepends=True) if ln.startswith("#"))
    data = yaml.safe_load(text) or {}
    spots = data.get("spots") or []
    key = spot.strip().lower()
    if key.isdigit():
        key = f"j{key}"
    hit = next(
        (
            i
            for i, s in enumerate(spots)
            if str(s.get("id", "")).lower() == key or str(s.get("name", "")).lower() == key
        ),
        None,
    )
    if hit is None:
        raise ConfigError(f"no jump spot {spot!r} on {map_name} (ids: {', '.join(str(s.get('id')) for s in spots)})")
    s = spots[hit]
    if delete:
        spots.pop(hit)
        action = "deleted"
    else:
        if name is not None:
            clean = name.strip()
            if not clean or len(clean) > 60:
                raise ConfigError("a spot name needs 1 to 60 characters")
            s["name"] = clean
        if purpose is not None:
            s["purpose"] = purpose.strip()[:200] or None
        if kind is not None:
            if kind not in ("jump", "boost", "ladder"):
                raise ConfigError("kind must be jump, boost or ladder")
            s["kind"] = kind
        action = "updated"
    data["spots"] = spots
    body = header + yaml.safe_dump(data, sort_keys=False, width=110, default_flow_style=None, allow_unicode=True)
    fd, tmp = tempfile.mkstemp(prefix=".jumps-", suffix=".yaml", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        yaml.safe_load(Path(tmp).read_text(encoding="utf-8"))  # never save a file that doesn't read back
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return {"spot": s.get("id"), "action": action, "name": s.get("name"), "file": str(path), "spots_left": len(spots)}


def jump_only(spots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Spots that are real jumps (ladders and boosts are kept in the file but not judged as made/missed)."""
    return [s for s in spots if not str(s.get("kind") or "jump").startswith(("boost", "ladder"))]


def load_weapon_movement(config_dir: Path) -> tuple[dict[str, float], float, str]:
    """(max speed per weapon, accurate fraction, table id) from config/weapon_movement.yaml."""
    path = config_dir / "weapon_movement.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: can't read weapon movement data ({exc})") from exc
    speeds = {str(k): float(v["max_speed"]) for k, v in (data.get("weapons") or {}).items()}
    return speeds, float(data.get("accurate_fraction", 0.34)), str(data.get("id", "?"))


__all__ = ["edit_jump_spot", "jump_only", "load_jump_spots", "load_weapon_movement", "write_jump_spots"]
