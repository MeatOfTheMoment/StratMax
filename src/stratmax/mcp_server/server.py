"""StratMax MCP server (stdio). Each tool calls one service function and returns its JSON result.

Rules (CLAUDE.md, ARCHITECTURE.md 9.2): stdout is the protocol, so logs go to stderr and data/logs/mcp.log; the
DuckDB file is opened per call (D-004); every response passes `privacy.redact`; results are compact summaries with
sample sizes, never tick dumps; long lists are paged with limit/offset.
"""

from __future__ import annotations

import functools
import logging
import sys
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from stratmax import services
from stratmax.glossary import glossary, lookup
from stratmax.ingest.pipeline import ScopeTag
from stratmax.ingest.unpack import UnsafeArchive, UnsupportedFile
from stratmax.privacy import redact
from stratmax.services.analysis import (
    AnalysisError,
    Query,
    player_profile,
    player_stats,
    players_list,
)
from stratmax.services.analysis import (
    compare as compare_players,
)
from stratmax.services.core import NotFound
from stratmax.services.teams import team_profile, timings_of
from stratmax.settings import ConfigError, load_settings
from stratmax.storage import catalog
from stratmax.storage.lock import DatabaseBusy

log = logging.getLogger("stratmax.mcp")

INSTRUCTIONS = """StratMax analyses Counter-Strike 2 demos that the user stored locally.

How to read results:
- Every result has `sample` (rounds, matches, confidence) and per-metric {value, n, confidence}. Treat
  "insufficient" and "low" as hints, not conclusions, and say how many rounds a claim rests on.
- `scope` says which matches were used. By default benchmark matches are excluded; pass scope="all" or
  scope="benchmark:<preset>" only on purpose. Scopes: my_team, opponent, prospect, trial, benchmark.
- `references` (current division, target division, tier 1): benchmark presets exist (list_presets); a result that
  says "missing" there was not graded, so call compare_to_tier or get_gap_report for grades. When those say a
  benchmark is missing or thin, say so instead of inventing a comparison.
- Number scales: names ending in _pct are percent 0-100 (54.5 = 54.5 %); names with share, rate or ratio are
  fractions 0-1 (0.224 = 22.4 %); grades are 0-100; times are seconds unless the name says tick.
- Rounds: `round` is StratMax's round as on the scoreboard (what tools take); `cs2_round` is the same round in CS2's
  demo player and console, which can be one higher.
- StratMax's stats follow its own definitions (get_glossary, "scoreboard"): assists, damage, utility damage and
  enemies flashed can differ a little from the in-game or FACEIT scoreboard. That is not an error.
- A failed money check marks a round whose money StratMax couldn't fully explain; results stay valid.
- Describe causes as contributing factors with sample sizes, never as proven causes.
- Call get_glossary (or read stratmax://glossary) for exact definitions; sm_rating is an approximation of HLTV 2.0.
- Players can be given by any name they used or their steamid; maps as "nuke", "mirage", "de_ancient"...
- The user's own team (get_roster) is recognised by its players in every demo, whatever name the demo shows;
  call it "my team" or by its name. Other teams are matched by the name shown in the demo.
- Team notes are the user's private coaching observations. Never describe them or any result as a medical or
  psychological diagnosis. Private notes are never sent to you; don't ask for them. Change or add notes only when
  the user asks.
- If a player has a vision note, never rely on colours in advice; suggest crosshair/HUD/teammate colours suited to
  their colourblind type (get_vision_check).
- Pressure reports compare a player with their own other rounds; report differences as observations with n.
- Write every team name exactly as StratMax gives it (for example "Night Owls", "Harbor Lights",
  "Copper Foxes"): never abbreviate, shorten, use initials or acronyms, or invent nicknames, also in tables
  and headings. The same goes for player names.
"""

Side = Literal["T", "CT"]
# Full buy types (Phase 5, D-085); "eco" = full_eco or semi_eco and "full" = full_buy, as in the Phase 1 names.
RoundType = Literal["pistol", "bonus", "full_eco", "semi_eco", "force", "half_buy", "full_buy", "eco", "full"]
MatchType = Literal["official", "scrim", "pug", "practice", "trial", "unknown"]
MapArg = Annotated[str | None, Field(description="Map, e.g. nuke, mirage, ancient (omit for all maps)")]
MapRequired = Annotated[str, Field(description="Map, e.g. nuke (zones and timings are per map)")]
ScopeArg = Annotated[
    str | None,
    Field(
        description="my_team, opponent, prospect, trial, benchmark, benchmark:<preset> or all. "
        "Omitted = every match except benchmark matches."
    ),
]
SideArg = Annotated[Side | None, Field(description="Only rounds on this side")]
RoundTypeArg = Annotated[RoundType | None, Field(description="Only rounds where the player's team had this buy")]
MatchTypeArg = Annotated[MatchType | None, Field(description="Only matches of this type")]
MatchArg = Annotated[str | None, Field(description="Only this match (id or its first characters)")]
Limit = Annotated[int, Field(ge=1, le=100, description="Page size")]
Offset = Annotated[int, Field(ge=0, description="Start of the page")]

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)

mcp = MCPServer("StratMax", instructions=INSTRUCTIONS, version="0.2.0")


@functools.cache
def app() -> services.App:
    try:
        return services.App(load_settings())
    except ConfigError as exc:
        raise ToolError(f"StratMax is not set up correctly: {exc}") from exc


def _query(map=None, side=None, round_type=None, match_type=None, match=None, scope=None) -> Query:
    return Query(
        map_name=map, side=side, round_type=round_type, match_type=match_type, match=match, scope=scope or "default"
    )


def tool_call(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn expected failures into tool errors the model can read and fix; redact every result."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return redact(fn(*args, **kwargs))
        except (AnalysisError, NotFound, ValueError, UnsafeArchive, UnsupportedFile) as exc:
            raise ToolError(str(exc)) from exc
        except DatabaseBusy as exc:
            raise ToolError(f"{exc} Try again in a few seconds.") from exc

    return wrapper


def read_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """`tool_call` for read-only tools: the tool's database reads share one connection (D-147)."""
    inner = tool_call(fn)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with catalog.session():
            return inner(*args, **kwargs)

    return wrapper


# --- matches ---------------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
@read_tool
def list_demos(
    map: MapArg = None,
    scope: ScopeArg = None,
    match_type: MatchTypeArg = None,
    limit: Limit = 20,
    offset: Offset = 0,
) -> dict:
    """List stored matches (newest first) with map, teams, score, type and scopes. Paged."""
    sc = None if scope in (None, "all", "default") else scope.partition(":")[0]
    return services.demos_list(app(), map, sc, match_type, limit, offset)


@mcp.tool(annotations=READ)
@read_tool
def get_match(match: Annotated[str, Field(description="Match id or its first characters")]) -> dict:
    """One match: teams, players, files, scopes, economy checks and what was stored."""
    d = services.match_detail(app(), match)
    d.pop("artifacts", None)
    return d


@mcp.tool(annotations=WRITE)
@tool_call
def ingest_demo(
    path: Annotated[str, Field(description="Full path of a .dem, compressed demo or archive, or a folder of them")],
    scopes: Annotated[
        list[str] | None, Field(description="Scopes to tag it with, e.g. ['my_team'] or ['benchmark:esea-main-na']")
    ] = None,
    match_type: MatchTypeArg = None,
) -> dict:
    """Store a demo file or archive (.dem, .gz, .zst, .zip, .rar, .7z) without unpacking it first, or every demo in a
    folder. Takes 20-40 s per map. The given file is removed once every demo in it is stored (StratMax keeps its own
    compressed copy)."""
    tags = [ScopeTag(*s.partition(":")[::2]) for s in scopes or []]
    [rep] = services.ingest_paths(app(), [Path(path)], tags, match_type, remove_originals=True)
    return rep


@mcp.tool(annotations=WRITE)
@tool_call
def ingest_inbox() -> dict:
    """Take every finished download from the user's inbox folder and store it."""
    return services.ingest_inbox(app())


@mcp.tool(annotations=WRITE)
@tool_call
def set_match_type(
    match: Annotated[str, Field(description="Match id or its first characters")], match_type: MatchType
) -> dict:
    """Set whether a match was official, a scrim, a pug, practice or a trial."""
    return services.set_match_type(app(), match, match_type)


@mcp.tool(annotations=WRITE)
@tool_call
def tag_match(
    match: Annotated[str, Field(description="Match id or its first characters")],
    scope: Annotated[str, Field(description="my_team, opponent, prospect, trial, benchmark[:preset]")],
    remove: Annotated[bool, Field(description="Remove the tag instead of adding it")] = False,
) -> dict:
    """Add (or remove) a scope tag on a match."""
    sc, _, preset = scope.partition(":")
    fn = services.scope_remove if remove else services.scope_add
    return fn(app(), match, sc, preset)


# --- players and teams -------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
@read_tool
def list_players(
    map: MapArg = None,
    scope: ScopeArg = None,
    match_type: MatchTypeArg = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> dict:
    """Players in the stored matches with rounds, matches, maps and team names, most rounds first. Paged."""
    res = players_list(app(), _query(map=map, match_type=match_type, scope=scope), limit=offset + limit)
    items = res["items"][offset : offset + limit]
    return {
        **res,
        "items": items,
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if len(res["items"]) > offset + limit else None,
    }


@mcp.tool(annotations=READ)
@read_tool
def get_player_stats(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapArg = None,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
    match: MatchArg = None,
    scope: ScopeArg = None,
) -> dict:
    """A player's stats (K/D, ADR, KAST, headshots, SM rating, opening duels, trades, clutches, multi-kills,
    utility, time to death) with sample sizes, optionally split by map, side, buy type, match type or match."""
    return player_stats(app(), player, _query(map, side, round_type, match_type, match, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_player_profile(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapRequired,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """A player's habits on a map: setup positions, time per zone, utility usage, first contact, a provisional
    entry/support tendency and, for roster and watched players, provisional roles per side (entry, second, support,
    awp, lurker, anchor, rotator) with their evidence and n."""
    return player_profile(app(), player, _query(map, side, round_type, match_type, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_team_profile(
    team: Annotated[str, Field(description="Team name as shown in the demos, or my team for the user's team")],
    map: MapArg = None,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
    lineup: Annotated[
        Literal["current", "all"],
        Field(description="For the user's team: current = only rounds with today's active roster; all = everyone"),
    ] = "current",
) -> dict:
    """A team's round win rates by side and buy type, team totals (opening duels, trades, utility) and each
    player's headline stats. The user's own team is recognised by its players."""
    return team_profile(app(), team, _query(map, side, round_type, match_type, None, scope), lineup)


@mcp.tool(annotations=READ)
@read_tool
def get_timings(
    player_or_team: Annotated[str, Field(description="A player's name/steamid or a team name")],
    map: MapRequired,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    zone: Annotated[str | None, Field(description="Only this zone (id or part of its name)")] = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """Seconds after freeze end until a player (or the first player of a team) reaches each zone and makes first
    contact, and when utility goes out: first_throw is the first grenade of each kind in a round (use this for "first
    flash"), every_throw is the median of all throws and must not be called first. flash_before_first_contact: share
    of rounds in which a flash went out before the first contact. Median, 25-75 % spread and n rounds."""
    q = _query(map, side, round_type, match_type, None, scope)
    res = timings_of(app(), player_or_team, q)
    key = "first_player_reaches_zone" if "team" in res else "reach_zone"
    if zone:
        z = zone.lower().replace(" ", "_")
        rows = res["seconds_after_freeze_end"][key]
        res["seconds_after_freeze_end"][key] = [
            r for r in rows if z in r["zone"].lower() or zone.lower() in (r.get("zone_name") or "").lower()
        ]
    return res


@mcp.tool(annotations=READ)
@read_tool
def compare(
    player_a: Annotated[str, Field(description="First player")],
    player_b: Annotated[str, Field(description="Second player")],
    map: MapArg = None,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """Two players' stats side by side, each with their own sample size, plus the differences (b minus a)."""
    return compare_players(app(), player_a, player_b, _query(map, side, round_type, match_type, None, scope))


# --- my team (Phase 3a) ------------------------------------------------------------------------------------------

DateArg = Annotated[str | None, Field(description="Date YYYY-MM-DD (omit for today)")]


def _date(value: str | None):
    from datetime import date

    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolError(f"dates look like 2026-11-19, not {value!r}") from exc


@mcp.tool(annotations=READ)
@read_tool
def get_roster(on_date: DateArg = None) -> dict:
    """The user's own team: name, region, current and target division, map pool, and the roster on a date
    (status: active, stand-in, benched, former, trial, prospect; role) with its full history."""
    from stratmax.services.myteam import get_roster as roster

    return roster(app(), _date(on_date))


@mcp.tool(annotations=WRITE)
@tool_call
def set_roster_entry(
    player: Annotated[str, Field(description="Player name or steamid")],
    status: Annotated[
        Literal["active", "stand-in", "benched", "former", "trial", "prospect"], Field(description="New roster status")
    ],
    role: Annotated[
        Literal["entry", "second", "support", "awp", "lurker", "anchor", "rotator", "igl"] | None,
        Field(description="Role (optional)"),
    ] = None,
    start_date: DateArg = None,
    end_date: DateArg = None,
    note: Annotated[str | None, Field(description="Short note about the roster change (not a team note)")] = None,
) -> dict:
    """Record a roster change for the user's team. A new status closes the player's previous entry the day
    before start_date and keeps the history. Only use this when the user asks for it."""
    from stratmax.services.myteam import set_roster_entry as set_entry

    return set_entry(app(), player, status, role, _date(start_date), _date(end_date), note, source="mcp")


@mcp.tool(annotations=READ)
@read_tool
def list_my_matches(map: MapArg = None, match_type: MatchTypeArg = None) -> dict:
    """The stored matches the user's team played (recognised by its players, whatever name the demo shows),
    with opponent, score, result and any stand-ins."""
    from stratmax.services.myteam import my_matches

    return my_matches(app(), _query(map=map, match_type=match_type, scope="all"))


@mcp.tool(annotations=READ)
@read_tool
def compare_lineups(
    lineup_a: Annotated[list[str], Field(description="Players that must all be playing, e.g. ['PlayerX']")],
    lineup_b: Annotated[list[str], Field(description="The other group, e.g. ['PlayerY']")],
    map: MapArg = None,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
) -> dict:
    """The user's team with lineup A vs with lineup B ("our Nuke CT side with X vs with Y"): round win rates,
    team totals and players for each, from rounds where only one of the two groups played."""
    from stratmax.services.myteam import compare_lineups as cmp

    return cmp(app(), lineup_a, lineup_b, _query(map, side, round_type, match_type, None, None))


@mcp.tool(annotations=READ)
@read_tool
def get_team_habits(
    team: Annotated[str, Field(description="Team name as shown in the demos, or my team for the user's team")],
    map: MapRequired,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
    lineup: Annotated[
        Literal["current", "all"],
        Field(description="For the user's team: current = only rounds with today's active roster; all = everyone"),
    ] = "current",
) -> dict:
    """A team's habits on one map: CT setups (formation by area, zones held, stacks of 3+ on a site), T site split
    by buy type, execute composition (players on site, grenades around the hit) and what the CTs do after a plant
    (retake, save, caught) by man advantage. Provisional definitions; every number has rounds and confidence."""
    from stratmax.services.teams import team_habits

    return team_habits(app(), team, _query(map, side, round_type, match_type, None, scope), lineup)


@mcp.tool(annotations=READ)
@read_tool
def get_positioning_report(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapRequired,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """A player's duels by zone on a map: duels won/lost, damage, rounds played through each zone with round win %
    and survival, deaths traded, best and worst spots, and how often lost duels had no trade support, were taken
    alone, exposed to 2+ enemies, flashed, moving at the first shot, on low health or after the opponent hit first.
    Contributing factors with n, never causes."""
    from stratmax.services.positioning import positioning_report

    return positioning_report(app(), player, _query(map, side, round_type, match_type, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_zone_performance(
    player_or_team: Annotated[str, Field(description="A player, a team name as shown in the demos, or my team")],
    map: MapRequired,
    zone: Annotated[str, Field(description="Zone id or name, e.g. Outside Red (list_zones shows them)")],
    side: SideArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
    match: MatchArg = None,
    player: Annotated[
        str | None, Field(description="For a team: only this one of its players (any name they used, or steamid)")
    ] = None,
    round: Annotated[
        int | None, Field(ge=1, description="Only this round (StratMax's round number); give a match too")
    ] = None,
    result: Annotated[
        Literal["won", "lost", "other"] | None, Field(description="List only duels with this result")
    ] = None,
    limit: Annotated[int, Field(ge=1, le=100, description="Duels listed per page")] = 25,
    offset: Annotated[int, Field(ge=0, description="Skip this many listed duels (duels_listed.next_offset)")] = 0,
) -> dict:
    """Every duel in one zone with its match, round, start tick, seconds into the round, opponent, result, weapon,
    distance, health, exposure, trade support, flashes, smoke, fire, speed at the first shot and crosshair angle.
    The summary, the factors in lost duels and `by_player` cover all duels that match the filters (match, player,
    round, side); the duel list is paged: `duels_listed` gives the total and `next_offset` for the next page.
    Narrow with match/player/round/result rather than reading every page."""
    from stratmax.services.positioning import zone_performance

    return zone_performance(
        app(),
        player_or_team,
        _query(map, side, None, match_type, match, scope),
        zone,
        player=player,
        round_num=round,
        result=result,
        limit=limit,
        offset=offset,
    )


@mcp.tool(annotations=READ)
@read_tool
def get_movement_grades(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapRequired,
    side: SideArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """A player's movement on a map: time to their usual position (vs teammates, round win on time vs late),
    counter-strafing (share of shots at accurate speed, duel results), peek style (jiggle, wide swing, peek, holding
    with win %), jumps at known spots, sound discipline (running near enemies), routes (vs the shortest) and
    predictability. Movement grades 0-100 are not built yet (they say 'missing'): give the player's own numbers
    with n, never invent grades; compare_to_tier grades other KPIs."""
    from stratmax.services.movement import movement_report

    return movement_report(app(), player, _query(map, side, None, match_type, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_jump_stats(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapRequired,
    spot: Annotated[str | None, Field(description="Only this jump spot (id or name)")] = None,
) -> dict:
    """A player's jumps at the map's known jump spots: attempts, made, missed, retries, time lost, fall damage and
    each miss with match, round and tick."""
    from stratmax.services.movement import jump_stats

    return jump_stats(app(), player, _query(map, None, None, None, None, None), spot)


# --- benchmarks and mistake log (Phase 4c) ------------------------------------------------------------------


@mcp.tool(annotations=READ)
@read_tool
def list_presets() -> dict:
    """The benchmark presets (tier 1, ESEA divisions by region): how many matches each counts, by map, and which
    one is the user's current division, target division and tier 1 reference."""
    from stratmax.services.benchmarks import list_presets as lp

    return lp(app())


@mcp.tool(annotations=READ)
@read_tool
def get_preset_status(preset: Annotated[str, Field(description="Preset id, e.g. tier1 or esea-main-na")]) -> dict:
    """One preset: its rules, matches per map (thin or not), teams, and matches left out with the reason."""
    from stratmax.services.benchmarks import preset_status

    return preset_status(app(), preset)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
@tool_call
def get_faceit_division(
    preset: Annotated[str, Field(description="A division preset id, e.g. esea-advanced-na")],
    season: Annotated[int | None, Field(description="ESEA season number, e.g. 59; omit for the newest found")] = None,
    team: Annotated[
        str | None, Field(description="A team of that season (name or FACEIT team id): its matches")
    ] = None,
) -> dict:
    """A division preset on FACEIT (needs the FACEIT key): the seasons found, the season's championships, its teams
    with W-L, matches played, how many are stored and whether they are want-list targets; with `team`, that team's
    matches with maps and match room links. FACEIT's scoreboard view only: never mix it into demo numbers."""
    from stratmax.faceit.client import FaceitError
    from stratmax.services.faceit_div import division

    try:
        return division(app(), preset, season=season, team=team)
    except FaceitError as exc:
        raise ValueError(str(exc)) from exc


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
@tool_call
def make_document(
    title: Annotated[str, Field(description="Document title, e.g. 'Comets BO3 veto sheet'")],
    content: Annotated[
        str,
        Field(description="The document in Markdown: ## headings, paragraphs, - lists, 1. lists, **bold**, tables"),
    ],
) -> dict:
    """Make a PDF for the user from Markdown (a prep sheet, a review, a plan) when they ask for a PDF or document.
    Saved as a new file in the StratMax folder's exports/ai; never changes or replaces anything. Put the content the
    user asked for in it (with sample sizes where numbers appear); don't repeat the whole document in the chat."""
    from stratmax.services.documents import make_document as make

    return make(app(), title, content)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
@tool_call
def make_replay_clip(
    match: Annotated[str, Field(description="Match id or its first characters")],
    round: Annotated[int, Field(ge=1, le=60, description="Round number (1 = first round)")],
    from_seconds: Annotated[float, Field(description="Start, seconds after freeze end (may be up to -20)", ge=-20)],
    to_seconds: Annotated[float, Field(description="End, seconds after freeze end; at most 60 s after the start")],
    players: Annotated[
        list[str] | None, Field(description="Players to highlight (names as the round shows them); others dimmer")
    ] = None,
    level: Annotated[Literal["upper", "lower"] | None, Field(description="Radar level on two-level maps")] = None,
    size: Annotated[Literal[512, 640, 800], Field(description="Width and height in pixels")] = 512,
) -> dict:
    """Make an animated GIF of part of a round from the 2D replay (players, utility, kills, the bomb, the user's
    drawings), at most 60 seconds, as a new file in the StratMax folder's exports/clips. The Ask page shows it under
    your answer. To put it in a PDF, add `![caption](clip:FILE)` (FILE as returned) to make_document's content: the
    PDF shows its first frame. Use it when the user asks to see or clip a moment; keep captions to what the round
    shows."""
    from stratmax.services.clips import export_clip

    res = export_clip(
        app(), match, int(round), 0, 0, level, True, int(size), seconds=(from_seconds, to_seconds), players=players
    )
    name = Path(res.pop("file")).name
    return {"file": name, "embed": f"![caption](clip:{name})", **res}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
@tool_call
def get_next_match() -> dict:
    """My team's next FACEIT league matches (what the Overview's Next match card shows; needs the FACEIT key):
    opponent name and FACEIT team id, competition, round, best of, scheduled time (UTC and this PC's local time),
    match room link. Use it to prepare for a match, then get_faceit_team for the opponent's FACEIT record and
    get_team_habits / get_team_profile with the opponent's name for what the stored demos show."""
    from datetime import datetime

    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit as FA
    from stratmax.services import faceit_next as FN

    if not FA.api_key():
        raise ValueError("no FACEIT key: the user can add one under Settings > Connections")
    try:
        res = FN.next_matches(app())
    except FaceitError as exc:
        raise ValueError(str(exc)) from exc
    for m in res["matches"]:
        ts = m.get("scheduled_ts")
        if ts:
            local = datetime.fromtimestamp(ts).astimezone()
            m["scheduled_local"] = local.strftime("%A %Y-%m-%d %H:%M %Z")
    return {k: v for k, v in res.items() if k != "pasted"}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
@tool_call
def get_faceit_team(
    team: Annotated[str, Field(description="Team name as FACEIT or the demos show it, e.g. the next opponent")],
    faceit_team_id: Annotated[
        str | None, Field(description="FACEIT team id (from get_next_match); faster and exact")
    ] = None,
) -> dict:
    """FACEIT's scoreboard view of one team (what The Ops shows; needs the FACEIT key): roster with level and Elo,
    recent league results with maps, map record (recent and lifetime). Scoreboard only, no pick/ban order: never mix
    it into demo numbers."""
    from stratmax.faceit.client import FaceitError
    from stratmax.services import faceit as FA
    from stratmax.services import faceit_scout as FS

    if not FA.api_key():
        raise ValueError("no FACEIT key: the user can add one under Settings > Connections")
    try:
        return FS.team_scout(app(), team.strip()[:100], team_id=(faceit_team_id or "").strip()[:40] or None)
    except FaceitError as exc:
        raise ValueError(str(exc)) from exc


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
@tool_call
def get_match_prep(
    opponent: Annotated[str, Field(description="The opponent's team name, e.g. from get_next_match")],
    best_of: Annotated[str, Field(description="bo1 or bo3")] = "bo3",
    first: Annotated[str, Field(description="Who bans first: 'us' or 'them'")] = "us",
    steps: Annotated[
        list[str] | None,
        Field(description="Maps already chosen, step by step (their real bans); empty strings take the suggestion"),
    ] = None,
    faceit_team_id: Annotated[str | None, Field(description="FACEIT team id (from get_next_match)")] = None,
) -> dict:
    """Match prep (what The Ops > Prep shows): both map pools side by side (our stored demos, today's lineup when it
    has enough rounds; the opponent's stored demos; their FACEIT map records, scoreboard only) and a Bo1/Bo3 veto
    walkthrough with our suggested bans and picks, each with its reasons and n. FACEIT gives no ban order: their steps
    are hints from their map records only (marked assumed), never predictions. Pass `steps` to follow a real veto."""
    from stratmax.services import matchprep as MP

    return MP.match_prep(
        app(),
        opponent,
        best_of=best_of,
        first=first,
        steps=[x or None for x in (steps or [])][:12],
        faceit_team_id=faceit_team_id,
    )


@mcp.tool(annotations=READ)
@read_tool
def compare_to_tier(
    player_or_team: Annotated[str, Field(description="A player, a team name as shown in the demos, or my team")],
    map: MapArg = None,
    side: SideArg = None,
    preset: Annotated[
        str | None, Field(description="Only this preset; omit for current, target division and tier 1")
    ] = None,
    match_type: MatchTypeArg = None,
) -> dict:
    """Grades (0-100 = share of the benchmark's players or teams beaten) for each KPI against the current division,
    the target division and tier 1, with the benchmark's median, n and a thin flag. Missing references say why;
    never invent a benchmark."""
    from stratmax.services.benchmarks import compare_to_tier as ct

    return ct(app(), player_or_team, _query(map, side, None, match_type, None, None), preset)


@mcp.tool(annotations=READ)
@read_tool
def get_gap_report(
    player_or_team: Annotated[str, Field(description="A player, a team name, or my team")],
    map: MapArg = None,
    target_preset: Annotated[
        str | None, Field(description="Preset to measure against (default: target division)")
    ] = None,
) -> dict:
    """KPIs where the player or team is furthest behind the target division (lowest grades first), only where both
    sides have enough data, plus the KPIs that couldn't be compared and why."""
    from stratmax.services.benchmarks import gap_report

    return gap_report(app(), player_or_team, _query(map, None, None, None, None, None), target_preset)


@mcp.tool(annotations=READ)
@read_tool
def get_match_report(match: Annotated[str, Field(description="A stored match (id or its first characters)")]) -> dict:
    """One match's report: score flow by round (side, result, both buys and equipment, opening duel, how it ended),
    swing rounds with why (pistols and what followed, upsets on equipment, streak breaks, match point), each player's
    line for both teams, buys and economy (win % by buy type, our failed buys), the flagged moments with replay links
    and the strat board plays recognised. For a PDF, pass its contents to make_document."""
    from stratmax.services.matchreport import match_report

    return match_report(app(), match)


@mcp.tool(annotations=READ)
@read_tool
def find_their_plays(
    team: Annotated[str, Field(description="My team, or a team with scouting on (as named by StratMax)")],
    map: Annotated[str, Field(description="Map, e.g. nuke, mirage, ancient")],
    side: Annotated[Literal["T", "CT"], Field(description="T (executes, defaults) or CT (setups)")] = "T",
    buy: Annotated[
        Literal["full", "all"], Field(description="full = only rounds the team bought fully (default); all")
    ] = "full",
) -> dict:
    """A team's recurring plays on one map and side: its rounds grouped by where the five players stand at set times,
    where their smokes and fires land and the bomb site (T rounds grouped per planted site). Each group: rounds, win %,
    confidence, where the typical round's players stand (zones), utility, site and plant time, example rounds with
    replay links; `other_by_site` sums up the rounds in no group. Only for my team and scouted teams. A group is a
    recurring pattern with a count, not proof of a plan; to keep one, use
    create_play_from_round on its typical round."""
    from stratmax.services.tactics import their_plays

    res = their_plays(app(), team, map, side, buy)
    return {**res, "plays": [{k: v for k, v in p.items() if k not in ("mini", "all_rounds")} for p in res["plays"]]}


@mcp.tool(annotations=READ)
@read_tool
def get_leaderboard(
    stat: Annotated[
        Literal[
            "sm_rating",
            "kpr",
            "dpr",
            "adr",
            "kast_pct",
            "headshot_pct",
            "opening_win_pct",
            "trade_kills_per_round",
            "deaths_traded_pct",
            "utility_damage_per_round",
            "flash_assists_per_round",
            "enemies_flashed_per_round",
            "duel_win_pct",
            "accurate_shot_pct",
        ]
        | None,
        Field(description="One stat for the whole board; omit for your players' places on every stat"),
    ] = None,
    preset: Annotated[
        str | None, Field(description="Benchmark preset, e.g. esea-main-na, tier1 (default: target division)")
    ] = None,
    map: MapArg = None,
    side: SideArg = None,
    min_rounds: Annotated[
        int | None, Field(description="Rank only players with at least this many rounds (default from config)", ge=1)
    ] = None,
) -> dict:
    """Leaderboard: my active players (on their own matches) ranked among every player of a benchmark preset's demos
    (e.g. ESEA Main, ESEA Advanced, tier 1) on one stat: rank of N, value, n and confidence, the top and bottom of the
    field and the median. Players under the minimum rounds are not ranked. Without a stat: my players' rank on each."""
    from stratmax.services.benchmarks import leaderboard

    return leaderboard(app(), stat, preset, _query(map, side), min_rounds)


@mcp.tool(annotations=READ)
@read_tool
def get_mistake_log(
    player: Annotated[str | None, Field(description="A player, or my team; omit for everyone")] = None,
    map: MapArg = None,
    match: MatchArg = None,
    type: Annotated[
        Literal["missed_jump", "peek_without_trade", "shot_while_moving", "late_to_position", "late_rotation"] | None,
        Field(description="Only this kind of moment"),
    ] = None,
    limit: Limit = 50,
) -> dict:
    """Flagged moments worth watching back: missed jumps, peeks without trade support, first shots while moving,
    late to position (CT), late rotations after a plant. Each has match, round, tick, explanation and the CS2
    console commands (export the match once with `stratmax mistakes export`). Moments to review, not verdicts."""
    from stratmax.services.mistakes import mistake_log

    return mistake_log(app(), player, _query(map, None, None, None, match, None), [type] if type else None, limit)


@mcp.tool(annotations=READ)
@read_tool
def get_want_list(
    preset: Annotated[str | None, Field(description="Preset id, e.g. tier1 (omit for all)")] = None,
) -> dict:
    """What each benchmark preset still needs: per target team and map how many maps are stored vs wanted, HLTV
    search links, and the pasted HLTV match pages still to download. StratMax never downloads from HLTV; the user
    downloads by hand and arriving demos are ticked off by the team names inside them."""
    from stratmax.services.wantlist import want_list

    return want_list(app(), preset)


@mcp.tool(annotations=WRITE)
@tool_call
def set_preset_targets(
    preset: Annotated[str, Field(description="Preset id, e.g. tier1")],
    teams: Annotated[list[str] | None, Field(description="Team names as they appear in demos")] = None,
    maps: Annotated[list[str] | None, Field(description="Maps, e.g. ['nuke', 'mirage']")] = None,
    per_team_per_map: Annotated[
        int | None, Field(ge=1, le=50, description="Recent maps to collect per team/map")
    ] = None,
    add: Annotated[bool, Field(description="Add to the current targets instead of replacing them")] = False,
) -> dict:
    """Set which teams and maps a benchmark preset collects. Only when the user asks."""
    from stratmax.services.wantlist import set_targets

    return set_targets(app(), preset, teams, maps, per_team_per_map, add)


@mcp.tool(annotations=WRITE)
@tool_call
def add_want_list_link(
    url: Annotated[str, Field(description="An HLTV match page the user pasted")],
    preset: Annotated[str, Field(description="Preset id")] = "tier1",
    map: MapArg = None,
) -> dict:
    """Put an HLTV match page the user gave on the download checklist. Never fetch the page."""
    from stratmax.services.wantlist import add_item

    return add_item(app(), preset, url, map)


@mcp.tool(annotations=WRITE)
@tool_call
def refresh_presets(preset: Annotated[str | None, Field(description="Only this preset")] = None) -> dict:
    """Benchmark data check per preset: new since the last refresh, ageing out soon, archived (stored but outside
    the rules), missing want-list maps, and matches needing a re-ingest. Nothing is deleted."""
    from stratmax.services.wantlist import refresh

    return refresh(app(), preset)


# --- team notes (private; only shareable notes are ever returned) ---------------------------------------------------

NoteCategory = Literal["vision", "mental", "role", "comms", "hardware", "other"]
NoteId = Annotated[str, Field(description="Note id, e.g. n_1a2b3c4d (from list_team_notes)")]
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)


@mcp.tool(annotations=WRITE)
@tool_call
def add_team_note(
    player: Annotated[str, Field(description="Roster player's name or steamid")],
    category: Annotated[NoteCategory, Field(description="vision/mental only for players on the roster")],
    text: Annotated[str, Field(description="The note, as the user said it (a coaching observation)")],
    fields: Annotated[
        dict[str, str] | None,
        Field(description="Optional structured details, e.g. {'colorblind_type': 'deuteranopia'} on a vision note"),
    ] = None,
    date: DateArg = None,
    share_with_ai: Annotated[bool, Field(description="false keeps it out of every AI answer")] = True,
    private: Annotated[bool, Field(description="true keeps it on this PC only")] = False,
) -> dict:
    """Save a team note about one of the user's players. Only when the user asks. Personal notes (vision, mental)
    only for roster players; prospects get gameplay notes; no notes about opponents."""
    from stratmax.services.notes import Notes

    n = Notes(app()).add(player, category, text, fields, _date(date), "owner (via AI)", share_with_ai, private)
    return {"saved": n["id"], "player": n["player"], "category": n["category"], "visible_to_ai": n["share_with_ai"]}


@mcp.tool(annotations=READ)
@read_tool
def list_team_notes(
    player: Annotated[str | None, Field(description="Only this player's notes (omit for all)")] = None,
    category: Annotated[NoteCategory | None, Field(description="Only this category")] = None,
) -> dict:
    """The user's shareable team notes (coaching observations, never diagnoses). Private notes are never shown;
    `hidden_notes` says how many exist."""
    from stratmax.services.notes import Notes

    return Notes(app()).list(player, category, via_ai=True)


@mcp.tool(annotations=WRITE)
@tool_call
def update_team_note(
    note_id: NoteId,
    text: Annotated[str | None, Field(description="New text (omit to keep)")] = None,
    category: Annotated[NoteCategory | None, Field(description="New category (omit to keep)")] = None,
    fields: Annotated[dict[str, str] | None, Field(description="Replaces all fields (omit to keep)")] = None,
    date: DateArg = None,
    share_with_ai: Annotated[bool | None, Field(description="false hides it from AI from now on")] = None,
    private: Annotated[bool | None, Field(description="true keeps it on this PC only")] = None,
) -> dict:
    """Change one of the user's shareable team notes. Only when the user asks."""
    from stratmax.services.notes import Notes

    n = Notes(app()).update(note_id, text, category, fields, _date(date), share_with_ai, private, via_ai=True)
    return {"updated": n["id"], "visible_to_ai": n["share_with_ai"], "note": n}


@mcp.tool(annotations=DESTRUCTIVE)
@tool_call
def delete_team_note(note_id: NoteId) -> dict:
    """Delete one of the user's shareable team notes. Only when the user asks for this exact note."""
    from stratmax.services.notes import Notes

    return Notes(app()).delete(note_id, via_ai=True)


# --- pressure and vision ---------------------------------------------------------------------------------------------


# --- prospects (Phase 7a) ------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
@tool_call
def add_prospect(
    player: Annotated[str, Field(description="Player name as in the demos, or steamid64")],
    reason: Annotated[str | None, Field(description="Gameplay reason only, never health or personal matters")] = None,
    role: Annotated[
        Literal["entry", "second", "support", "awp", "lurker", "anchor", "rotator", "igl"] | None,
        Field(description="Role considered"),
    ] = None,
    slot: Annotated[str | None, Field(description="Slot considered, e.g. B anchor on Inferno")] = None,
) -> dict:
    """Put a player on the user's watchlist (or update reason, role, slot). Only when the user asks."""
    from stratmax.services import prospects as P

    return P.add_prospect(app(), player, reason, role, slot, source="mcp")


@mcp.tool(annotations=WRITE)
@tool_call
def remove_prospect(player: Annotated[str, Field(description="Watched player's name or steamid")]) -> dict:
    """Take a player off the watchlist. Only when the user asks."""
    from stratmax.services import prospects as P

    return P.remove_prospect(app(), player)


@mcp.tool(annotations=READ)
@read_tool
def list_prospects() -> dict:
    """The user's watchlist: role and slot considered, and the stored matches each player appears in (with the user's
    team, against it, in benchmark demos, elsewhere) with rounds and confidence."""
    from stratmax.services import prospects as P

    return P.list_prospects(app())


ReplacingArg = Annotated[str | None, Field(description="Current player the prospect would replace")]


@mcp.tool(annotations=READ)
@read_tool
def get_fit_report(
    player: Annotated[str, Field(description="Watched player's name or steamid")],
    replacing: ReplacingArg = None,
    map: MapArg = None,
) -> dict:
    """How a watched player would fit the user's lineup: role, map pool, position overlap, tempo, utility, economy,
    pressure, consistency, level, replacement comparison, shared history, what demos can't show and a trial plan. Every
    part has n and confidence. There is no overall score: never invent one, and never call the prospect good or bad."""
    from stratmax.services import fit

    return fit.fit_report(app(), player, replacing, map)


@mcp.tool(annotations=READ)
@read_tool
def get_trial_report(
    player: Annotated[str, Field(description="Watched player's name or steamid")],
    replacing: ReplacingArg = None,
    map: MapArg = None,
) -> dict:
    """A watched player's trial matches: the team's results with them against the usual lineup on the same maps, the
    user's players with and without them, and what the fit report (without those matches) expected against what
    happened. Every part has n and confidence; differences are observations, never a verdict on the player."""
    from stratmax.services import trials

    return trials.trial_report(app(), player, replacing, map)


@mcp.tool(annotations=WRITE)
@tool_call
def evaluate_player(
    player: Annotated[str, Field(description="Watched player's name or steamid")],
    demos: Annotated[
        list[str] | None, Field(description="Local demo files, archives or folders to store first")
    ] = None,
    replacing: ReplacingArg = None,
    map: MapArg = None,
) -> dict:
    """Store demos of a watched player (tagged prospect), then return the fit report. Only with demos the user gives."""
    from stratmax.services import fit

    return fit.evaluate_player(app(), player, demos, replacing, map)


@mcp.tool(annotations=READ)
@read_tool
def get_shared_history(
    player: Annotated[str, Field(description="Prospect's name or steamid")], map: MapArg = None
) -> dict:
    """Rounds a prospect played on the same team as the user's current players: round wins, trades for each other,
    flash assists, team flashes and spacing, each with n and confidence. Says so when there are none."""
    from stratmax.services import prospects as P

    return P.shared_history(app(), player, map)


@mcp.tool(annotations=READ)
@read_tool
def get_pressure_report(
    player: Annotated[str, Field(description="A player's name or steamid, or 'my team' for every active player")],
    map: MapArg = None,
    side: SideArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """How a player plays under pressure compared with their other rounds: after 2 / 3+ lost rounds, on match
    point (ours/theirs), after a failed buy, in clutches, and fights after a teammate dies. Numbers with n and
    confidence plus plain observations; links a shareable mental note if one exists. Observed behaviour, not causes."""
    from stratmax.services.pressure import pressure_report

    return pressure_report(app(), player, _query(map, side, None, match_type, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_vision_check(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapRequired,
    side: SideArg = None,
    match_type: MatchTypeArg = None,
    zone: Annotated[
        str | None,
        Field(description="Only this zone (id or name, e.g. Outside Red), with every fight listed even if few"),
    ] = None,
) -> dict:
    """A player's fight win rate by zone, and at the owner-marked low-contrast spots vs elsewhere, with their
    shareable vision notes and how to word advice (no colour-dependent advice). Each zone lists its fights
    (`fights_in`: match, round, side, opponent, won/lost, seconds after freeze end) so you can say which rounds a
    number comes from and open them with get_round_timeline."""
    from stratmax.services.vision import vision_check

    return vision_check(app(), player, _query(map, side, None, match_type, None, None), zone)


# --- rounds (replay as data) ---------------------------------------------------------------------------------------

RoundArg = Annotated[int, Field(ge=1, le=60, description="Round number (1 = first round)")]


@mcp.tool(annotations=READ)
@read_tool
def get_round_timeline(
    match: Annotated[str, Field(description="Match id or its first characters")], round: RoundArg
) -> dict:
    """Everything that happened in one round, in order: grenades, kills (headshot, trade, through smoke,
    wallbang), bomb plant/defuse, with seconds after freeze end, the round clock, and the result."""
    from stratmax.services.replay import round_timeline

    return round_timeline(app(), match, round)


@mcp.tool(annotations=READ)
@read_tool
def get_round_snapshot(
    match: Annotated[str, Field(description="Match id or its first characters")],
    round: RoundArg,
    seconds_after_freeze_end: Annotated[float | None, Field(description="Moment in the round, e.g. 20")] = None,
    clock: Annotated[str | None, Field(description="Or the round clock as shown in game, e.g. '1:49'")] = None,
) -> dict:
    """Every player at one moment of a round, like a frame of an overhead replay: alive, health, armor, money,
    weapons, grenades, zone, position and view direction, plus the events so far."""
    from stratmax.services.replay import round_snapshot

    return round_snapshot(app(), match, round, seconds_after_freeze_end, clock)


# --- drawings and playlists (Phase 9d) ------------------------------------------------------------------------------

MistakeType = Literal["missed_jump", "peek_without_trade", "shot_while_moving", "late_to_position", "late_rotation"]


@mcp.tool(annotations=READ)
@read_tool
def get_round_drawings(
    match: Annotated[str, Field(description="Match id or its first characters")],
    round: RoundArg,
) -> dict:
    """The user's drawings on one round of the review page: lines, arrows, zones and labels in game coordinates, each
    with its time window (seconds after freeze end) and the zones its shapes start and end near. Coaching material the
    user drew to explain a play; read it together with get_round_timeline or get_round_snapshot."""
    from stratmax.services.coaching import drawings_for_ai

    return drawings_for_ai(app(), match, round)


@mcp.tool(annotations=READ)
@read_tool
def list_playlists() -> dict:
    """Saved playlists of rounds and moments for team review sessions: name, how many items, who made it (the user or
    the AI) and the filters it was made from."""
    from stratmax.services.coaching import list_playlists as lp

    return lp(app())


@mcp.tool(annotations=READ)
@read_tool
def get_playlist(name: Annotated[str, Field(description="Playlist name (or its number)")]) -> dict:
    """One playlist's items in play order: match, round, time window (seconds after freeze end), comment and whether
    the round has drawings. The user plays it on the review page (stratmax review serve)."""
    from stratmax.services.coaching import get_playlist as gp

    return gp(app(), name)


@mcp.tool(annotations=WRITE)
@tool_call
def create_playlist(
    name: Annotated[str, Field(description="A new, unused playlist name")],
    map: MapRequired,
    team: Annotated[
        str | None, Field(description="Whose rounds: my team (default) or a team name as in the demo")
    ] = None,
    player: Annotated[str | None, Field(description="Or one player's rounds (name or steamid)")] = None,
    side: SideArg = None,
    buy: Annotated[str | None, Field(description="The team's buy, e.g. full_buy, force, eco, pistol")] = None,
    their_buy: Annotated[str | None, Field(description="The opponent's buy")] = None,
    score: Annotated[
        Literal["any", "ahead", "behind", "tied", "match_point_ours", "match_point_theirs", "match_point"] | None,
        Field(description="Score situation before the round"),
    ] = None,
    opponent: Annotated[str | None, Field(description="Only rounds against this team (name as in the demo)")] = None,
    lineup: Annotated[list[str] | None, Field(description="Players who must all have played that round")] = None,
    scope: Annotated[
        str | None, Field(description="default (no benchmarks), all, my_team, benchmark:<preset>...")
    ] = None,
    match_type: MatchTypeArg = None,
    date_from: Annotated[str | None, Field(description="First match date, YYYY-MM-DD")] = None,
    date_to: Annotated[str | None, Field(description="Last match date, YYYY-MM-DD")] = None,
    mistake_types: Annotated[
        list[MistakeType] | None,
        Field(description="Only these flagged moments in those rounds (5 s before to 5 s after each)"),
    ] = None,
    description: Annotated[str | None, Field(description="What the review session is for")] = None,
    limit: Annotated[int, Field(description="At most this many items (1-200)", ge=1, le=200)] = 50,
) -> dict:
    """Make a playlist for a team review session from the same filters as the review page's round overlay, e.g. every
    Nuke CT full-buy round we lost when behind, or every peek without trade of a player on Nuke. Marked as made by the
    AI. Only when the user asks for a playlist."""
    from stratmax.services.coaching import create_playlist as cp
    from stratmax.services.mapviews import MapFilters

    params = {
        "map": map,
        "team": team,
        "player": player,
        "side": side,
        "buy": buy,
        "their_buy": their_buy,
        "score": score,
        "opponent": opponent,
        "lineup": ",".join(lineup or []),
        "scope": scope,
        "match_type": match_type,
        "from": date_from,
        "to": date_to,
    }
    filters = MapFilters.from_params({k: v for k, v in params.items() if v})
    return cp(app(), name, description, "ai", filters, list(mistake_types or []) or None, limit)


@mcp.tool(annotations=WRITE)
@tool_call
def add_to_playlist(
    name: Annotated[str, Field(description="Playlist name")],
    match: Annotated[str, Field(description="Match id or its first characters")],
    round: RoundArg,
    from_seconds: Annotated[
        float | None, Field(description="Start, seconds after freeze end (omit = whole round)")
    ] = None,
    to_seconds: Annotated[float | None, Field(description="End, seconds after freeze end")] = None,
    comment: Annotated[str | None, Field(description="What to look at")] = None,
) -> dict:
    """Add a round, or a stretch of it, to a playlist. Only when the user asks."""
    from stratmax.services.coaching import add_to_playlist as ap
    from stratmax.services.coaching import seconds_to_ticks
    from stratmax.services.core import resolve_match_id

    mid = resolve_match_id(app(), match)
    ft, tt = seconds_to_ticks(app(), mid, round, from_seconds, to_seconds)
    return ap(app(), name, mid, round, ft, tt, comment)


# --- playbook (Phase 9e) -------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
@read_tool
def list_plays(map: MapArg = None, side: SideArg = None) -> dict:
    """The user's playbook: known setups and plays per map and side (slots, grenades, target site). Private plays are
    never shown."""
    from stratmax.services.playbook import list_plays as lp

    return lp(app(), map, side)


@mcp.tool(annotations=READ)
@read_tool
def get_play(
    play: Annotated[str, Field(description="Play name or id")],
    map: MapArg = None,
) -> dict:
    """One play in full: each slot's position at its times (seconds after freeze end, game coordinates), the grenades
    with landing spot and time window, target site, tolerances, threshold and example rounds."""
    from stratmax.analytics.playbook import to_dict
    from stratmax.services.playbook import find_play

    p = find_play(app(), play, map)
    if p.private:
        raise AnalysisError(f"{p.name!r} is marked private, so it is not shared with an AI client")
    return to_dict(p)


@mcp.tool(annotations=READ)
@read_tool
def recognise_plays(
    team: Annotated[str, Field(description="my team, or a team name as in the demo")],
    map: MapRequired,
    side: SideArg = None,
    match: MatchArg = None,
    scope: Annotated[str | None, Field(description="default (no benchmarks), all, benchmark:<preset>...")] = None,
) -> dict:
    """Which of the team's plays each round was: the best-matching play when its score reaches the play's threshold,
    otherwise 'no known play', with the parts that agreed (positions, grenades, site) and who filled each slot."""
    from stratmax.services.playbook import recognise

    return recognise(app(), team, map, side, match, scope, include_private=False)


@mcp.tool(annotations=READ)
@read_tool
def get_play_report(
    play: Annotated[str, Field(description="Play name or id")],
    team: Annotated[str | None, Field(description="Whose rounds (default: the play's team)")] = None,
    map: MapArg = None,
) -> dict:
    """How often a play was run, its round win rate and how often it reached its site (each with n and confidence),
    by buy, and how well it was executed: per slot how often the player was in place, per grenade how often it
    landed. Observations, not proof that a play wins or loses."""
    from stratmax.services.playbook import play_report

    return play_report(app(), play, team, map, include_private=False)


@mcp.tool(annotations=WRITE)
@tool_call
def create_play_from_round(
    match: Annotated[str, Field(description="Match id or its first characters")],
    round: RoundArg,
    name: Annotated[str, Field(description="Name of the new play, e.g. B split")],
    team: Annotated[str | None, Field(description="Whose play: my team (default) or a team name")] = None,
    times: Annotated[
        list[float] | None, Field(description="Seconds after freeze end to take positions at (default 10, 20, 30)")
    ] = None,
    notes: Annotated[str | None, Field(description="What the play is for")] = None,
) -> dict:
    """Save a real round as a new play: the team's positions at the given times, its smokes and molotovs, and the
    planted site. Only when the user asks for it."""
    from stratmax.services.playbook import create_from_round

    return create_from_round(app(), match, round, name, team or "my team", times, None, notes)


# --- reference -----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
@read_tool
def list_zones(map: MapRequired) -> dict:
    """The named zones of a map (ids and names), to use in get_timings or to read profiles."""
    from stratmax.maps.zones import load_zone_map
    from stratmax.queries.load import norm_map

    m = norm_map(map)
    zm = load_zone_map(app().settings.mapdata_dir, m)
    if not zm.has_file:
        return {"map": m, "zone_file": None, "note": "no zone file yet: the game's own place names are used as zones"}
    zones = {spec["zone"]: spec.get("name", spec["zone"]) for spec in zm.places.values()}
    zones.update({p.zone: p.name for p in zm.polygons})
    return {
        "map": m,
        "zone_file": f"mapdata/{m}/zones@{zm.version}.yaml",
        "zones": [{"zone": k, "name": v} for k, v in sorted(zones.items(), key=lambda kv: kv[1])],
    }


@mcp.tool(annotations=READ)
@read_tool
def get_economy_report(
    team: Annotated[str, Field(description="Team name as shown in the demos, or my team for the user's team")],
    map: MapArg = None,
    side: SideArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """A team's economy: rounds and win rate per buy type (pistol, bonus, full_eco, semi_eco, force, half_buy,
    full_buy) and per matchup ("force vs full_buy"), how save/buy decisions turned out (with the other choice
    simulated one round ahead), failed buys, saves vs retakes after a plant and how many money checks passed."""
    from stratmax.services.economy import economy_report

    return economy_report(app(), team, _query(map, side, None, match_type, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_buy_effectiveness(
    player: Annotated[str, Field(description="Any name the player used, or their steamid")],
    map: MapArg = None,
    side: SideArg = None,
    round_type: RoundTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """What a player's loadouts returned, split into low economy (pistol, bonus, ecos, force, half-buy) and high
    economy (full buy): per loadout (primary + armor) and per weapon the kills and damage per round, opening duels,
    survival, weapons saved, utility damage, flash assists, damage per $1,000 spent and round win %, with the best
    and worst loadouts (enough rounds only)."""
    from stratmax.services.economy import buy_effectiveness

    return buy_effectiveness(app(), player, _query(map, side, round_type, None, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def evaluate_buy_decision(
    team: Annotated[str, Field(description="Team name as shown in the demos, or my team for the user's team")],
    money_per_player: Annotated[int, Field(description="Average money per player at the start of the round", ge=0)],
    map: MapArg = None,
    loss_level: Annotated[
        int | None, Field(description="Loss-bonus level 1-5 the team would get for losing this round", ge=1, le=5)
    ] = None,
    score: Annotated[
        Literal["ahead", "behind", "close"] | None, Field(description="ahead/behind = 3+ rounds; close otherwise")
    ] = None,
    after_pistol_loss: Annotated[bool, Field(description="True for the round right after a lost pistol round")] = False,
    scope: ScopeArg = None,
) -> dict:
    """How similar past save/buy decisions turned out, for this team and for every team in scope: wins per choice
    against each opponent buy, the next round's buy and money, damage to the opponent's economy; plus next round's
    money after saving or forcing. Past observations with sample sizes, not a recommendation."""
    from stratmax.services.economy import evaluate_buy_decision as run

    return run(app(), team, map, money_per_player, loss_level, score, after_pistol_loss, scope or "default")


@mcp.tool(annotations=READ)
@read_tool
def get_team_economy_habits(
    team: Annotated[str, Field(description="Team name as shown in the demos, or my team for the user's team")],
    map: MapArg = None,
    side: SideArg = None,
    match_type: MatchTypeArg = None,
    scope: ScopeArg = None,
) -> dict:
    """A team's economy habits: force vs save rate per money level, favourite force buys, save quality (money kept
    in ecos, gear kept in lost buys), drops (who buys for whom) and what they do after winning or losing a pistol
    round. Also useful for scouting an opponent."""
    from stratmax.services.economy import team_economy_habits

    return team_economy_habits(app(), team, _query(map, side, None, match_type, None, scope))


@mcp.tool(annotations=READ)
@read_tool
def get_glossary(
    term: Annotated[str | None, Field(description="A word to look up, e.g. kast; omit for all")] = None,
) -> dict:
    """Definitions of every metric, buy type, zone term, sample size and confidence level."""
    res = lookup(term)
    if not res:
        raise ToolError(f"nothing in the glossary matches {term!r}")
    return res


@mcp.resource("stratmax://glossary", mime_type="application/json")
def glossary_resource() -> dict:
    """The StratMax glossary: what every metric, buy type, zone, sample size and confidence level means."""
    return glossary()


def _setup_logging() -> None:
    root = logging.getLogger("stratmax")
    root.setLevel(logging.INFO)
    err = logging.StreamHandler(sys.stderr)
    err.setLevel(logging.WARNING)
    root.addHandler(err)
    try:
        folder = load_settings().data_dir / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(folder / "mcp.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(fh)
    except (ConfigError, OSError) as exc:
        print(f"StratMax MCP: file logging unavailable ({exc})", file=sys.stderr)


def main() -> None:
    """Entry point `stratmax-mcp`: serve over stdio for Claude Code / Claude Desktop."""
    _setup_logging()
    mcp.run()


if __name__ == "__main__":
    main()
