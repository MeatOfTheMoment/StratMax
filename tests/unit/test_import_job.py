"""The Demos page's background import and its plain-words results (D-127)."""

import threading
from types import SimpleNamespace

import pytest

from stratmax.services import import_job as IJ


def _rep(source, files=(), error=None, skipped=()):
    return {"source": source, "files": list(files), "error": error, "skipped": list(skipped), "notes": []}


def test_outcome_rows_in_words():
    rows = IJ.outcome_rows(
        [
            _rep("a.dem", [{"name": "a.dem", "status": "ingested", "match_id": "m_1", "message": ""}]),
            _rep("b.zip", [{"name": "b1.dem", "status": "duplicate_match", "match_id": "m_2", "message": "x"}]),
            _rep("c.dem", [{"name": "c.dem", "status": "failed", "match_id": None, "message": "broken header"}]),
            _rep("d", error="the folder d has no demo files"),
            _rep("e.zip", skipped=["readme.txt"]),
        ]
    )
    assert [r["result"] for r in rows] == [
        "added",
        "already stored",
        "failed",
        "failed",
        "skipped (not a demo)",
    ]
    assert rows[0]["match_id"] == "m_1"
    assert rows[1]["why"] is None  # only a failure says why
    assert rows[2]["why"] == "broken header"
    assert rows[3]["why"] == "the folder d has no demo files"


def test_next_steps():
    added = [{"result": "added", "match_id": "m_1"}, {"result": "added", "match_id": "m_2"}]
    steps = IJ.next_steps(added, None)
    assert steps[0].startswith("2 matches added")
    assert any("match type" in s for s in steps)  # no type picked: say to set it
    assert any("FACEIT sync" in s for s in steps)
    assert not any("match type" in s for s in IJ.next_steps(added, "scrim"))
    assert IJ.next_steps([{"result": "already stored"}], None) == ["Nothing new: these demos were already stored."]
    assert IJ.next_steps([], None) == ["No demo files were found."]
    failed = IJ.next_steps([{"result": "failed"}], None)
    assert "could not be read" in failed[-1]


def test_tag_label():
    assert IJ.tag_label("my_team") == "my team"
    assert IJ.tag_label("benchmark:na_main") == "benchmark: na_main"
    assert IJ.tag_label("opponent") == "opponent"


def test_one_match_never_picks_every_untyped_match():
    for ref in ("", "  ", "unknown", "Untyped"):
        with pytest.raises(ValueError):
            IJ._one_match(None, ref)


def _job(monkeypatch, target):
    calls = []
    app = SimpleNamespace(settings=None)
    job = IJ.ImportJob(app, busy=calls.append)
    monkeypatch.setattr(job, "_run_paths", target)
    monkeypatch.setattr(job, "_link_faceit", lambda: {"linked": 1, "problem": None})  # no FACEIT here
    return job, calls


def test_job_runs_in_background_and_keeps_stratmax_busy(monkeypatch):
    gate = threading.Event()

    def target(given):
        assert [str(p) for p in given] == ["C:\\demos\\a.dem"]
        gate.wait(5)
        return [_rep("a.dem", [{"name": "a.dem", "status": "ingested", "match_id": "m_1"}])]

    job, calls = _job(monkeypatch, target)
    st = job.start("paths", ['"C:\\demos\\a.dem"', ""], "scrim")
    assert st["running"] and calls == [1]
    with pytest.raises(ValueError, match="still running"):
        job.start("paths", ["x.dem"])
    gate.set()
    job.thread.join(5)
    st = job.status()
    assert not st["running"] and calls == [1, -1]
    assert st["rows"][0]["result"] == "added" and st["finished"]
    assert not any("match type" in s for s in st["next"])  # scrim was given


def test_job_problem_is_shown_and_busy_released(monkeypatch):
    def target(_given):
        raise RuntimeError("disk gone")

    job, calls = _job(monkeypatch, target)
    job.start("paths", ["a.dem"])
    job.thread.join(5)
    st = job.status()
    assert "disk gone" in st["problem"] and calls == [1, -1]


def test_job_refuses_bad_input(monkeypatch):
    job, calls = _job(monkeypatch, lambda g: [])
    with pytest.raises(ValueError):
        job.start("paths", [])
    with pytest.raises(ValueError):
        job.start("elsewhere", ["a.dem"])
    with pytest.raises(ValueError):
        job.start("paths", ["a.dem"], "friendly")
    assert calls == []


def test_pick_kind_checked():
    with pytest.raises(ValueError):
        IJ.pick("everything")


def test_next_steps_after_faceit_link():
    added = [{"result": "added", "match_id": "m_1"}]
    assert any("Linked to FACEIT: 1 match got" in x for x in IJ.next_steps(added, "official", {"linked": 1}))
    assert any("not FACEIT league" in x for x in IJ.next_steps(added, "scrim", {"linked": 0}))
    assert any("could not be asked" in x for x in IJ.next_steps(added, "scrim", {"linked": 0, "problem": "429"}))
    assert any("Settings > Connections" in x for x in IJ.next_steps(added, "scrim", None))


def test_sort_matches():
    ms = [
        {"match_id": "a", "played_at": "2026-11-01 10:00", "map": "de_nuke", "match_type": "scrim", "scopes": []},
        {"match_id": "b", "played_at": None, "map": "de_anubis", "match_type": "official", "scopes": ["opponent"]},
        {"match_id": "c", "played_at": "2026-12-01 10:00", "map": "de_mirage", "match_type": None, "scopes": []},
    ]
    ids = lambda xs: [m["match_id"] for m in xs]  # noqa: E731
    assert ids(IJ.sort_matches(ms)) == ["c", "a", "b"]  # newest first, no date last
    assert ids(IJ.sort_matches(ms, "played", desc=False)) == ["a", "c", "b"]  # still last
    assert ids(IJ.sort_matches(ms, "map", desc=False)) == ["b", "c", "a"]
    assert ids(IJ.sort_matches(ms, "type", desc=False)) == ["b", "a", "c"]  # official, scrim, unknown
    assert ids(IJ.sort_matches(ms, "nonsense")) == ["c", "a", "b"]


def test_filter_matches():
    ms = [
        {"match_id": "a", "match_type": "scrim", "scopes": ["my_team"]},
        {"match_id": "b", "match_type": None, "scopes": []},
        {"match_id": "c", "match_type": "official", "scopes": ["benchmark:tier1"]},
    ]
    ids = lambda xs: [m["match_id"] for m in xs]  # noqa: E731
    assert ids(IJ.filter_matches(ms)) == ["a", "b", "c"]
    assert ids(IJ.filter_matches(ms, "scrim")) == ["a"]
    assert ids(IJ.filter_matches(ms, "unknown")) == ["b"]
    assert ids(IJ.filter_matches(ms, tag="none")) == ["b"]
    assert ids(IJ.filter_matches(ms, tag="benchmark")) == ["c"]
    assert ids(IJ.filter_matches(ms, tag="my_team")) == ["a"]
    assert ids(IJ.filter_matches(ms, "official", "my_team")) == []


def test_cs2_copies_only_stratmax_files(tmp_path, monkeypatch):
    from stratmax.services import mistakes

    folder = tmp_path / "csgo" / "stratmax"
    folder.mkdir(parents=True)
    (folder / "m_1a2b3c4d5e6f.dem").write_bytes(b"x" * 10)
    (folder / "my_own.dem").write_bytes(b"y")  # not StratMax's: never touched
    monkeypatch.setattr(mistakes, "cs2_folder", lambda app: tmp_path / "csgo")
    assert IJ.cs2_copies(None) | {"folder": None} == {"found": True, "folder": None, "count": 1, "bytes": 10}
    assert IJ.clear_cs2_copies(None, ["m_other"]) == {"deleted": 0, "bytes": 0}
    assert IJ.clear_cs2_copies(None, ["m_1a2b3c4d5e6f"]) == {"deleted": 1, "bytes": 10}
    assert sorted(f.name for f in folder.iterdir()) == ["my_own.dem"]
