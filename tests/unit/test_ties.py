"""D-150: results with ties come out the same on every run (a fixed tie-break after the count)."""

from __future__ import annotations

import polars as pl

from stratmax.analytics import habits
from stratmax.analytics.economy import _mode


def _samples(order: list[str]) -> pl.DataFrame:
    # two zones with the same time, given in either order
    rows = [("m", 1, z, "CT", 10.0 + i) for i, z in enumerate(order) for _ in range(2)]
    return pl.DataFrame(rows, schema=["match_id", "round_num", "zone", "side", "seconds"], orient="row")


def test_tied_zones_come_out_by_name_whatever_the_input_order():
    for order in (["Balcony", "BackAlley"], ["BackAlley", "Balcony"]):
        out = habits.zone_time_shares(_samples(order), ["side"])
        assert out["zone"].to_list() == ["BackAlley", "Balcony"]


def test_tied_throw_zones_and_types_are_ordered():
    throws = pl.DataFrame(
        {
            "type": ["smoke", "flash", "smoke", "flash"],
            "seconds": [5.0, 6.0, 7.0, 8.0],
            "zone": ["Mid", "Banana", "Banana", "Mid"],
        }
    )
    for t in (throws, throws.reverse()):
        out = habits.utility_usage(t, 4, [])
        assert out["type"].to_list() == ["flash", "smoke"]
        assert [z["zone"] for z in out["thrown_from_zones"][0]] == ["Banana", "Mid"]


def test_a_tie_between_payments_picks_the_smaller_one():
    assert _mode([3550, 3250, 3550, 3250]) == 3250
    assert _mode([3250, 3550, 3250, 3550]) == 3250
    assert _mode([None, None, 100]) == 100  # players without a value are left out, as before
    assert _mode([]) is None
