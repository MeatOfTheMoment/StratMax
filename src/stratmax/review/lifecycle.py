"""StratMax as an app in the browser (Phase 12a, D-108): one click starts it, closing the last tab stops it.

Every StratMax page keeps one Server-Sent Events connection open (`/api/alive`). Browsers keep such a connection open
in background tabs (timers there are throttled to once a minute, so a timer "ping" would wrongly look like a closed
tab). When the last connection closes, the server waits `grace_s` (a reload or moving to another StratMax page reopens
it within a second) and then stops, but never while a request is still running (an import, a clip export). If no page
connects within `first_page_s` of the start (the browser didn't open), it stops too.

Only one StratMax app runs at a time: `data/app.json` names the running one's port and process; a second start
opens a new tab on it and exits.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

log = logging.getLogger("stratmax.app")
DEFAULT_PORT = 8765


@dataclass
class Lifecycle:
    grace_s: float = 10.0
    first_page_s: float = 120.0
    keepalive_s: float = 15.0
    clock: Callable[[], float] = time.monotonic
    pages: int = 0  # open /api/alive connections
    busy: int = 0  # requests being answered
    started: float = field(default_factory=time.monotonic)
    last_page_seen: float | None = None  # when the page count last dropped to 0 (None = no page yet)
    ever_connected: bool = False
    stop_reason: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def page_opened(self) -> None:
        with self._lock:
            self.pages += 1
            self.ever_connected = True
            self.last_page_seen = None

    def page_closed(self) -> None:
        with self._lock:
            self.pages = max(0, self.pages - 1)
            if self.pages == 0:
                self.last_page_seen = self.clock()

    def should_stop(self) -> bool:
        """True when StratMax should shut down now (and why, in stop_reason)."""
        with self._lock:
            if self.pages > 0 or self.busy > 0:
                return False
            now = self.clock()
            if not self.ever_connected:
                if now - self.started >= self.first_page_s:
                    self.stop_reason = f"no StratMax page opened within {self.first_page_s:.0f} s"
                    return True
                return False
            if self.last_page_seen is not None and now - self.last_page_seen >= self.grace_s:
                self.stop_reason = f"the last StratMax tab was closed ({self.grace_s:.0f} s ago)"
                return True
            return False


def alive_endpoint(life: Lifecycle):
    """GET /api/alive: an event stream that stays open while the page is open."""
    from starlette.responses import StreamingResponse

    async def endpoint(request):
        async def stream():
            life.page_opened()
            try:
                yield "retry: 1000\n\nevent: hello\ndata: ok\n\n"
                while True:
                    try:
                        await asyncio.sleep(life.keepalive_s)
                    except asyncio.CancelledError:
                        break
                    if await request.is_disconnected():
                        break
                    yield ": still here\n\n"
            finally:
                life.page_closed()

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        )

    return endpoint


class BusyMiddleware:
    """Counts requests being answered (except the alive streams), so StratMax never stops in the middle of one."""

    def __init__(self, app, life: Lifecycle):
        self.app, self.life = app, life

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/api/alive":
            return await self.app(scope, receive, send)
        with self.life._lock:
            self.life.busy += 1
        try:
            return await self.app(scope, receive, send)
        finally:
            with self.life._lock:
                self.life.busy -= 1


# --- the running code vs the files on disk ---------------------------------------------------------------------------
def code_stamp() -> float:
    """The newest change to StratMax's Python files. The pages are read fresh from disk, the Python code only at the
    start: after an update the two differ until StratMax restarts, so the page says so (D-136)."""
    import stratmax

    root = Path(stratmax.__file__).parent
    return max((p.stat().st_mtime for p in root.rglob("*.py")), default=0.0)


def code_endpoint(started_stamp: float):
    """GET /api/code: whether StratMax's files changed since this copy started."""
    from starlette.responses import JSONResponse

    def endpoint(_request):
        return JSONResponse({"stale": code_stamp() > started_stamp + 1})

    return endpoint


# --- one copy at a time -----------------------------------------------------------------------------------------------
def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def running(state_file: Path) -> int | None:
    """The port of a StratMax app that is running now, or None."""
    try:
        info = json.loads(state_file.read_text(encoding="utf-8"))
        port, pid = int(info["port"]), int(info["pid"])
    except OSError, ValueError, KeyError, TypeError:
        return None
    if not _pid_alive(pid):
        return None
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            if json.loads(r.read()).get("app") == "stratmax":
                return port
    except URLError, OSError, ValueError:
        return None
    return None


def free_port(preferred: int = DEFAULT_PORT) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise OSError("no free port on 127.0.0.1")


def write_state(state_file: Path, port: int) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"port": port, "pid": os.getpid(), "started": time.time()}), encoding="utf-8")
    os.replace(tmp, state_file)


def clear_state(state_file: Path) -> None:
    with contextlib.suppress(OSError, ValueError, KeyError):
        if int(json.loads(state_file.read_text(encoding="utf-8"))["pid"]) == os.getpid():
            state_file.unlink()


def watch(life: Lifecycle, server, every_s: float = 1.0) -> threading.Thread:
    """Stops the uvicorn server once `life.should_stop()`."""

    def run():
        while not server.should_exit:
            if life.should_stop():
                log.info("StratMax stops: %s", life.stop_reason)
                server.should_exit = True
                return
            time.sleep(every_s)

    t = threading.Thread(target=run, name="stratmax-app-watch", daemon=True)
    t.start()
    return t


__all__ = [
    "BusyMiddleware",
    "Lifecycle",
    "alive_endpoint",
    "clear_state",
    "code_endpoint",
    "code_stamp",
    "free_port",
    "running",
    "watch",
    "write_state",
]
