"""The review page server (Phase 9a, D-101): Starlette on 127.0.0.1 only, JSON + static files.

Requests from other machines are impossible (bound to loopback) and requests naming another host are refused, so a
web page elsewhere can't read the data through the browser (DNS rebinding). Notes are never served.

Heatmaps and the round overlay (9c, D-105) are read-only views at `/maps`. Drawings, playlists and GIF clips (9d,
D-106) are changes like the editor's: same token rules; clips are written to data/exports/clips only.

The map editor (9b, D-104) is the only part that writes, and only to `mapdata/`. Its POST requests need a token that
is made when the server starts and is only written into the editor page itself, sent in a custom header (which a page
on another site can't add without the server's permission, and the server never gives it), as JSON, from no other
origin than this server.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from pathlib import Path
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from stratmax.review import lifecycle as LC
from stratmax.review import menu as MENU
from stratmax.services import clips as CL
from stratmax.services import coaching as CO
from stratmax.services import mapedit as ME
from stratmax.services import mapviews as MV
from stratmax.services import overview as OV
from stratmax.services import playbook as PS
from stratmax.services import review as RV
from stratmax.services import situations as SI
from stratmax.services import updates as UP
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App, NotFound
from stratmax.settings.loader import ConfigError
from stratmax.storage.lock import DatabaseBusy

STATIC = Path(__file__).parent / "static"


class PageFiles(StaticFiles):
    """The page's script and styles, checked with the server on every load so an updated StratMax shows at once."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


log = logging.getLogger("stratmax.review")
TOKEN_HEADER = "x-stratmax-token"  # noqa: S105 (a header name)
MAX_BODY = 2_000_000
CLIP_NAME = re.compile(r"[A-Za-z0-9_-]+\.gif")


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v else None
    except ValueError:
        return None


def make_app(app: App, token: str | None = None, life: LC.Lifecycle | None = None) -> Starlette:
    life = life or LC.Lifecycle()  # app mode (D-108) watches it; plain `review serve` only counts pages
    mistakes: dict[str, list] = {}
    token = token or secrets.token_urlsafe(24)

    def handled(fn):
        async def endpoint(request: Request):
            try:
                return JSONResponse(fn(request))
            except (AnalysisError, NotFound) as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            except ConfigError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            except DatabaseBusy as exc:
                return JSONResponse({"error": str(exc)}, status_code=503)
            except Exception:
                log.exception("review page request failed")
                return JSONResponse({"error": "something went wrong; see data/logs"}, status_code=500)

        return endpoint

    def writer(fn):
        """A change (map editor, drawings, playlists, clips): token, JSON, this server's own page only (see the
        module docstring). `fn(request, data)` returns the JSON answer."""

        async def endpoint(request: Request):
            if not secrets.compare_digest(request.headers.get(TOKEN_HEADER, ""), token):
                return JSONResponse({"error": "not allowed"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                return JSONResponse({"error": "not allowed"}, status_code=403)
            if not request.headers.get("content-type", "").startswith("application/json"):
                return JSONResponse({"error": "send JSON"}, status_code=415)
            body = await request.body()
            if len(body) > MAX_BODY:
                return JSONResponse({"error": "too large"}, status_code=413)
            try:
                data = json.loads(body)
            except ValueError:
                return JSONResponse({"error": "not valid JSON"}, status_code=400)
            if not isinstance(data, dict):
                return JSONResponse({"error": "send a JSON object"}, status_code=400)
            try:
                res = fn(request, data)
            except (ConfigError, AnalysisError, NotFound) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            except DatabaseBusy as exc:
                return JSONResponse({"error": str(exc)}, status_code=503)
            except Exception:
                log.exception("review page change failed")
                return JSONResponse({"error": "something went wrong; see data/logs"}, status_code=500)
            log.info("review page change: %s", request.url.path)  # never the content (drawings, comments)
            return JSONResponse(res)

        return endpoint

    def map_writer(fn):
        return writer(lambda r, d: fn(r.path_params["map"], d))

    def page(name: str):
        """A page with the change token written into it (only this server's own pages ever see the token)."""

        async def endpoint(_request: Request):
            html = (STATIC / name).read_text(encoding="utf-8").replace("__TOKEN__", token)
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})

        return endpoint

    def save_drawing(r: Request, d: dict):
        return CO.save_drawing(
            app,
            r.path_params["mid"],
            r.path_params["rn"],
            d.get("shapes"),
            d.get("title"),
            d.get("from_tick"),
            d.get("to_tick"),
            "owner",
            d.get("id"),
        )

    def new_playlist(_r: Request, d: dict):
        f = d.get("filters")
        if f is not None and not isinstance(f, dict):
            raise AnalysisError("filters must be an object")
        filters = MV.MapFilters.from_params({k: str(v) for k, v in f.items() if v is not None}) if f else None
        types = d.get("mistake_types") or None
        if types is not None and not (isinstance(types, list) and all(isinstance(t, str) for t in types)):
            raise AnalysisError("mistake_types must be a list of names")
        return CO.create_playlist(
            app, str(d.get("name") or ""), d.get("description"), "owner", filters, types, int(d.get("limit") or 100)
        )

    def clip(_r: Request, d: dict):
        res = CL.export_clip(
            app,
            str(d.get("match") or ""),
            int(d.get("round") or 0),
            int(d.get("from_tick") or 0),
            int(d.get("to_tick") or 0),
            d.get("level"),
            bool(d.get("drawings", True)),
            int(d.get("size") or 640),
        )
        res["url"] = "/clips/" + Path(res["file"]).name
        return res

    def play_times(d: dict) -> list[float] | None:
        t = d.get("times")
        if t in (None, "", []):
            return None
        if isinstance(t, str):
            t = [x for x in t.replace(";", ",").split(",") if x.strip()]
        try:
            return [float(x) for x in t]
        except (TypeError, ValueError) as exc:
            raise AnalysisError("times are seconds after freeze end, e.g. 10, 20, 30") from exc

    def play_from_round(_r: Request, d: dict):
        return PS.create_from_round(
            app,
            str(d.get("match") or ""),
            int(d.get("round") or 0),
            str(d.get("name") or ""),
            str(d.get("team") or "my team"),
            play_times(d),
            d.get("nade_types") or None,
            d.get("notes"),
        )

    def save_play(r: Request, d: dict):
        play = d.get("play")
        if not isinstance(play, dict):
            raise AnalysisError("send the play as an object")
        if play.get("id") != r.path_params["pid"] or play.get("map") != r.path_params["map"]:
            raise AnalysisError("the play's id and map can't change")
        return PS.save_play(app, play, d.get("base_updated"))

    def play_report(r: Request):
        q = r.query_params
        return PS.play_report(
            app, r.path_params["pid"], q.get("team") or None, r.path_params["map"], q.get("scope") or None
        )

    tool_info: dict[str, dict] = {}
    from stratmax.services import app_actions as AA
    from stratmax.services.core import inbox_folders

    watcher = AA.InboxWatcher(app)
    local_actions = {
        "@inbox_folders": lambda a, _d: inbox_folders(a),
        "@change_inbox": AA.change_inbox,
        "@watch_status": lambda a, _d: watcher.status(),
        "@watch_start": lambda a, _d: watcher.start(),
        "@watch_stop": lambda a, _d: watcher.stop(),
        "@team_settings": AA.team_settings,
        "@save_team_settings": AA.save_team_settings,
        "@setup_check": AA.setup_check,
        "@claude_connection": AA.claude_connection,
        "@connect_claude_code": AA.connect_claude_code,
        "@money_recheck": AA.money_recheck,
        "@faceit_status": AA.faceit_status,
        "@export_cs2": AA.export_cs2,
        "@notes_list": AA.notes_list,
        "@notes_add": AA.notes_add,
        "@notes_update": AA.notes_update,
        "@notes_delete": AA.notes_delete,
        "@roster_add_many": AA.roster_add_many,
        "@presets_overview": AA.presets_overview,
        "@preset_save": AA.preset_save,
        "@faceit_key": AA.faceit_key,
    }

    async def tools_described() -> dict[str, dict]:
        """The MCP tools the menu uses: description, arguments (JSON schema) and whether they change data."""
        if not tool_info:
            from mcp import Client

            from stratmax.mcp_server.server import mcp

            async with Client(mcp) as c:
                for t in (await c.list_tools()).tools:
                    ro = bool(t.annotations and t.annotations.read_only_hint)
                    tool_info[t.name] = {"description": t.description, "schema": t.input_schema, "read_only": ro}
            for name, spec in MENU.LOCAL_TOOLS.items():
                tool_info[name] = dict(spec)
        return tool_info

    def _live(name: str, tool: dict) -> dict:
        """Choices that come from the user's own config: the divisions of their region's presets."""
        if name != "@save_team_settings":
            return tool
        import copy

        tool = copy.deepcopy(tool)
        try:
            choices = AA.division_choices(app, AA.team_settings(app, {})["region"])
        except Exception:  # a broken config shows the plain text fields; saving says what is wrong
            return tool
        for k in ("current_division", "target_division"):
            if choices:
                tool["schema"]["properties"][k] = {
                    "type": "string",
                    "enum": choices,
                    "description": "From your presets",
                }
        return tool

    async def menu_page(_request: Request):
        info = await tools_described()
        sections = []
        for s in MENU.SECTIONS:
            opts = []
            for o in s["options"]:
                tools = [_live(t, {"name": t, **info[t]}) for t in o.get("tools", []) if t in info]
                opts.append({**o, "tools": tools})
            sections.append({**s, "options": opts})
        return JSONResponse({"sections": sections})

    async def run_tool(request: Request):
        """Run one of the menu's tools with the page's arguments: the same call (and privacy pass) as over MCP."""
        if not secrets.compare_digest(request.headers.get(TOKEN_HEADER, ""), token):
            return JSONResponse({"error": "not allowed"}, status_code=403)
        name = request.path_params["name"]
        if name not in MENU.all_tools():
            return JSONResponse({"error": f"no tool {name!r} on the menu"}, status_code=404)
        try:
            args = json.loads(await request.body() or b"{}")
        except ValueError:
            return JSONResponse({"error": "not valid JSON"}, status_code=400)
        if not isinstance(args, dict):
            return JSONResponse({"error": "send the arguments as an object"}, status_code=400)
        if name.startswith("@"):
            from starlette.concurrency import run_in_threadpool

            fn = local_actions.get(name)
            if fn is None:
                return JSONResponse({"error": f"no screen {name!r}"}, status_code=404)
            try:
                return JSONResponse({"result": await run_in_threadpool(fn, app, args)})
            except (AnalysisError, NotFound, ConfigError, ValueError) as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            except DatabaseBusy as exc:
                return JSONResponse({"error": str(exc)}, status_code=503)
            except Exception:
                log.exception("app screen %s failed", name)
                return JSONResponse({"error": "something went wrong; see data/logs"}, status_code=500)
        from mcp import Client

        from stratmax.mcp_server import server as mcp_server

        if mcp_server.app().layout.root != app.layout.root:  # the tools must read this server's data folder
            mcp_server.app.cache_clear()
        async with Client(mcp_server.mcp) as c:
            res = await c.call_tool(name, {k: v for k, v in args.items() if v not in (None, "", [])})
        text = res.content[0].text if res.content else ""
        if res.is_error:
            return JSONResponse({"error": text or "the tool failed"}, status_code=400)
        try:
            return JSONResponse({"result": json.loads(text)})
        except ValueError:
            return JSONResponse({"result": text})

    async def root(request: Request):
        if "match" in request.query_params or "playlist" in request.query_params:  # old replay links
            from starlette.responses import RedirectResponse

            return RedirectResponse("/replay?" + request.url.query, status_code=307)
        return await page("overview.html")(request)

    async def clip_file(request: Request):
        name = request.path_params["name"]
        folder = app.layout.root / "exports" / "clips"
        if not CLIP_NAME.fullmatch(name) or not (folder / name).is_file():
            return JSONResponse({"error": "no such clip"}, status_code=404)
        return FileResponse(folder / name, media_type="image/gif", headers={"Cache-Control": "no-store"})

    def round_payload(request: Request):
        mid, rn = request.path_params["mid"], int(request.path_params["rn"])
        if mid not in mistakes:
            mistakes[mid] = RV.match_mistakes(app, mid)
        return RV.round_replay(app, mid, rn, mistakes[mid])

    async def radar_image(request: Request):
        try:
            path = RV.radar_file(request.path_params["map"], request.query_params.get("lower") == "1")
        except (AnalysisError, KeyError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "max-age=86400"})

    routes = [
        Route("/api/ping", lambda r: JSONResponse({"app": "stratmax"})),
        Route("/api/alive", LC.alive_endpoint(life)),
        Route("/", root),
        Route("/replay", page("index.html")),
        *[Route(f"/{s['id']}", page("section.html")) for s in MENU.SECTIONS],
        Route("/api/menu", menu_page),
        Route("/api/update", handled(lambda r: UP.status(app, force=r.query_params.get("force") == "1"))),
        Route("/api/update/install", writer(lambda r, d: UP.install(app)), methods=["POST"]),
        Route("/api/tool/{name}", run_tool, methods=["POST"]),
        Route("/api/overview", handled(lambda r: OV.overview(app))),
        Route("/api/matches", handled(lambda r: RV.matches(app))),
        Route("/api/match/{mid}", handled(lambda r: RV.match_rounds(app, r.path_params["mid"]))),
        Route("/api/round/{mid}/{rn:int}", handled(round_payload)),
        Route("/api/map/{map}", handled(lambda r: RV.map_info(r.path_params["map"]))),
        Route("/api/radar/{map}", radar_image),
        Route("/maps", page("maps.html")),
        Route(
            "/api/views/search",
            writer(
                lambda r, d: SI.search(
                    app,
                    MV.MapFilters.from_params(
                        {k: str(v) for k, v in (d.get("filters") or {}).items() if v is not None}
                    ),
                    SI.Sketch.from_dict(d.get("sketch") or {}),
                )
            ),
            methods=["POST"],
        ),
        Route("/api/views/options", handled(lambda r: MV.options(app, r.query_params.get("map")))),
        Route(
            "/api/views/heatmap",
            handled(
                lambda r: MV.heatmap(
                    app, MV.MapFilters.from_params(r.query_params), r.query_params.get("kind") or "deaths"
                )
            ),
        ),
        Route(
            "/api/views/overlay",
            handled(
                lambda r: MV.overlay(
                    app,
                    MV.MapFilters.from_params(r.query_params),
                    r.query_params.get("align") or "freeze_end",
                    _int(r.query_params.get("max_rounds")),
                )
            ),
        ),
        Route("/editor", page("editor.html")),
        Route(
            "/api/drawings/{mid}/{rn:int}",
            handled(lambda r: {"drawings": CO.round_drawings(app, r.path_params["mid"], r.path_params["rn"])}),
        ),
        Route("/api/drawings/{mid}/{rn:int}", writer(save_drawing), methods=["POST"]),
        Route(
            "/api/drawings/{mid}/{rn:int}/delete",
            writer(lambda r, d: CO.delete_drawing(app, int(d.get("id") or 0))),
            methods=["POST"],
        ),
        Route("/api/playlists", handled(lambda r: CO.list_playlists(app))),
        Route("/api/playlists", writer(new_playlist), methods=["POST"]),
        Route("/api/playlists/{pid:int}", handled(lambda r: CO.get_playlist(app, r.path_params["pid"]))),
        Route(
            "/api/playlists/{pid:int}/add",
            writer(
                lambda r, d: CO.add_to_playlist(
                    app,
                    r.path_params["pid"],
                    str(d.get("match") or ""),
                    int(d.get("round") or 0),
                    d.get("from_tick"),
                    d.get("to_tick"),
                    d.get("comment"),
                )
            ),
            methods=["POST"],
        ),
        Route(
            "/api/playlists/{pid:int}/remove",
            writer(lambda r, d: CO.remove_item(app, r.path_params["pid"], int(d.get("seq") or 0))),
            methods=["POST"],
        ),
        Route(
            "/api/playlists/{pid:int}/move",
            writer(
                lambda r, d: CO.move_item(app, r.path_params["pid"], int(d.get("seq") or 0), int(d.get("delta") or 0))
            ),
            methods=["POST"],
        ),
        Route(
            "/api/playlists/{pid:int}/delete",
            writer(lambda r, d: CO.delete_playlist(app, r.path_params["pid"])),
            methods=["POST"],
        ),
        Route("/api/clips", writer(clip), methods=["POST"]),
        Route("/playbook", page("playbook.html")),
        Route(
            "/api/playbook",
            handled(
                lambda r: PS.list_plays(app, r.query_params.get("map") or None, r.query_params.get("side") or None)
            ),
        ),
        Route("/api/playbook/from_round", writer(play_from_round), methods=["POST"]),
        Route(
            "/api/playbook/{map}/heights",
            writer(lambda r, d: PS.heights(app, r.path_params["map"], d.get("points") or [])),
            methods=["POST"],
        ),
        Route(
            "/api/playbook/new",
            writer(lambda r, d: PS.save_play(app, d.get("play") if isinstance(d.get("play"), dict) else {}, new=True)),
            methods=["POST"],
        ),
        Route(
            "/api/playbook/{map}/{pid}",
            handled(lambda r: PS.get_play(app, r.path_params["pid"], r.path_params["map"])),
        ),
        Route("/api/playbook/{map}/{pid}", writer(save_play), methods=["POST"]),
        Route(
            "/api/playbook/{map}/{pid}/delete",
            writer(lambda r, d: PS.delete_play(app, r.path_params["pid"], r.path_params["map"])),
            methods=["POST"],
        ),
        Route(
            "/api/playbook/{map}/{pid}/example",
            writer(
                lambda r, d: PS.add_example(
                    app, r.path_params["pid"], str(d.get("match") or ""), int(d.get("round") or 0), r.path_params["map"]
                )
            ),
            methods=["POST"],
        ),
        Route(
            "/api/playbook/{map}/{pid}/spread",
            handled(lambda r: PS.example_spread(app, r.path_params["pid"], r.path_params["map"])),
        ),
        Route("/api/playbook/{map}/{pid}/report", handled(play_report)),
        Route(
            "/api/playbook/{map}/{pid}/playlist",
            writer(
                lambda r, d: PS.playlist_from_play(
                    app,
                    r.path_params["pid"],
                    str(d.get("name") or ""),
                    str(d.get("only") or "all"),
                    r.path_params["map"],
                )
            ),
            methods=["POST"],
        ),
        Route("/clips/{name}", clip_file),
        Route("/api/editor/{map}", handled(lambda r: ME.editor_state(app, r.path_params["map"]))),
        Route(
            "/api/editor/{map}/zones/preview",
            map_writer(lambda m, d: ME.preview_zones(app, m, d.get("doc") or {})),
            methods=["POST"],
        ),
        Route(
            "/api/editor/{map}/zones",
            map_writer(lambda m, d: ME.save_zones(app, m, d.get("doc") or {}, d.get("base_version"))),
            methods=["POST"],
        ),
        Route(
            "/api/editor/{map}/jumps",
            map_writer(lambda m, d: ME.save_jumps(app, m, d.get("spots") or [], d.get("base_version"))),
            methods=["POST"],
        ),
        Route(
            "/api/editor/{map}/low_contrast",
            map_writer(lambda m, d: ME.save_low_contrast(app, m, d.get("spots") or [])),
            methods=["POST"],
        ),
        Mount("/static", PageFiles(directory=STATIC), name="static"),
    ]
    middleware = [
        Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"]),
        Middleware(LC.BusyMiddleware, life=life),
    ]
    return Starlette(routes=routes, middleware=middleware)


def serve_app(app: App, open_browser: bool = True) -> str:
    """StratMax as an app (Phase 12a, D-108): open it in the browser, stop when the last StratMax tab is closed.

    A second start while one runs only opens a new tab on the running one. Returns what happened, for the log."""
    import threading
    import webbrowser

    import uvicorn

    from stratmax.settings.analysis import load_analysis

    state = app.layout.root / "app.json"
    port = LC.running(state)
    if port:
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        return f"StratMax was already running on port {port}; opened a new tab"
    cfg = load_analysis(app.settings.config_dir).review
    life = LC.Lifecycle(grace_s=cfg.app_close_grace_s, first_page_s=cfg.app_first_page_s)
    port = LC.free_port()
    config = uvicorn.Config(make_app(app, life=life), host="127.0.0.1", port=port, log_level="warning", log_config=None)
    server = uvicorn.Server(config)
    LC.write_state(state, port)
    LC.watch(life, server)
    url = f"http://127.0.0.1:{port}/"
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    log.info("StratMax app started on %s", url)
    try:
        server.run()
    finally:
        LC.clear_state(state)
    return f"StratMax stopped: {life.stop_reason or 'asked to stop'}"


def serve(app: App, port: int, open_browser: bool = True) -> None:
    import threading
    import webbrowser

    import uvicorn

    url = f"http://127.0.0.1:{port}/"
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(make_app(app), host="127.0.0.1", port=port, log_level="warning")
