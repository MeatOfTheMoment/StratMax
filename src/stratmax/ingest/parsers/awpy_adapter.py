"""awpy 3.x adapter (primary parser, D-002). API checked against the installed awpy 3.3.0 stubs."""

from __future__ import annotations

import gc
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

import polars as pl

EVENT_DATASETS = (
    "rounds",
    "kills",
    "damages",
    "grenades",
    "smokes",
    "fires",
    "blinds",
    "shots",
    "bomb",
    "item_events",
    "players",
    "stats",
    "round_economy",
)


@dataclass
class AwpyData:
    header: dict[str, Any]
    convars: dict[str, str]
    tick_rate: float
    tables: dict[str, pl.DataFrame]
    snapshots: pl.DataFrame
    version: str


class DemoParseError(Exception):
    """awpy could not read the demo."""


def awpy_version() -> str:
    return version("awpy")


def parse(path: Path, snapshot_seconds: float) -> AwpyData:
    from awpy import Demo

    try:
        demo = Demo(str(path))
    except Exception as exc:  # awpy raises InvalidDemoError / ValueError / OSError
        raise DemoParseError(f"awpy could not open the demo: {exc}") from exc
    try:
        demo.load(*EVENT_DATASETS)
        tables = {name: getattr(demo, name) for name in EVENT_DATASETS}
        header = dict(demo.header)
        convars = {str(k): str(v) for k, v in dict(demo.convars).items()}
        tick_rate = float(demo.tick_rate)
        snapshots = demo.snapshots(seconds=snapshot_seconds)
    except Exception as exc:
        raise DemoParseError(f"awpy failed while reading the demo: {exc}") from exc
    finally:
        # awpy memory-maps the file; release it so Windows can move or delete the file afterwards.
        del demo
        gc.collect()
    return AwpyData(header, convars, tick_rate, tables, snapshots, awpy_version())
