"""A small FACEIT Data API v4 client: key, paging, backoff, cached replies (D-093).

The key is only ever put in the Authorization header: it is not part of the cache key, of `repr()` or of any error.
Redirects are refused, because following one would send the key to whatever host it names.
"""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from stratmax.storage import catalog

BASE_URL = "https://open.faceit.com/data/v4"
MAX_BYTES = 32 * 1024 * 1024  # replies are untrusted input: refuse anything absurdly large


class FaceitError(Exception):
    """A request that failed; the message is safe to show (it never holds the key)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class Reply:
    status: int
    headers: dict[str, str]  # lower-case names
    body: bytes


Transport = Callable[[str, dict[str, str], float], Reply]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then raises HTTPError with the 3xx status


def urllib_transport(url: str, headers: dict[str, str], timeout: float) -> Reply:
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=headers)  # noqa: S310 - always BASE_URL (https)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return Reply(resp.status, _lower(resp.headers.items()), resp.read(MAX_BYTES + 1))
    except urllib.error.HTTPError as exc:
        with exc:
            return Reply(exc.code, _lower(exc.headers.items()), b"")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise FaceitError(f"FACEIT could not be reached ({type(exc).__name__}); check the internet connection") from exc


def _lower(items: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in items}


class ReplyCache:
    """Successful replies by URL in a small SQLite file (opened per call, never kept open)."""

    def __init__(self, path: Path):
        self.path = path

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10)
        con.execute("CREATE TABLE IF NOT EXISTS replies (url TEXT PRIMARY KEY, fetched_at REAL, body BLOB)")
        return con

    def get(self, url: str, ttl: float, now: float) -> bytes | None:
        row = self.row(url)
        return row[1] if row and 0 <= now - row[0] < ttl else None

    def row(self, url: str) -> tuple[float, bytes] | None:
        """(fetched_at, body) of the stored reply, however old."""
        with closing(self._open()) as con:
            row = con.execute("SELECT fetched_at, body FROM replies WHERE url = ?", [url]).fetchone()
        return (float(row[0]), row[1]) if row else None

    def put(self, url: str, body: bytes, now: float) -> None:
        with closing(self._open()) as con, con:
            con.execute("INSERT OR REPLACE INTO replies VALUES (?, ?, ?)", [url, now, body])


@dataclass
class FaceitClient:
    key: str = field(repr=False)
    cache: ReplyCache | None = None
    transport: Transport = urllib_transport
    timeout: float = 20.0
    max_tries: int = 4
    max_wait: float = 60.0
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    last_headers: dict[str, str] = field(default_factory=dict, repr=False)
    refresh: bool = False  # ask FACEIT again even when a cached reply is young enough (a Refresh button)
    oldest_at: float | None = field(default=None, repr=False)  # fetch time of the oldest reply used so far
    last_at: float | None = field(default=None, repr=False)  # fetch time of the last reply given out
    stale: int = field(default=0, repr=False)  # replies given from the cache because FACEIT failed

    def __post_init__(self) -> None:
        # A key pasted with a line break or spaces must not break (or inject) a header.
        if not self.key or not self.key.isascii() or any(c.isspace() or not c.isprintable() for c in self.key):
            raise FaceitError("FACEIT_API_KEY in .env is empty or contains spaces or other unexpected characters")

    def url(self, path: str, params: dict[str, Any] | None = None) -> str:
        raw = path.strip("/").split("/")
        if any(p in ("", ".", "..") for p in raw):
            raise FaceitError(f"not a valid FACEIT path: {path!r}")
        parts = [urllib.parse.quote(p, safe="") for p in raw]
        q = sorted((k, v) for k, v in (params or {}).items() if v is not None)
        return f"{BASE_URL}/{'/'.join(parts)}" + (f"?{urllib.parse.urlencode(q)}" if q else "")

    def get(self, path: str, params: dict[str, Any] | None = None, ttl: float = 0.0) -> dict[str, Any]:
        """One reply as a dict; from the cache when it is younger than `ttl` seconds (unless `refresh`). When FACEIT
        cannot be reached or is busy, an older cached reply is used instead and counted in `stale`."""
        url = self.url(path, params)
        now = self.clock()
        row = self.cache.row(url) if self.cache and ttl > 0 else None
        if row and not self.refresh and 0 <= now - row[0] < ttl:
            self._used(row[0])
            return _json(row[1])
        try:
            body = self._fetch(url)
        except FaceitError as exc:
            if row and (exc.status is None or exc.status == 429 or exc.status >= 500):
                self.stale += 1
                self._used(row[0])
                return _json(row[1])
            raise
        data = _json(body)
        if self.cache and ttl > 0:
            self.cache.put(url, body, now)
        self._used(now)
        return data

    def _used(self, fetched_at: float) -> None:
        self.last_at = fetched_at
        self.oldest_at = fetched_at if self.oldest_at is None else min(self.oldest_at, fetched_at)

    def data_age_note(self) -> str | None:
        """How old the FACEIT data shown is, in words, for a page's notes."""
        if self.oldest_at is None:
            return None
        mins = max(0, int((self.clock() - self.oldest_at) // 60))
        age = "just now" if mins < 2 else f"{mins} minutes ago" if mins < 120 else f"{mins // 60} hours ago"
        if mins >= 48 * 60:
            age = f"{mins // 1440} days ago"
        note = f"FACEIT data kept on this computer, the oldest part from {age} (Refresh asks FACEIT again)"
        return note + (f"; FACEIT could not be reached, so {self.stale} older replies were used" if self.stale else "")

    def pages(
        self, path: str, params: dict[str, Any] | None = None, limit: int = 100, ttl: float = 0.0, max_items: int = 5000
    ) -> Iterator[dict[str, Any]]:
        """Every item of a paged endpoint (`items` with offset/limit), at most `max_items`."""
        offset = 0
        while offset < max_items:
            items = self.get(path, {**(params or {}), "offset": offset, "limit": limit}, ttl).get("items") or []
            yield from items[: max_items - offset]
            if len(items) < limit:
                return
            offset += limit

    def _fetch(self, url: str) -> bytes:
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/json", "User-Agent": "stratmax"}
        for attempt in range(1, self.max_tries + 1):
            catalog.release_shared()  # don't hold the database file while waiting on FACEIT (D-147)
            r = self.transport(url, headers, self.timeout)
            self.last_headers = r.headers
            if r.status == 200:
                if len(r.body) > MAX_BYTES:
                    raise FaceitError("FACEIT sent an unexpectedly large reply; ignored")
                return r.body
            if (r.status == 429 or r.status >= 500) and attempt < self.max_tries:
                self.sleep(self._wait(r, attempt))
                continue
            raise FaceitError(_explain(r.status), r.status)
        raise FaceitError("FACEIT did not answer")  # only reachable with max_tries < 1

    def _wait(self, r: Reply, attempt: int) -> float:
        try:
            wait = float(r.headers.get("retry-after", ""))
        except ValueError:
            wait = 2.0**attempt
        return min(max(wait, 1.0), self.max_wait)


def _json(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise FaceitError("FACEIT sent something that is not JSON") from exc
    if not isinstance(data, dict):
        raise FaceitError("FACEIT sent an unexpected reply")
    return data


def _explain(status: int) -> str:
    known = {
        401: "FACEIT refused the API key (401); check FACEIT_API_KEY in .env",
        403: "FACEIT says this key may not do that (403)",
        404: "FACEIT does not know that id (404)",
        429: "FACEIT says too many requests (429) and kept saying so; try again later",
    }
    if 300 <= status < 400:
        return f"FACEIT answered with a redirect ({status}); not followed, to keep the API key safe"
    return known.get(status, f"FACEIT answered with status {status}")
