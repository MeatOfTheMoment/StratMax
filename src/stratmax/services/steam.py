"""Steam profiles for the app's pages (Phase 13, D-120): avatar and persona name per Steam id.

With `STEAM_WEB_API_KEY` in .env: Steam's Web API (ISteamUser/GetPlayerSummaries). Without it: the public profile
feed every Steam profile page offers (`steamcommunity.com/profiles/<id>/?xml=1`). Only Steam ids are sent, only to
Steam. Results and avatar images are cached in data/cache/steam/ for `connections.profile_days`; avatars are served
by the app itself, so pages never load images from elsewhere. `connections.steam_profiles: false` keeps StratMax
offline here. The key is never logged or returned (it is part of the Web API's URL, so URLs are never logged).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App
from stratmax.storage import catalog

log = logging.getLogger("stratmax.steam")
STEAMID = re.compile(r"^7656\d{13}$")
API = "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/?key={key}&steamids={ids}"
FEED = "https://steamcommunity.com/profiles/{sid}/?xml=1"
DATA_HOSTS = ("api.steampowered.com", "steamcommunity.com")
MAX_AVATAR = 1_000_000
FAILED_RETRY_S = 24 * 3600
USER_AGENT = "StratMax"
FEED_PAUSE_S = 1.5
BACKOFF_S = 15 * 60  # after Steam answered 429 (too many requests)
_LOCK = threading.Lock()

Fetch = Callable[[str, float], bytes]


def api_key() -> str:
    return os.environ.get("STEAM_WEB_API_KEY", "").strip()


def profile_url(sid: int | str) -> str:
    return f"https://steamcommunity.com/profiles/{sid}"


def leetify_url(sid: int | str) -> str:
    return f"https://leetify.com/app/profile/{sid}"


def _avatar_host(host: str | None) -> bool:
    return bool(host) and (host.endswith(".steamstatic.com") or host == "steamcdn-a.akamaihd.net")


def _get(url: str, timeout: float = 8) -> bytes:
    host = urlparse(url).hostname
    if urlparse(url).scheme != "https" or not (host in DATA_HOSTS or _avatar_host(host)):
        raise AnalysisError(f"refusing to contact {host}")
    catalog.release_shared()  # don't hold the database file while waiting on Steam (D-147)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 (https to Steam only)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        final = urlparse(r.geturl()).hostname
        if not (final in DATA_HOSTS or _avatar_host(final)):
            raise AnalysisError("Steam redirected away from Steam")
        body = r.read(MAX_AVATAR + 1)
    if len(body) > MAX_AVATAR:
        raise AnalysisError("Steam's answer is too large")
    return body


def _folder(app: App) -> Path:
    return app.layout.cache / "steam"


def _check(sid: int | str) -> int:
    s = str(sid).strip()
    if not STEAMID.match(s):
        raise AnalysisError(f"{s!r} is not a Steam id")
    return int(s)


def _cached(app: App, sid: int) -> dict[str, Any] | None:
    with contextlib.suppress(OSError, ValueError):
        return json.loads((_folder(app) / f"{sid}.json").read_text(encoding="utf-8"))
    return None


def _fresh(app: App, entry: dict[str, Any] | None, now: float) -> bool:
    if not entry:
        return False
    age = now - float(entry.get("fetched_at", 0))
    return age < (app.settings.connections.profile_days * 86400 if entry.get("ok") else FAILED_RETRY_S)


def _store(app: App, entry: dict[str, Any]) -> None:
    folder = _folder(app)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{entry['steamid']}.tmp"
    tmp.write_text(json.dumps(entry), encoding="utf-8")
    tmp.replace(folder / f"{entry['steamid']}.json")


def _from_feed(sid: int, body: bytes) -> dict[str, Any]:
    text = body.decode("utf-8", "replace")

    def tag(name: str) -> str | None:
        m = re.search(rf"<{name}>\s*(?:<!\[CDATA\[(.*?)\]\]>|([^<]*))\s*</{name}>", text, re.S)
        return (m.group(1) if m and m.group(1) is not None else (m.group(2) if m else None)) or None

    if tag("steamID64") != str(sid):
        return {"steamid": str(sid), "ok": False, "why": tag("error") or "no such Steam profile"}
    return {"steamid": str(sid), "ok": True, "name": tag("steamID"), "avatar_url": tag("avatarFull")}


def _fetch_many(app: App, sids: list[int], get: Fetch, keep: Callable[[int, dict[str, Any]], None]) -> None:
    """Fetch and `keep` each profile as it comes (a later failure keeps the ones already fetched)."""
    key = api_key()
    if key:
        for i in range(0, len(sids), 100):
            chunk = sids[i : i + 100]
            body = json.loads(get(API.format(key=key, ids=",".join(map(str, chunk))), 10))
            found = {int(p["steamid"]): p for p in (body.get("response") or {}).get("players") or []}
            for sid in chunk:
                p = found.get(sid)
                keep(
                    sid,
                    {"steamid": str(sid), "ok": True, "name": p.get("personaname"), "avatar_url": p.get("avatarfull")}
                    if p
                    else {"steamid": str(sid), "ok": False, "why": "no such Steam profile"},
                )
        return
    for k, sid in enumerate(sids):
        if k:
            time.sleep(FEED_PAUSE_S)  # the public feed allows only a few requests in a row
        keep(sid, _from_feed(sid, get(FEED.format(sid=sid), 8)))


def _backoff_file(app: App) -> Path:
    return _folder(app) / "_backoff.json"


def _backing_off(app: App, now: float) -> bool:
    with contextlib.suppress(OSError, ValueError):
        return now < float(json.loads(_backoff_file(app).read_text(encoding="utf-8"))["until"])
    return False


def profiles(app: App, steamids: list[Any], get: Fetch | None = None, now: float | None = None) -> dict[str, Any]:
    """Steam name and avatar per Steam id (cached; fetches the missing or stale ones unless switched off)."""
    now = time.time() if now is None else now
    sids = list(dict.fromkeys(_check(s) for s in steamids))[:100]
    entries = {sid: _cached(app, sid) for sid in sids}
    stale = [sid for sid, e in entries.items() if not _fresh(app, e, now)]
    problem = None
    if stale and app.settings.connections.steam_profiles:
        if _backing_off(app, now):
            problem = "Steam asked StratMax to wait; avatars come later"
        else:
            with _LOCK:

                def keep(sid: int, e: dict[str, Any]) -> None:
                    e["fetched_at"] = now
                    e["source"] = "web api" if api_key() else "profile feed"
                    _store(app, e)
                    entries[sid] = e

                try:
                    _fetch_many(app, [s for s in stale if not _fresh(app, _cached(app, s), now)], get or _get, keep)
                except Exception as exc:  # offline or Steam busy: keep what is cached, wait a while, say so
                    busy = getattr(exc, "code", None) == 429
                    log.info("steam profiles: %s", "rate limited" if busy else type(exc).__name__)
                    _folder(app).mkdir(parents=True, exist_ok=True)
                    until = now + (BACKOFF_S if busy else 60)
                    _backoff_file(app).write_text(json.dumps({"until": until}), encoding="utf-8")
                    problem = "Steam asked StratMax to wait; avatars come later" if busy else "could not reach Steam"
    rows = {}
    for sid, e in entries.items():
        e = e or {}
        rows[str(sid)] = {
            "steamid": str(sid),
            "steam_name": e.get("name"),
            "avatar": f"/api/avatar/{sid}" if e.get("ok") and e.get("avatar_url") else None,
            "profile_url": profile_url(sid),
            "leetify_url": leetify_url(sid),
        }
    out: dict[str, Any] = {"profiles": rows, "online": app.settings.connections.steam_profiles}
    if problem:
        out["problem"] = problem
    return out


def avatar(app: App, sid: Any, get: Fetch | None = None, now: float | None = None) -> Path | None:
    """The cached avatar image of a Steam id, fetched first when missing (None: no avatar)."""
    sid = _check(sid)
    now = time.time() if now is None else now
    img = _folder(app) / f"{sid}.jpg"
    entry = _cached(app, sid)
    if img.is_file() and _fresh(app, entry, now):
        return img
    if not _fresh(app, entry, now):
        profiles(app, [sid], get, now)
        entry = _cached(app, sid)
    url = (entry or {}).get("avatar_url")
    if not url or not app.settings.connections.steam_profiles:
        return img if img.is_file() else None
    if not _avatar_host(urlparse(url).hostname):
        return None
    try:
        data = (get or _get)(url, 8)
    except Exception as exc:
        log.info("steam avatar: %s", type(exc).__name__)
        return img if img.is_file() else None
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
        return None  # not a JPEG or PNG image
    tmp = img.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(img)
    return img


def check_key(app: App, steamid: Any, get: Fetch | None = None) -> dict[str, Any]:
    """One Web API call with the key, for the Connections screen."""
    if not api_key():
        return {"ok": False, "why": "no STEAM_WEB_API_KEY in .env"}
    sid = _check(steamid)
    try:
        body = json.loads((get or _get)(API.format(key=api_key(), ids=sid), 10))
    except Exception as exc:
        status = getattr(exc, "code", None)
        return {"ok": False, "why": "Steam refused the key (403)" if status == 403 else "could not reach Steam"}
    return {"ok": "response" in body, "why": None if "response" in body else "unexpected answer from Steam"}


__all__ = ["api_key", "avatar", "check_key", "leetify_url", "profile_url", "profiles"]
