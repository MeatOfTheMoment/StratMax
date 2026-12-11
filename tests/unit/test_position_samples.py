"""position_samples_many (D-147) gives exactly what position_samples gives, match by match."""

from __future__ import annotations

import polars as pl

from stratmax.queries.load import position_samples, position_samples_many
from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout


def _ticks(n: int, alive_every: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "tick": pl.Series(range(n), dtype=pl.Int32),
            "steamid": pl.Series([76561198000000000 + i % 3 for i in range(n)], dtype=pl.UInt64),
            "X": pl.Series([float(i) for i in range(n)], dtype=pl.Float32),
            "Y": pl.Series([float(-i) for i in range(n)], dtype=pl.Float32),
            "Z": pl.Series([1.5] * n, dtype=pl.Float32),
            "last_place_name": [None if i % 5 == 0 else f"P{i % 4}" for i in range(n)],
            "round_num": pl.Series([1 + i // 50 for i in range(n)], dtype=pl.Int32),
            "is_alive": [i % alive_every != 0 for i in range(n)],
        }
    )


def test_many_equals_one_by_one(settings):
    lay = DataLayout(settings.data_dir).ensure()
    catalog.migrate(lay)
    with catalog.write(lay) as con:
        for mid, n, alive in (("m1", 300, 7), ("m2", 130, 2), ("m3", 3, 1)):
            rel = f"matches/{mid}/ticks.parquet"
            (lay.root / rel).parent.mkdir(parents=True, exist_ok=True)
            _ticks(n, alive).write_parquet(lay.root / rel)
            con.execute("INSERT INTO match_artifacts VALUES (?, 'ticks', ?, ?, 0)", [mid, rel, n])
    ids = ["m2", "none", "m1", "m3"]
    for every in (1, 4, 16):
        many = position_samples_many(lay, ids, every)
        assert len(many) == len(ids)
        for mid, got in zip(ids, many, strict=True):
            want = position_samples(lay, mid, every)
            assert got.height == want.height
            if want.height:
                assert got.schema == want.schema
                assert got.equals(want)
    assert position_samples_many(lay, [], 4) == []
