"""Radar images and world-to-radar coordinates from awpy's map assets (the only place using awpy.data)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# Nuke, Vertigo and Train have a second radar for the lower level; awpy-data gives the height split.


@dataclass(frozen=True)
class Radar:
    image: Path
    pos_x: float
    pos_y: float
    scale: float
    lower_below: float | None  # heights under this use the lower radar (None = single level)
    lower_image: Path | None

    def to_pixel(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.pos_x) / self.scale, (self.pos_y - y) / self.scale


def radar(map_name: str) -> Radar:
    from awpy import data

    md = data.map_data()[map_name]
    lower = None
    lower_img = None
    sections = md.get("verticalsections") or {}
    if "lower" in sections:
        lower = float(sections["lower"]["AltitudeMax"])
        lower_img = Path(data.radar_path(map_name, lower=True))
    return Radar(
        Path(data.radar_path(map_name)), float(md["pos_x"]), float(md["pos_y"]), float(md["scale"]), lower, lower_img
    )


def ensure_map_assets() -> dict[str, object]:
    """Download awpy's map files (radars, map data, nav meshes) once, when none are on this computer. Used by the
    installer's last step (D-117); needs internet once."""
    from awpy import data

    have = data.local_versions()
    if have:
        return {"downloaded": False, "versions": have}
    path = data.update()
    return {"downloaded": True, "versions": data.local_versions(), "folder": str(path)}
