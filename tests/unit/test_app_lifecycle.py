"""Phase 12a: StratMax as an app in the browser (start once, stop when the last tab closes)."""

from __future__ import annotations

import json
import os

from starlette.testclient import TestClient

from stratmax.review import lifecycle as LC
from stratmax.review.server import make_app
from stratmax.services.core import App


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def life(**kw):
    c = Clock()
    lc = LC.Lifecycle(grace_s=10, first_page_s=120, clock=c, started=0.0, **kw)
    return lc, c


def test_stops_after_the_last_page_and_not_during_a_reload():
    lc, c = life()
    c.t = 5
    lc.page_opened()
    c.t = 500
    assert not lc.should_stop()  # a page is open, however long
    lc.page_closed()  # reload: the page goes ...
    c.t = 501
    lc.page_opened()  # ... and comes back within a second
    lc.page_closed()
    c.t = 509
    assert not lc.should_stop()
    c.t = 511.5
    assert lc.should_stop() and "last StratMax tab" in lc.stop_reason


def test_two_tabs_need_both_closed():
    lc, c = life()
    lc.page_opened()
    lc.page_opened()
    lc.page_closed()
    c.t = 100
    assert not lc.should_stop()
    lc.page_closed()
    c.t = 111
    assert lc.should_stop()


def test_never_stops_while_a_request_runs_and_waits_for_a_first_page():
    lc, c = life()
    c.t = 60
    assert not lc.should_stop()  # still waiting for the browser
    lc.busy = 1
    c.t = 500
    assert not lc.should_stop()  # an import is running
    lc.busy = 0
    assert lc.should_stop() and "no StratMax page" in lc.stop_reason


def test_state_file_and_a_second_start(tmp_path):
    state = tmp_path / "app.json"
    assert LC.running(state) is None
    state.write_text(json.dumps({"port": 1, "pid": 999999, "started": 0}), encoding="utf-8")
    assert LC.running(state) is None  # that process is gone: a stale file doesn't block a start
    LC.write_state(state, 8765)
    assert json.loads(state.read_text())["pid"] == os.getpid()
    LC.clear_state(state)
    assert not state.exists()
    assert 0 < LC.free_port(0) < 65536


def test_every_page_keeps_the_app_alive(settings):
    lc = LC.Lifecycle()
    c = TestClient(make_app(App(settings), life=lc), base_url="http://127.0.0.1")
    assert c.get("/api/ping").json() == {"app": "stratmax"}
    for page in ("/", "/maps", "/playbook", "/editor"):
        html = c.get(page).text
        assert "/static/alive.js" in html and "/static/stratmax.png" in html, page
    assert "EventSource" in c.get("/static/alive.js").text
    assert lc.busy == 0  # requests are counted while they run and released after
