"""Clip export (Phase 9d, D-106): part of a 2D round replay, with its drawings, as an animated GIF in data/exports/.

Drawn with Pillow from the same stored round payload the review page uses (positions every 8 ticks = 8 frames per
second at 64 tick), so nothing is re-parsed. Local only; private notes and voice are never part of a clip.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from stratmax.services import review as RV
from stratmax.services.analysis import AnalysisError
from stratmax.services.coaching import round_drawings
from stratmax.services.core import App, resolve_match_id

MAX_SECONDS = 60.0
SIZES = (512, 640, 800)
SIDE_COLOUR = {"T": (236, 160, 40), "CT": (60, 170, 230)}
SHAPE_COLOUR = {
    "yellow": (255, 214, 10),
    "white": (245, 245, 245),
    "red": (255, 70, 70),
    "cyan": (60, 220, 230),
    "green": (90, 220, 110),
    "magenta": (235, 90, 235),
}
NADE_COLOUR = {"flashbang": (255, 255, 255), "smoke": (185, 194, 204), "he": (255, 77, 77)}
SIDE_NAMES = {"terrorist": "T", "counter-terrorist": "CT", "t": "T", "ct": "CT"}
SMOKE_RADIUS = 144.0  # game units
FIRE_RADIUS = 110.0


def _font(size: int):
    for name in ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _interp(frames: dict, sid: str, tick: float) -> list | None:
    ticks = frames["tick"]
    import bisect

    i = max(0, bisect.bisect_right(ticks, tick) - 1)
    a = frames["players"][sid][i]
    if a is None:
        return None
    if i + 1 < len(ticks) and frames["players"][sid][i + 1] is not None and a[5]:
        b = frames["players"][sid][i + 1]
        f = (tick - ticks[i]) / (ticks[i + 1] - ticks[i])
        return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3], a[4], a[5]]
    return a


def export_clip(
    app: App,
    match: str,
    rn: int,
    from_tick: int,
    to_tick: int,
    level: str | None = None,
    with_drawings: bool = True,
    size: int = 640,
    seconds: tuple[float, float] | None = None,
    players: list[str] | None = None,
) -> dict[str, Any]:
    """Writes data/exports/clips/<match>_r<round>_<from>-<to>s.gif and returns its path, length and size.

    `seconds` (after freeze end) replaces from_tick/to_tick when given (the chat's make_replay_clip, D-145);
    `players` (names or steamids) are drawn with a ring and the others dimmer."""
    mid = resolve_match_id(app, match)
    rp = RV.round_replay(app, mid, int(rn))
    rate = rp["tick_rate"]
    lo, hi = rp["ticks"]["start"], rp["ticks"]["last"]
    if seconds is not None:
        fe0 = rp["ticks"]["freeze_end"]
        from_tick, to_tick = round(fe0 + float(seconds[0]) * rate), round(fe0 + float(seconds[1]) * rate)
    focus = _focus(rp["players"], players)
    a, b = max(int(from_tick), lo), min(int(to_tick), hi)
    if b <= a:
        raise AnalysisError("the clip's end must be after its start")
    if (b - a) / rate > MAX_SECONDS + 0.01:
        raise AnalysisError(f"a clip is at most {MAX_SECONDS:.0f} seconds long")
    if size not in SIZES:
        raise AnalysisError(f"size must be one of {', '.join(map(str, SIZES))}")
    mi = RV.map_info(rp["map"])
    if level not in (None, "upper", "lower") or (level == "lower" and not mi["has_lower"]):
        raise AnalysisError("level must be upper, or lower on a map with two radar levels")
    level = level or "upper"
    k = size / 1024.0

    def px(x: float, y: float) -> tuple[float, float]:
        return ((x - mi["pos_x"]) / mi["scale"] * k, (mi["pos_y"] - y) / mi["scale"] * k)

    def on_level(z: float) -> bool:
        return mi["lower_below"] is None or (level == "lower") == (z < mi["lower_below"])

    radar = Image.open(RV.radar_file(rp["map"], level == "lower")).convert("RGB").resize((size, size))
    radar = Image.blend(radar, Image.new("RGB", radar.size, (8, 9, 12)), 0.3)
    drawings = round_drawings(app, mid, int(rn)) if with_drawings else []
    font, small = _font(max(12, size // 40)), _font(max(10, size // 56))
    step = 8  # one frame per stored position sample (8 fps at 64 tick)
    ticks = list(range(a, b + 1, step))
    fe = rp["ticks"]["freeze_end"]
    plant = None  # where and when the bomb was planted: the planter's position at that moment
    ev = next((e for e in rp["bomb"] if e["event"] == "bomb planted"), None)
    if ev:
        ptick = fe + ev["t"] * rate
        sid = next((s for s, p in rp["players"].items() if p["name"] == ev["player"]), None)
        pos = _interp(rp["frames"], sid, ptick) if sid else None
        if pos:
            plant = {"tick": ptick, "x": pos[0], "y": pos[1]}
    frames: list[Image.Image] = []
    for tick in ticks:
        im = radar.copy()
        d = ImageDraw.Draw(im, "RGBA")
        for u in rp["utility"]:
            if u["kind"] in ("smoke", "fire") and u["from"] <= tick <= u["to"]:
                x, y = px(u["x"], u["y"])
                r = (SMOKE_RADIUS if u["kind"] == "smoke" else FIRE_RADIUS) / mi["scale"] * k
                col = (190, 196, 204, 150) if u["kind"] == "smoke" else (255, 120, 30, 120)
                if not on_level(u["z"]):
                    col = (*col[:3], col[3] // 3)
                d.ellipse((x - r, y - r, x + r, y + r), fill=col)
            elif u["kind"] == "throw" and u["from"] <= tick <= u["to"]:
                pts = [p for p in u["path"] if p[3] <= tick]
                if pts:
                    x, y = px(pts[-1][0], pts[-1][1])
                    c = NADE_COLOUR.get(u["type"], (255, 138, 31))
                    d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(*c, 230))
        for dr in drawings:
            if (dr["from_tick"] or lo) <= tick <= (dr["to_tick"] or hi):
                for s in dr["shapes"]:
                    c = SHAPE_COLOUR[s["colour"]]
                    alpha = 255 if s["level"] == level or not mi["has_lower"] else 90
                    pts = [px(p[0], p[1]) for p in s["points"]]
                    if s["kind"] == "zone":
                        d.polygon(pts, fill=(*c, alpha // 4), outline=(*c, alpha))
                    elif s["kind"] in ("line", "arrow"):
                        d.line(pts, fill=(*c, alpha), width=max(2, size // 220), joint="curve")
                        if s["kind"] == "arrow" and len(pts) > 1:
                            (x1, y1), (x2, y2) = pts[-2], pts[-1]
                            ang, hl = math.atan2(y2 - y1, x2 - x1), size / 60
                            head = [
                                (x2, y2),
                                (x2 - hl * math.cos(ang - 0.45), y2 - hl * math.sin(ang - 0.45)),
                                (x2 - hl * math.cos(ang + 0.45), y2 - hl * math.sin(ang + 0.45)),
                            ]
                            d.polygon(head, fill=(*c, alpha))
                    if s.get("text"):
                        x, y = pts[0]
                        d.text(
                            (x + 4, y - 4),
                            s["text"],
                            fill=(*c, alpha),
                            font=small,
                            stroke_width=2,
                            stroke_fill=(0, 0, 0, alpha),
                        )
        if plant and tick >= plant["tick"]:
            x, y = px(plant["x"], plant["y"])
            d.rectangle((x - 4, y - 4, x + 4, y + 4), fill=(255, 43, 43, 220))
        for kill in rp["kills"]:
            if kill["tick"] <= tick and kill["x"] is not None:
                x, y = px(kill["x"], kill["y"])
                c = SIDE_COLOUR.get(SIDE_NAMES.get(str(kill["victim_side"]).lower(), ""), (200, 200, 200))
                al = 200 if on_level(kill["z"] or 0) else 70
                d.line((x - 4, y - 4, x + 4, y + 4), fill=(*c, al), width=2)
                d.line((x - 4, y + 4, x + 4, y - 4), fill=(*c, al), width=2)
        for sid, p in rp["players"].items():
            pos = _interp(rp["frames"], sid, tick)
            if not pos or not pos[5]:
                continue
            x, y = px(pos[0], pos[1])
            c = SIDE_COLOUR.get(p["side"], (220, 220, 220))
            al = 255 if on_level(pos[2]) else 90
            if focus and sid not in focus:
                al = min(al, 110)
            r = size / 110
            if focus and sid in focus:
                d.ellipse((x - r * 1.9, y - r * 1.9, x + r * 1.9, y + r * 1.9), outline=(255, 255, 255, al), width=2)
            yaw = math.radians(pos[3])
            d.line((x, y, x + math.cos(yaw) * r * 2.6, y - math.sin(yaw) * r * 2.6), fill=(255, 255, 255, al), width=2)
            d.ellipse((x - r, y - r, x + r, y + r), fill=(*c, al), outline=(0, 0, 0, al))
            d.text(
                (x + r + 2, y - r - 2),
                str(p["name"] or "")[:14],
                fill=(235, 235, 235, al),
                font=small,
                stroke_width=1,
                stroke_fill=(0, 0, 0, al),
            )
        secs = (tick - fe) / rate
        head = f"Round {rn}  ·  {secs:+.1f} s after freeze end" if secs < 0 else f"Round {rn}  ·  {secs:.1f} s"
        d.rectangle((0, 0, size, font.size + 10), fill=(10, 12, 15, 200))
        d.text((8, 4), head, fill=(240, 240, 240), font=font)
        frames.append(im)
    pal = frames[0].quantize(colors=200, method=Image.Quantize.MEDIANCUT)
    gif = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    out_dir = folder(app)
    out_dir.mkdir(parents=True, exist_ok=True)
    s_from, s_to = round((a - fe) / rate), round((b - fe) / rate)
    safe = re.sub(r"[^A-Za-z0-9_-]", "", mid)
    extra = "" if size == 640 else f"_{size}"
    if focus:  # a focused clip gets its own name, so it never replaces the plain one
        import hashlib

        extra += "_f" + hashlib.sha256(",".join(sorted(focus)).encode()).hexdigest()[:6]
    path: Path = out_dir / f"{safe}_r{int(rn)}_{s_from}-{s_to}s_{level}{extra}.gif"
    tmp = path.with_suffix(".tmp")
    gif[0].save(tmp, format="GIF", save_all=True, append_images=gif[1:], duration=round(1000 * step / rate), loop=0)
    tmp.replace(path)
    return {
        "file": str(path),
        "seconds": round((b - a) / rate, 1),
        "frames": len(gif),
        "bytes": path.stat().st_size,
        "level": level,
        "drawings": len(drawings),
        "from_seconds": s_from,
        "to_seconds": s_to,
        "focus": sorted(rp["players"][x]["name"] for x in focus) if focus else [],
        "notes": ["a GIF plays at real time (8 frames per second); notes and voice are never part of a clip"],
    }


def folder(app: App) -> Path:
    """Where clips go: data/exports/clips."""
    return Path(app.layout.root) / "exports" / "clips"


def _focus(players: dict[str, dict[str, Any]], wanted: list[str] | None) -> set[str]:
    """The replay's player keys for these names or steamids (any case); unknown names raise with the names known."""
    if not wanted:
        return set()
    by = {}
    for sid, p in players.items():
        by[str(sid).lower()] = sid
        if p.get("name"):
            by[str(p["name"]).lower()] = sid
    out, unknown = set(), []
    for w in wanted:
        k = by.get(str(w).strip().lower())
        if k is None:
            unknown.append(str(w))
        else:
            out.add(k)
    if unknown:
        known = ", ".join(sorted(str(p.get("name")) for p in players.values()))
        raise AnalysisError(f"no player {', '.join(unknown)} in this round; players: {known}")
    return out


__all__ = ["MAX_SECONDS", "SIZES", "export_clip", "folder"]
