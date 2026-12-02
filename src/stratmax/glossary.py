"""The glossary (glossary.yaml next to this file): one definition per metric, buy type, zone term and confidence."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml

PATH = Path(__file__).with_name("glossary.yaml")


@cache
def glossary() -> dict[str, dict[str, str]]:
    return yaml.safe_load(PATH.read_text(encoding="utf-8"))


def lookup(term: str | None = None) -> dict[str, Any]:
    """The whole glossary, or the entries whose name contains `term` (any section)."""
    g = glossary()
    if not term:
        return g
    t = term.lower().replace(" ", "_").replace("-", "_")
    return {sec: hits for sec, entries in g.items() if (hits := {k: v for k, v in entries.items() if t in k.lower()})}
