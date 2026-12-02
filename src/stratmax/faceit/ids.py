"""FACEIT match ids in demo file names (D-093). FACEIT names its downloads `1-<uuid>-<n>-<n>.dem[.zst]`."""

from __future__ import annotations

import re

_ID = re.compile(r"(?<![0-9a-z])(1-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?![0-9a-f])", re.IGNORECASE)


def match_id_from_names(*names: str | None) -> str | None:
    """The FACEIT match id found in the given names; None when there is none or they disagree."""
    found = {m.lower() for n in names if n for m in _ID.findall(n)}
    return found.pop() if len(found) == 1 else None
