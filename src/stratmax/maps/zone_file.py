"""Writing zone files from the map editor (Phase 9b, D-104) without losing the owner's comments.

A zone file is read with PyYAML, which drops comments, so the editor writes the file itself in the usual layout
(places one per line, polygons as blocks) and puts the comments of the previous version back: the header, the
comment block above `places:` and `polygons:`, comment lines above an entry and comments at the end of a line.
Comments are found again by place name, or by polygon zone id and field. A comment whose entry was deleted is dropped.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from stratmax.settings.loader import ConfigError

PLACE_KEYS = ("zone", "name", "site", "area")
POLY_KEYS = ("zone", "name", "area", "within", "z", "polygon")
_ID = re.compile(r"^[a-z0-9_]{1,40}$")


@dataclass
class Comments:
    header: list[str] = field(default_factory=list)  # comment lines before the first key
    before: dict[str, list[str]] = field(default_factory=dict)  # "places" / "polygons" / "place:X" / "poly:z"
    trailing: dict[str, str] = field(default_factory=dict)  # "place:X" / "poly:z:field" -> "# ..."


def _split_comment(line: str) -> tuple[str, str]:
    """Code and trailing comment of one line (a # inside quotes is not a comment)."""
    quote = None
    for i, ch in enumerate(line):
        if ch in "'\"":
            quote = None if quote == ch else (quote or ch)
        elif ch == "#" and quote is None and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip(), line[i:].strip()
    return line.rstrip(), ""


def read_comments(text: str) -> Comments:
    c = Comments()
    pending: list[str] = []
    section = None
    poly = None
    seen_key = False
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("#"):
            pending.append(stripped)
            continue
        if not stripped:
            if not seen_key and pending:
                c.header += [*pending, ""]
                pending = []
            continue
        code, tail = _split_comment(line)
        if not line.startswith(" "):
            seen_key = True
            key = code.split(":")[0]
            if key in ("places", "polygons"):
                section = key
                if pending:
                    c.before[key] = pending
            elif pending and not c.header:
                c.header = pending
            pending = []
            continue
        if section == "places":
            m = re.match(r"^\s{2}([^\s:#]+):", code)
            if m:
                k = f"place:{m.group(1)}"
                if pending:
                    c.before[k] = pending
                if tail:
                    c.trailing[k] = tail
            pending = []
        elif section == "polygons":
            m = re.match(r"^\s*-\s*zone:\s*(\S+)", code)
            if m:
                poly = m.group(1).strip("'\"")
                if pending:
                    c.before[f"poly:{poly}"] = pending
                if tail:
                    c.trailing[f"poly:{poly}:zone"] = tail
            else:
                f = re.match(r"^\s+([a-z_]+):", code)
                if f and poly and tail:
                    c.trailing[f"poly:{poly}:{f.group(1)}"] = tail
            pending = []
    while c.header and c.header[-1] == "":
        c.header.pop()
    return c


def _flow(v: Any) -> str:
    return yaml.safe_dump(v, default_flow_style=True, width=10**6, allow_unicode=True, sort_keys=False).strip()


def _scalar(v: Any) -> str:
    out = _flow(v)
    return out[:-4].rstrip() if out.endswith("\n...") else out.removesuffix("...").strip()


def check(doc: dict[str, Any]) -> None:
    """Refuse a zone document the analysis couldn't use, with a plain reason."""
    places = doc.get("places") or {}
    for pname, spec in places.items():
        if not isinstance(spec, dict) or not spec.get("zone"):
            raise ConfigError(f"place {pname!r} needs a zone id")
        if not str(spec.get("name") or "").strip():
            raise ConfigError(f"place {pname!r} needs a name")
    seen: set[str] = set()
    for p in doc.get("polygons") or []:
        z = str(p.get("zone") or "")
        if not _ID.match(z):
            raise ConfigError(f"zone id {z!r}: use 1-40 lower-case letters, digits or _")
        if z in seen:
            raise ConfigError(f"two drawn zones have the id {z!r}")
        seen.add(z)
        name = str(p.get("name") or "").strip()
        if not name or len(name) > 40:
            raise ConfigError(f"zone {z!r} needs a name of 1-40 characters")
        pts = p.get("polygon") or []
        if len(pts) < 3:
            raise ConfigError(f"zone {name!r} needs at least 3 corners")
        zr = p.get("z") or []
        if len(zr) != 2 or float(zr[0]) >= float(zr[1]):
            raise ConfigError(f"zone {name!r} needs a height range [low, high] with low below high")
        unknown = [w for w in p.get("within") or [] if w not in places]
        if unknown:
            raise ConfigError(f"zone {name!r} refines unknown place(s) {', '.join(unknown)}")


def render(doc: dict[str, Any], comments: Comments, extra_header: list[str]) -> str:
    out: list[str] = []
    out += comments.header + extra_header
    out.append("")
    out.append(f"map: {doc['map']}")
    out.append(f"valid_from: {doc['valid_from']}")
    for k, v in doc.items():
        if k not in ("map", "valid_from", "places", "polygons"):
            out.append(f"{k}: {_flow(v)}")
    out.append("")
    places = doc.get("places") or {}
    out += comments.before.get("places", [])
    out.append("places:" if places else "places: {}")
    width = max((len(p) for p in places), default=0) + 1
    zone_width = max((len(f"{{zone: {s.get('zone')},") for s in places.values()), default=0)
    for pname, spec in places.items():
        out += comments.before.get(f"place:{pname}", [])
        body = {k: spec[k] for k in PLACE_KEYS if spec.get(k) not in (None, "")}
        body |= {k: v for k, v in spec.items() if k not in PLACE_KEYS and v not in (None, "")}
        flow = _flow(body)
        if flow.startswith("{zone: ") and "," in flow:  # line the names up after the zone ids, as written by hand
            head, rest = flow.split(",", 1)
            flow = f"{(head + ',').ljust(zone_width)}{rest}"
        line = f"  {(pname + ':').ljust(width)} {flow}"
        tail = comments.trailing.get(f"place:{pname}")
        out.append(f"{line}  {tail}" if tail else line)
    out.append("")
    polys = doc.get("polygons") or []
    out += comments.before.get("polygons", [])
    out.append("polygons:" if polys else "polygons: []")
    for p in polys:
        z = str(p["zone"])
        out += [f"  {ln}" for ln in comments.before.get(f"poly:{z}", [])]
        first = True
        for k in POLY_KEYS:
            v = p.get(k)
            if v in (None, "", []) and k != "zone":
                continue
            if k == "z":
                v = [round(float(v[0])), round(float(v[1]))]
            if k == "polygon":
                v = [[round(float(a)), round(float(b))] for a, b in v]
            text = _scalar(v) if not isinstance(v, (list, dict)) else _flow(v)
            line = f"  - {k}: {text}" if first else f"    {k}: {text}"
            first = False
            tail = comments.trailing.get(f"poly:{z}:{k}")
            out.append(f"{line}  {tail}" if tail else line)
    return "\n".join(out).rstrip() + "\n"


def write_atomic(path: Path, text: str) -> None:
    """Write in one step; the text must read back as YAML first."""
    yaml.safe_load(text)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".yaml", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
