"""Review picture of a map's zones: the radar, each drawn area numbered and named, and (optionally) the stored
positions coloured by the zone they fall in, so the owner can check zone files without reading coordinates."""

from __future__ import annotations

import colorsys
from pathlib import Path

import polars as pl
from PIL import Image, ImageDraw, ImageFont

from stratmax.maps.assets import radar
from stratmax.maps.zones import ZoneMap


def _colour(i: int, n: int, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = colorsys.hsv_to_rgb((i * 0.618) % 1.0, 0.85, 0.95)
    return int(r * 255), int(g * 255), int(b * 255), alpha


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def zone_picture(zm: ZoneMap, out: Path, samples: pl.DataFrame | None = None) -> dict:
    """Draw the zones (upper level; Nuke's lower level gets its own panel). Returns a legend summary."""
    rd = radar(zm.map_name)
    panels = [("upper", rd.image, lambda z: rd.lower_below is None or z >= rd.lower_below)]
    if rd.lower_image is not None:
        panels.append(("lower", rd.lower_image, lambda z: z < rd.lower_below))
    zone_ids = [p.zone for p in zm.polygons]
    place_ids = [s["zone"] for s in zm.places.values() if s["zone"] not in zone_ids]
    every = zone_ids + place_ids
    colours = {z: _colour(i, len(every)) for i, z in enumerate(every)}
    areas = zm.area_of()
    font, small = _font(18), _font(13)
    images = []
    counts: dict[str, int] = {}
    if samples is not None and samples.height:
        assigned = zm.assign(samples)
        counts = dict(assigned.group_by("zone").len().rows())
    for label, path, keep in panels:
        base = Image.open(path).convert("RGBA")
        img = Image.new("RGBA", base.size, (255, 255, 255, 255))
        img.alpha_composite(base)
        over = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(over)
        if samples is not None and samples.height:
            for x, y, zz, zone in assigned.select("X", "Y", "Z", "zone").iter_rows():
                if keep(zz):
                    u, v = rd.to_pixel(x, y)
                    c = colours.get(zone, (110, 110, 110, 255))
                    d.point((u, v), fill=(*c[:3], 160))
        if samples is not None and samples.height:
            # name every place-based zone at the middle of its positions on this level, with its area in brackets
            lv = assigned.filter(pl.col("zone_source") != "polygon").filter(
                pl.col("Z").map_elements(keep, return_dtype=pl.Boolean)
            )
            mids = lv.group_by("zone").agg(x=pl.col("X").median(), y=pl.col("Y").median(), n=pl.len())
            for zone, mx, my, n in mids.rows():
                if zone is None or n < 50:
                    continue
                u, v = rd.to_pixel(mx, my)
                text = (zm.display_name(zone) or zone) + (f" [{areas[zone]}]" if zone in areas else "")
                box = d.textbbox((u, v), text, font=small, anchor="mm")
                d.rectangle((box[0] - 3, box[1] - 2, box[2] + 3, box[3] + 2), fill=(255, 255, 255, 215))
                d.text((u, v), text, fill=(0, 0, 0, 255), font=small, anchor="mm")
        # Draw in reverse so the first (highest-priority, usually smallest) areas end up on top.
        for i, p in reversed(list(enumerate(zm.polygons, start=1))):
            if not keep((p.z_min + p.z_max) / 2):
                continue
            pts = [rd.to_pixel(x, y) for x, y in p.polygon]
            c = colours[p.zone]
            d.polygon(pts, fill=(*c[:3], 55), outline=(*c[:3], 255), width=3)
            cx = sum(u for u, _ in pts) / len(pts)
            cy = sum(v for _, v in pts) / len(pts)
            d.ellipse((cx - 13, cy - 13, cx + 13, cy + 13), fill=(255, 255, 255, 230), outline=(*c[:3], 255), width=3)
            d.text((cx, cy), str(i), fill=(0, 0, 0, 255), font=font, anchor="mm")
        img = Image.alpha_composite(img, over)
        d2 = ImageDraw.Draw(img)
        d2.text((12, 10), f"{zm.map_name} - {label} level", fill=(0, 0, 0, 255), font=font)
        images.append(img)
    legend_h = 30 + 24 * max(len(zm.polygons), 1)
    width = sum(i.width for i in images)
    canvas = Image.new("RGBA", (width, images[0].height + legend_h), (255, 255, 255, 255))
    x = 0
    for img in images:
        canvas.paste(img, (x, 0))
        x += img.width
    d = ImageDraw.Draw(canvas)
    y = images[0].height + 8
    d.text(
        (12, y),
        "Numbered areas are drawn outlines; labels are the game's place names (team-habit area in brackets):",
        fill=(0, 0, 0),
        font=small,
    )
    legend = []
    for i, p in enumerate(zm.polygons, start=1):
        y += 24
        c = colours[p.zone]
        d.rectangle((14, y + 2, 30, y + 16), fill=c[:3])
        within = f" (inside the game's {', '.join(p.within)})" if p.within else ""
        n = counts.get(p.zone)
        d.text(
            (40, y),
            f"{i}. {p.name}{within}" + (f" - {n} position samples" if n is not None else ""),
            fill=(0, 0, 0),
            font=small,
        )
        legend.append({"number": i, "zone": p.zone, "name": p.name, "samples": n})
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out)
    return {"picture": str(out), "areas": legend}


def jump_picture(map_name: str, spots: list[dict], out: Path) -> dict:
    """Draw each jump spot as a numbered arrow from takeoff to landing (lower level in its own panel)."""
    rd = radar(map_name)
    panels = [("upper", rd.image, lambda z: rd.lower_below is None or z >= rd.lower_below)]
    if rd.lower_image is not None:
        panels.append(("lower", rd.lower_image, lambda z: z < rd.lower_below))
    font, small = _font(18), _font(13)
    images = []
    for label, path, keep in panels:
        base = Image.open(path).convert("RGBA")
        img = Image.new("RGBA", base.size, (255, 255, 255, 255))
        img.alpha_composite(base)
        over = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(over)
        for i, s in enumerate(spots):
            if not keep(s["takeoff"][2]):
                continue
            c = _colour(i, len(spots))
            u0, v0 = rd.to_pixel(s["takeoff"][0], s["takeoff"][1])
            u1, v1 = rd.to_pixel(s["landing"][0], s["landing"][1])
            d.line((u0, v0, u1, v1), fill=c, width=4)
            d.ellipse((u1 - 5, v1 - 5, u1 + 5, v1 + 5), fill=c)  # landing end
            d.ellipse((u0 - 13, v0 - 13, u0 + 13, v0 + 13), fill=(255, 255, 255, 235), outline=c, width=3)
            num = str(s["id"]).lstrip("j")
            d.text((u0, v0), num, fill=(0, 0, 0, 255), font=small, anchor="mm")
        img = Image.alpha_composite(img, over)
        ImageDraw.Draw(img).text((12, 10), f"{map_name} jump spots - {label} level", fill=(0, 0, 0, 255), font=font)
        images.append(img)
    legend_h = 34 + 20 * max(len(spots), 1)
    width = sum(i.width for i in images)
    canvas = Image.new("RGBA", (width, images[0].height + legend_h), (255, 255, 255, 255))
    x = 0
    for img in images:
        canvas.paste(img, (x, 0))
        x += img.width
    d = ImageDraw.Draw(canvas)
    y = images[0].height + 8
    d.text(
        (12, y),
        "Circle = where the jump starts, dot = where it lands. Number = spot id (j1 = 1):",
        fill=(0, 0, 0),
        font=small,
    )
    for i, s in enumerate(spots):
        y += 20
        c = _colour(i, len(spots))
        d.rectangle((14, y + 2, 28, y + 14), fill=c[:3])
        where = f"{s.get('zone_from') or '?'} -> {s.get('zone_to') or '?'}" if s.get("zone_from") else ""
        kind = "" if str(s.get("kind") or "jump") == "jump" else f" [{s['kind']}]"
        d.text(
            (36, y),
            f"{str(s['id']).lstrip('j')}. {s['name']}{kind} - {where} {int(s['gain'])} units up, "
            f"seen {s.get('climbs_seen')}x",
            fill=(0, 0, 0),
            font=small,
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out)
    return {"picture": str(out), "spots": len(spots)}
