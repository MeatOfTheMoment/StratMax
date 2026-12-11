"""The shared read connection of one operation (D-147): reused inside a session, closed after it and before writes."""

from __future__ import annotations

import threading

import pytest

from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout


@pytest.fixture
def layout(settings):
    lay = DataLayout(settings.data_dir)
    catalog.migrate(lay)
    with catalog.write(lay) as con:
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
    return lay


def _count_opens(monkeypatch) -> list[bool]:
    opened: list[bool] = []
    real = catalog._open

    def spy(layout, read_only, timeout):
        opened.append(read_only)
        return real(layout, read_only, timeout)

    monkeypatch.setattr(catalog, "_open", spy)
    return opened


def test_reads_in_a_session_share_one_connection(layout, monkeypatch):
    opened = _count_opens(monkeypatch)
    with catalog.session():
        for _ in range(5):
            with catalog.read(layout) as con:
                assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 1
    assert opened == [True]
    with catalog.read(layout) as con:  # outside the session: its own connection again
        con.execute("SELECT 1")
    assert opened == [True, True]


def test_nested_reads_keep_their_own_results(layout):
    with catalog.session(), catalog.read(layout) as outer:
        outer.execute("SELECT x FROM t")
        with catalog.read(layout) as inner:
            assert inner.execute("SELECT 42").fetchone()[0] == 42
        assert outer.fetchall() == [(1,)]


def test_the_file_is_closed_after_the_session(layout):
    with catalog.session(), catalog.read(layout) as con:
        con.execute("SELECT 1")
    # a read-write connection can only open when no read-only one is left in this process
    with catalog.write(layout) as con:
        con.execute("INSERT INTO t VALUES (2)")


def test_a_write_inside_a_session_closes_the_reader_and_later_reads_see_it(layout):
    with catalog.session():
        with catalog.read(layout) as con:
            assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 1
        with catalog.write(layout) as con:
            con.execute("INSERT INTO t VALUES (2)")
        with catalog.read(layout) as con:
            assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 2


def test_a_write_while_a_read_is_open_is_still_refused(layout):
    with catalog.session(), catalog.read(layout), pytest.raises(RuntimeError), catalog.write(layout):
        pass


def test_other_threads_do_not_use_the_session(layout, monkeypatch):
    opened = _count_opens(monkeypatch)
    with catalog.session():
        with catalog.read(layout) as con:
            con.execute("SELECT 1")

        def other():
            with catalog.read(layout) as con:
                con.execute("SELECT 1")

        t = threading.Thread(target=other)
        t.start()
        t.join()
    assert opened == [True, True]


def test_release_shared_closes_an_idle_reader(layout, monkeypatch):
    opened = _count_opens(monkeypatch)
    with catalog.session():
        with catalog.read(layout) as con:
            con.execute("SELECT 1")
        catalog.release_shared()
        with catalog.read(layout) as con:
            con.execute("SELECT 1")
    assert opened == [True, True]
