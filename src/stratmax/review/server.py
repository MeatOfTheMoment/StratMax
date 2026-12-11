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

from stratmax.chat import memory as MEM
from stratmax.chat import service as AI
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
from stratmax.services import utilityviews as UV
from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App, NotFound
from stratmax.settings.loader import ConfigError
from stratmax.storage import catalog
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
    code_at_start = LC.code_stamp()  # pages warn when the files on disk are newer (D-136)
    mistakes: dict[str, list] = {}
    token = token or secrets.token_urlsafe(24)

    def handled(fn):
        async def endpoint(request: Request):
            try:
                with catalog.session():  # the request's reads share one connection (D-147)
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

    def writer(fn, in_thread: bool = False):
        """A change (map editor, drawings, playlists, clips): token, JSON, this server's own page only (see the
        module docstring). `fn(request, data)` returns the JSON answer; `in_thread` for ones that go online."""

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
                res = await run_in_threadpool(fn, request, data) if in_thread else fn(request, data)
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

    def zones_export(r: Request):
        """The map's saved zone file as a download (D-123)."""
        from starlette.responses import Response

        try:
            name, text = ME.export_zones(app, r.path_params["map"])
        except ConfigError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        return Response(
            text.encode("utf-8"),
            media_type="application/x-yaml",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
        )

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
        "@faceit_sync": AA.faceit_sync,
        "@faceit_missing": AA.faceit_missing,
        "@export_cs2": AA.export_cs2,
        "@notes_list": AA.notes_list,
        "@notes_add": AA.notes_add,
        "@notes_update": AA.notes_update,
        "@notes_delete": AA.notes_delete,
        "@roster_add_many": AA.roster_add_many,
        "@presets_overview": AA.presets_overview,
        "@preset_save": AA.preset_save,
        "@faceit_key": AA.faceit_key,
        "@connections": AA.connections,
        "@connection_key": AA.connection_key,
        "@connection_check": AA.connection_check,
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
        return JSONResponse({"sections": sections, "top": MENU.TOP_TABS, "moved": MENU.MOVED, "folded": MENU.FOLDED})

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

    async def ai_file(request: Request):
        """A document the chat made (D-138), by name only, shown in the browser."""
        from stratmax.services.documents import path_of

        p = path_of(app, request.path_params["name"])
        if p is None:
            return JSONResponse({"error": "no such document"}, status_code=404)
        kind = "application/pdf" if p.suffix == ".pdf" else "text/html"
        headers = {
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        }
        return FileResponse(p, media_type=kind, headers=headers, content_disposition_type="inline", filename=p.name)

    def ai_file_reveal(_r: Request, d: dict):
        import subprocess

        from stratmax.services.documents import path_of

        p = path_of(app, str(d.get("name") or ""))
        if p is None:
            raise AnalysisError("that document is gone")
        subprocess.Popen(["explorer", f"/select,{p}"])  # noqa: S607 - Windows Explorer, a path StratMax made
        return {"shown": p.name}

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

    from starlette.concurrency import run_in_threadpool

    from stratmax.services import steam as ST
    from stratmax.services import teampage as TP

    def _ids(r: Request) -> list[str]:
        return [i for i in (r.query_params.get("ids") or "").split(",") if i][:60]

    def threaded(fn):
        """Like handled, for answers that may go online (Steam, FACEIT): off the event loop."""

        async def endpoint(request: Request):
            try:
                return JSONResponse(await run_in_threadpool(fn, request))
            except (AnalysisError, NotFound) as exc:
                return JSONResponse({"error": str(exc)}, status_code=404)
            except Exception:
                log.exception("app request failed")
                return JSONResponse({"error": "something went wrong; see data/logs"}, status_code=500)

        return endpoint

    def faceit_team(r: Request):
        """FACEIT's scoreboard view of one opponent for The Ops (D-122); never raises to the page."""
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit_scout as FS

        name = (r.query_params.get("name") or "").strip()[:100]
        if not name:
            return {"found": False, "why": "no team given"}
        try:
            return FS.team_scout(
                app,
                name,
                team_id=(r.query_params.get("fid") or "")[:40] or None,
                refresh=r.query_params.get("refresh") == "1",
            )
        except FaceitError as exc:
            return {"found": False, "why": str(exc)}
        except Exception:
            log.exception("faceit team scouting failed")
            return {"found": False, "why": "FACEIT could not be reached"}

    def _prep_args(q) -> dict:
        steps = [x.strip()[:20] or None for x in str(q.get("steps") or "").split(",")][:12] if q.get("steps") else []
        return {
            "opponent": str(q.get("team") or "")[:100],
            "best_of": str(q.get("format") or "bo3")[:5],
            "first": str(q.get("first") or "us")[:5],
            "steps": steps,
            "faceit_team_id": str(q.get("fid") or "")[:40] or None,
        }

    def team_roles(r: Request):
        """Provisional roles per player for My Team's cards and The Ops (Phase 14, D-143); a refusal is a message."""
        from stratmax.services import roles as RL

        team = (r.query_params.get("team") or "my team").strip()[:100]
        why = RL.allowed_team(app, team)
        if why:
            return {"allowed": False, "why": why}
        return {"allowed": True, **RL.team_roles(app, team)}

    def prep(r: Request):
        """Match prep and the veto walkthrough for The Ops > Prep (Phase 14, D-143)."""
        from stratmax.services import matchprep as MP

        return MP.match_prep(app, **_prep_args(r.query_params))

    def prep_pdf(_r: Request, d: dict):
        from stratmax.services import matchprep as MP

        return MP.save_pdf(app, MP.match_prep(app, **_prep_args(d)))

    def match_report_view(r: Request):
        """A match report for Demos > Match report (Phase 15, D-145); the page may show private plays."""
        from stratmax.services import matchreport as MR

        ref = (r.query_params.get("match") or "").strip()
        if not ref:
            raise AnalysisError("pick a match")
        return MR.match_report(app, ref, include_private_plays=True)

    def their_plays(r: Request):
        """The Ops > a team > Their plays (Phase 15, D-145); a refusal (not scouted) is a message."""
        from stratmax.services import tactics as TA

        p = r.query_params
        team = (p.get("team") or "my team").strip()[:100]
        why = TA.allowed(app, team)
        if why:
            return {"allowed": False, "why": why}
        return {
            "allowed": True,
            **TA.their_plays(app, team, p.get("map") or "", p.get("side") or "T", p.get("buy") or "full"),
        }

    def their_play_save(_r: Request, d: dict):
        from stratmax.services import tactics as TA

        return TA.save_as_play(
            app,
            str(d.get("team") or "")[:100],
            str(d.get("map") or ""),
            str(d.get("side") or "T"),
            int(d.get("group") or 0),
            str(d.get("name") or "")[:80],
            str(d.get("buy") or "full"),
        )

    def match_report_pdf(_r: Request, d: dict):
        from stratmax.services import matchreport as MR

        rep = MR.match_report(app, str(d.get("match") or ""), include_private_plays=True)
        return MR.save_pdf(app, rep, with_clips=bool(d.get("clips")))

    def prep_reveal(_r: Request, d: dict):
        import subprocess

        from stratmax.services.documents import path_of

        p = path_of(app, str(d.get("name") or ""))
        if p is None:
            raise AnalysisError("that document is gone")
        subprocess.Popen(["explorer", f"/select,{p}"])  # noqa: S607 - Windows Explorer, a path StratMax made
        return {"shown": p.name}

    def faceit_next(r: Request):
        """My team's next FACEIT league match for the Overview (D-124); never raises to the page."""
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit as FA
        from stratmax.services import faceit_next as FN

        if not FA.api_key():
            return {"configured": False, "why": "add your FACEIT key under Settings > Connections"}
        try:
            return FN.next_matches(app)
        except FaceitError as exc:
            return {"configured": True, "next": None, "matches": [], "error": str(exc)}
        except Exception:
            log.exception("faceit next match failed")
            return {"configured": True, "next": None, "matches": [], "error": "FACEIT could not be reached"}

    def faceit_next_add(_r: Request, d: dict):
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit_next as FN

        try:
            return FN.add_link(app, str(d.get("link") or ""))
        except (FaceitError, ValueError) as exc:
            raise ConfigError(str(exc)) from exc  # shown on the page as it is

    def faceit_next_remove(_r: Request, d: dict):
        from stratmax.services import faceit_next as FN

        return FN.remove_link(app, str(d.get("id") or "")[:60])

    # --- Benchmarks > FACEIT divisions (D-130): a division preset's seasons, teams and matches on FACEIT
    def faceit_division(r: Request):
        """Never raises to the page: no key, a FACEIT problem or a bad pick come back as `error`."""
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit as FA
        from stratmax.services import faceit_div as FD

        q = r.query_params
        presets = FD.faceit_presets(app)
        if not FA.api_key():
            return {"configured": False, "presets": presets, "why": "add your FACEIT key under Settings > Connections"}
        pick = q.get("preset") or (presets[0]["id"] if presets else "")
        if not pick:
            return {"configured": True, "presets": [], "error": "no division presets: add one in Benchmarks > presets"}
        try:
            season = int(q["season"]) if q.get("season") else None
            return {
                "configured": True,
                "presets": presets,
                **FD.division(app, pick, season=season, team=q.get("team") or None),
            }
        except (FaceitError, ValueError) as exc:
            return {"configured": True, "presets": presets, "preset": pick, "error": str(exc)}
        except Exception:
            log.exception("faceit division failed")
            return {"configured": True, "presets": presets, "preset": pick, "error": "FACEIT could not be reached"}

    def faceit_division_link(_r: Request, d: dict):
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit_div as FD

        try:
            return FD.add_link(app, str(d.get("preset") or ""), str(d.get("link") or ""))
        except (FaceitError, ValueError) as exc:
            raise ConfigError(str(exc)) from exc

    def faceit_division_target(_r: Request, d: dict):
        from stratmax.services import faceit_div as FD

        return FD.set_target(app, str(d.get("preset") or ""), str(d.get("team") or "")[:120], bool(d.get("on")))

    # --- the Overview's Next step card (D-131)
    from stratmax.services import setup_steps as SS

    def setup_skip(_r: Request, d: dict):
        return SS.skip(app, str(d.get("step") or ""), undo=bool(d.get("undo")))

    # --- the Benchmarks page cards (D-131)
    from stratmax.services import benchpage as BP

    def bench_page(r: Request):
        try:
            return BP.page(app, r.query_params.get("preset") or None)
        except ValueError as exc:
            return {"error": str(exc)}

    def bench_download(r: Request):
        """Card 4 for a FACEIT division: the target teams' matches on the target maps not stored yet."""
        from stratmax.faceit.client import FaceitError
        from stratmax.services import faceit as FA
        from stratmax.services import faceit_div as FD

        if not FA.api_key():
            return {"configured": False, "why": "add your FACEIT key under Settings > Connections"}
        try:
            return {"configured": True, **FD.to_download(app, str(r.query_params.get("preset") or ""))}
        except (FaceitError, ValueError) as exc:
            return {"configured": True, "error": str(exc)}
        except Exception:
            log.exception("benchmark downloads list failed")
            return {"configured": True, "error": "FACEIT could not be reached"}

    def bench_maps(_r: Request, d: dict):
        maps = d.get("maps")
        if not isinstance(maps, list) or len(maps) > 20:
            raise ValueError("pick the maps")
        return BP.save_maps(
            app, str(d.get("preset") or ""), [str(m) for m in maps], int(d.get("per_team_per_map") or 0)
        )

    def bench_teams(_r: Request, d: dict):
        teams = d.get("teams")
        if not isinstance(teams, list):
            raise ValueError("give the teams as a list")
        return BP.save_teams(app, str(d.get("preset") or ""), [str(t)[:120] for t in teams])

    def bench_scouting(_r: Request, d: dict):
        if not isinstance(d.get("all"), bool):
            raise ValueError("all is true or false")
        return BP.save_scouting(app, str(d.get("preset") or ""), d["all"])

    def bench_refresh(_r: Request, d: dict):
        from stratmax.services.wantlist import refresh

        return refresh(app, str(d.get("preset") or "") or None)

    # --- the Demos page cards (D-127): import in the background, the inbox, stored matches with type and tags
    from stratmax.services import import_job as IJ

    def _busy(d: int) -> None:
        with life._lock:  # an import keeps StratMax running when the last tab closes (D-108)
            life.busy += d

    imports = IJ.ImportJob(app, busy=_busy)

    def _as_config_error(fn):
        def call(r: Request, d: dict):
            try:
                return fn(r, d)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc  # shown on the page as it is

        return call

    def import_pick(_r: Request, d: dict):
        start = next((p for p in app.settings.inbox.paths if p.is_dir()), None)
        return {"paths": IJ.pick(str(d.get("kind") or ""), start)}

    def import_start(_r: Request, d: dict):
        paths = d.get("paths") or []
        if not isinstance(paths, list) or len(paths) > 500:
            raise ValueError("give up to 500 paths")
        return imports.start(str(d.get("kind") or ""), [str(p) for p in paths], d.get("match_type") or None)

    def demo_type(_r: Request, d: dict):
        return IJ.set_type(app, str(d.get("match") or ""), str(d.get("match_type") or ""))

    def demos_missing(r: Request):
        """The Missing demos card (D-127, from D-125); never raises to the page."""
        from stratmax.services import faceit as FA

        if not FA.api_key():
            return {"configured": False, "why": "add your FACEIT key under Settings > Connections"}
        try:
            res = IJ.link_then_missing(app, refresh=r.query_params.get("refresh") == "1")
        except ValueError as exc:
            return {"configured": True, "error": str(exc)}
        except Exception:
            log.exception("missing demos failed")
            return {"configured": True, "error": "FACEIT could not be reached"}
        return {"configured": True, **res}

    def cs2_delete(_r: Request, d: dict):
        ids = d.get("match_ids")
        if ids == "all":
            return IJ.clear_cs2_copies(app)
        if not isinstance(ids, list) or not ids or len(ids) > 5000:
            raise ValueError("pick the copies to delete")
        return IJ.clear_cs2_copies(app, [str(i) for i in ids])

    def demo_delete(_r: Request, d: dict):
        if imports.running:
            raise ValueError("an import is running: delete the match once it has finished")
        return IJ.delete_match(app, str(d.get("match") or ""))

    def demo_cs2(_r: Request, d: dict):
        return IJ.watch_in_cs2(app, str(d.get("match") or ""))

    def demo_tag(_r: Request, d: dict):
        return IJ.change_tag(app, str(d.get("match") or ""), str(d.get("tag") or ""), bool(d.get("remove")))

    def faceit_links(r: Request):
        from stratmax.services import faceit as FA

        try:
            return FA.player_links(app, _ids(r))
        except Exception:
            log.info("faceit links unavailable")
            return {"links": {}, "why": "FACEIT could not be reached"}

    # --- Ask StratMax (Phase 10, D-133) ---------------------------------------------------------------------------
    def _ai(fn):
        """An AI step: a ProviderError (no key, not signed in, unreachable) is a plain message for the page."""
        from stratmax.chat.providers import ProviderError

        def run(*args):
            try:
                return fn(*args)
            except ProviderError as exc:
                raise AnalysisError(str(exc)) from exc

        return run

    def ai_ask(_r: Request, d: dict):
        _chat, jobs = AI.chat(app)
        opt = lambda k: (str(d[k])[:200] or None) if d.get(k) else None  # noqa: E731
        hist = d.get("history") if isinstance(d.get("history"), list) else None
        q = str(d.get("question") or "")
        return {"job": jobs.start(q, opt("provider"), opt("model"), opt("conversation"), hist, opt("resume"))}

    def ai_status(r: Request):
        return AI.chat(app)[1].status(r.path_params["job"])

    def ai_key(_r: Request, d: dict):
        return AI.set_key(app, str(d.get("provider") or ""), d.get("key"))

    def ai_forget(_r: Request, d: dict):
        AI.chat(app)[0].forget(str(d.get("conversation") or ""))
        return {"forgotten": True}

    def ai_memory_draft(_r: Request, d: dict):
        from stratmax.chat.engine import clean_history

        hist = clean_history(d.get("history") if isinstance(d.get("history"), list) else None)
        opt = lambda k: (str(d[k])[:200] or None) if d.get(k) else None  # noqa: E731
        return MEM.summarize(app, AI.chat(app)[0], hist, opt("provider"), opt("model"))

    def ai_memory_update(_r: Request, d: dict):
        on = d.get("enabled")
        return MEM.update(app, str(d.get("id") or ""), d.get("title"), d.get("text"), None if on is None else bool(on))

    async def avatar_file(request: Request):
        try:
            path = await run_in_threadpool(ST.avatar, app, request.path_params["sid"])
        except AnalysisError:
            path = None
        if path is None:
            return JSONResponse({"error": "no avatar"}, status_code=404)
        kind = "image/png" if path.read_bytes()[:4] == b"\x89PNG" else "image/jpeg"
        return FileResponse(path, media_type=kind, headers={"Cache-Control": "max-age=3600"})

    routes = [
        Route("/team", page("team.html")),
        Route("/ops", page("team.html")),
        Route("/connections", page("connections.html")),
        Route("/ask", page("ask.html")),
        Route("/api/ai/providers", threaded(_ai(lambda r: AI.providers(app)))),
        Route(
            "/api/ai/models",
            threaded(_ai(lambda r: AI.models(app, r.query_params.get("provider") or ""))),
        ),
        Route("/api/ai/ask", writer(_ai(ai_ask)), methods=["POST"]),
        Route("/api/ai/ask/{job}", handled(_ai(ai_status))),
        Route("/api/ai/key", writer(_ai(ai_key), in_thread=True), methods=["POST"]),
        Route("/api/ai/forget", writer(_ai(ai_forget)), methods=["POST"]),
        Route("/api/ai/file/{name}", ai_file),
        Route("/api/ai/file-reveal", writer(_ai(ai_file_reveal)), methods=["POST"]),
        Route("/api/ai/memory", handled(_ai(lambda r: {"memories": MEM.load(app), "max": MEM.MAX_MEMORIES}))),
        Route("/api/ai/memory/draft", writer(_ai(ai_memory_draft), in_thread=True), methods=["POST"]),
        Route(
            "/api/ai/memory/add",
            writer(_ai(lambda _r, d: MEM.add(app, d.get("title"), d.get("text"), d.get("conversation")))),
            methods=["POST"],
        ),
        Route("/api/ai/memory/update", writer(_ai(ai_memory_update)), methods=["POST"]),
        Route(
            "/api/ai/memory/delete",
            writer(_ai(lambda _r, d: MEM.delete(app, str(d.get("id") or "")))),
            methods=["POST"],
        ),
        Route(
            "/api/ai/claude/signin",
            writer(_ai(lambda _r, _d: AI.sign_in()), in_thread=True),
            methods=["POST"],
        ),
        Route("/api/team/cards", handled(lambda r: TP.my_team_cards(app))),
        Route(
            "/api/team/performance",
            handled(lambda r: TP.performance(app, r.query_params.get("team") or "my team")),
        ),
        Route("/api/ops", handled(lambda r: TP.opponents(app))),
        Route("/api/team/roles", threaded(team_roles)),
        Route("/api/steam/profiles", threaded(lambda r: ST.profiles(app, _ids(r)))),
        Route("/api/faceit/links", threaded(faceit_links)),
        Route("/api/faceit/team", threaded(faceit_team)),
        Route("/api/faceit/next", threaded(faceit_next)),
        Route("/api/prep", threaded(prep)),
        Route("/api/prep/pdf", writer(prep_pdf, in_thread=True), methods=["POST"]),
        Route("/api/prep/reveal", writer(prep_reveal), methods=["POST"]),
        Route("/api/match/report", threaded(match_report_view)),
        Route("/api/match/report/pdf", writer(match_report_pdf, in_thread=True), methods=["POST"]),
        Route("/api/team/plays", threaded(their_plays)),
        Route("/api/team/plays/save", writer(their_play_save, in_thread=True), methods=["POST"]),
        Route("/api/faceit/division", threaded(faceit_division)),
        Route("/api/benchmarks/page", threaded(bench_page)),
        Route("/api/benchmarks/download", threaded(bench_download)),
        Route("/api/benchmarks/maps", writer(_as_config_error(bench_maps), in_thread=True), methods=["POST"]),
        Route("/api/benchmarks/teams", writer(_as_config_error(bench_teams), in_thread=True), methods=["POST"]),
        Route("/api/benchmarks/scouting", writer(_as_config_error(bench_scouting), in_thread=True), methods=["POST"]),
        Route("/api/benchmarks/refresh", writer(_as_config_error(bench_refresh), in_thread=True), methods=["POST"]),
        Route("/api/faceit/division/link", writer(faceit_division_link, in_thread=True), methods=["POST"]),
        Route(
            "/api/faceit/division/target",
            writer(_as_config_error(faceit_division_target), in_thread=True),
            methods=["POST"],
        ),
        Route("/api/faceit/next/add", writer(faceit_next_add, in_thread=True), methods=["POST"]),
        Route("/api/faceit/next/remove", writer(faceit_next_remove), methods=["POST"]),
        Route("/api/avatar/{sid}", avatar_file),
        Route("/api/import/pick", writer(_as_config_error(import_pick), in_thread=True), methods=["POST"]),
        Route("/api/import/start", writer(_as_config_error(import_start)), methods=["POST"]),
        Route("/api/import/status", handled(lambda r: imports.status())),
        Route("/api/demos/inbox", threaded(lambda r: IJ.inbox_waiting(app))),
        Route(
            "/api/demos/stored",
            threaded(
                lambda r: IJ.stored_matches(
                    app,
                    int(r.query_params.get("limit") or 25),
                    int(r.query_params.get("offset") or 0),
                    r.query_params.get("sort") or "played",
                    r.query_params.get("desc") != "0",
                    (r.query_params.get("type") or "")[:20],
                    (r.query_params.get("tag") or "")[:60],
                )
            ),
        ),
        Route("/api/demos/missing", threaded(demos_missing)),
        Route("/api/demos/cs2", threaded(lambda r: IJ.cs2_copies(app))),
        Route("/api/demos/cs2/watch", writer(_as_config_error(demo_cs2), in_thread=True), methods=["POST"]),
        Route("/api/storage", threaded(lambda r: IJ.storage_overview(app))),
        Route("/api/storage/cs2/delete", writer(_as_config_error(cs2_delete), in_thread=True), methods=["POST"]),
        Route("/api/demos/type", writer(_as_config_error(demo_type), in_thread=True), methods=["POST"]),
        Route("/api/demos/tag", writer(_as_config_error(demo_tag), in_thread=True), methods=["POST"]),
        Route("/api/demos/delete", writer(_as_config_error(demo_delete), in_thread=True), methods=["POST"]),
        Route("/api/ping", lambda r: JSONResponse({"app": "stratmax"})),
        Route("/api/alive", LC.alive_endpoint(life)),
        Route("/api/code", LC.code_endpoint(code_at_start)),
        Route("/", root),
        Route("/replay", page("index.html")),
        *[Route(f"/{s['id']}", page("section.html")) for s in MENU.SECTIONS],
        Route("/api/menu", menu_page),
        Route("/api/update", handled(lambda r: UP.status(app, force=r.query_params.get("force") == "1"))),
        Route("/api/update/install", writer(lambda r, d: UP.install(app)), methods=["POST"]),
        Route("/api/tool/{name}", run_tool, methods=["POST"]),
        Route("/api/overview", handled(lambda r: OV.overview(app, r.query_params.get("season")))),
        Route("/api/setup/next", threaded(lambda r: SS.next_step(app))),
        Route("/api/setup/skip", writer(_as_config_error(setup_skip), in_thread=True), methods=["POST"]),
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
            "/api/views/utility",
            handled(
                lambda r: UV.utility(
                    app,
                    MV.MapFilters.from_params(r.query_params),
                    r.query_params.get("types"),
                    r.query_params.get("u_from"),
                    r.query_params.get("u_to"),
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
        Route("/api/editor/{map}/zones/export", zones_export),
        Route(
            "/api/editor/{map}/zones/import",
            map_writer(lambda m, d: ME.import_zones(app, m, d.get("text") or "")),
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
