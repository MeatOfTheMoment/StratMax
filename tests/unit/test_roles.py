"""Phase 14 (D-143): role labels for every player, from the fit report's evidence rows."""

from __future__ import annotations

from stratmax.services import roles as R
from stratmax.settings.analysis import Fit

CFG = Fit()


def _level(n: int) -> str:
    return "insufficient" if n < 20 else "medium"


def ev(sid, side, rounds, **kw):
    base = {
        "steamid": sid,
        "side": side,
        "rounds": rounds,
        "opening_share": 0.1,
        "trade_kills_per_round": 0.05,
        "flashes_per_round": 0.2,
        "flash_assists_per_round": 0.0,
        "awp_share": 0.0,
        "alone_share": 0.1,
        "top_area": None,
        "top_area_share": None,
        "setup_rounds": 0,
    }
    return base | kw


def test_labelled_tags_roles_with_their_sides():
    rows = [
        ev(1, "T", 60, opening_share=0.35, awp_share=0.5),
        ev(1, "CT", 50, awp_share=0.6, top_area="A on de_nuke", top_area_share=0.7, setup_rounds=40),
        ev(2, "T", 60, alone_share=0.7),
        ev(2, "CT", 50, top_area="B on de_nuke", top_area_share=0.3, setup_rounds=40),
    ]
    out = R.labelled(rows, CFG, 20, _level)
    tags = {t["role"]: t["sides"] for t in out["1"]["tags"]}
    assert tags == {"entry": ["T"], "awp": ["T", "CT"], "anchor": ["CT"]}
    assert {t["role"] for t in out["2"]["tags"]} == {"lurker", "rotator"}
    assert out["1"]["sides"]["CT"]["confidence"] == "medium"
    assert out["1"]["sides"]["T"]["evidence"]["opening_share"] == 0.35
    assert all(r["n"] == 60 for r in out["1"]["sides"]["T"]["roles"])


def test_too_few_rounds_give_no_role():
    out = R.labelled([ev(3, "T", 5, opening_share=0.9)], CFG, 20, _level)
    assert out["3"]["tags"] == [] and out["3"]["sides"]["T"]["confidence"] == "insufficient"


def test_summary_lines():
    out = R.labelled([ev(1, "T", 60, opening_share=0.35), ev(1, "CT", 50)], CFG, 20, _level)
    lines = R.summary(out["1"])
    assert lines[0].startswith("T: entry (in the first duel of 35% of rounds), n=60")
    assert lines[1] == "CT: no clear role, n=50, medium"
