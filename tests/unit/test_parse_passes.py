"""The parser passes of one demo import (D-147): in worker processes or one after another, same results."""

from __future__ import annotations

import operator

import pytest

from stratmax.ingest import parse


def test_one_worker_runs_each_pass_when_its_result_is_asked_for():
    calls = []

    def note(x):
        calls.append(x)
        return x * 2

    passes = parse._Passes(1)
    first, second = passes.start(note, 1), passes.start(note, 2)
    assert calls == []
    assert second.result()[0] == 4
    assert first.result()[0] == 2
    assert first.result()[0] == 2  # kept, not run again
    assert calls == [2, 1]
    passes.close()


def test_worker_processes_give_the_same_results_and_errors():
    passes = parse._Passes(2)
    try:
        jobs = [passes.start(operator.pow, 2, n) for n in range(6)]
        assert [j.result()[0] for j in jobs] == [2**n for n in range(6)]
        assert all(j.result()[1] >= 0 for j in jobs)
        with pytest.raises(ZeroDivisionError):
            passes.start(operator.truediv, 1, 0).result()
    finally:
        passes.close()


def test_parse_workers_setting(settings):
    assert settings.ingest.parse_workers == 4
