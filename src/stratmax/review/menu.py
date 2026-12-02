"""The app's menu (Phase 12b, D-111): the console menu's five categories and options, as pages.

Each option names the StratMax tool(s) that answer it - the same tools Claude uses over MCP, with the same arguments,
descriptions and privacy pass - or a page of the review server. The page builds its form from the tool's own argument
list, so a new argument shows up in the app without changes here. `fixed` arguments are set by the option and hidden.
Options marked `soon` are on the console menu but not on a page yet; the page says how to reach them meanwhile.
"""

from __future__ import annotations

from typing import Any

from stratmax.settings.team import STATUSES

SECTIONS: list[dict[str, Any]] = [
    {
        "id": "demos",
        "title": "Demos and inbox",
        "options": [
            {"id": "add", "label": "Add a demo, archive or folder", "tools": ["ingest_demo"]},
            {"id": "inbox_once", "label": "Take new downloads from the inbox folder (once)", "tools": ["ingest_inbox"]},
            {
                "id": "inbox",
                "label": "Inbox folders (your team, benchmark folders)",
                "tools": ["@inbox_folders", "@change_inbox"],
            },
            {
                "id": "watch",
                "label": "Keep watching the inbox folder while StratMax is open",
                "tools": ["@watch_status", "@watch_start", "@watch_stop"],
            },
            {"id": "list", "label": "List stored matches", "tools": ["list_demos"]},
            {"id": "match", "label": "Show one match", "tools": ["get_match"]},
            {
                "id": "types",
                "label": "Set match types (official, scrim, pug, practice, trial)",
                "tools": ["set_match_type"],
            },
            {
                "id": "wantlist",
                "label": "Want-list: benchmark demos to download by hand",
                "tools": ["get_want_list", "add_want_list_link", "set_preset_targets"],
            },
            {
                "id": "refresh",
                "label": "Refresh: benchmark data new, ageing out, archived, missing",
                "tools": ["refresh_presets"],
            },
            {"id": "tag", "label": "Tag matches: benchmark preset, opponent, prospect, trial", "tools": ["tag_match"]},
        ],
    },
    {
        "id": "players",
        "title": "Players",
        "options": [
            {"id": "list", "label": "List players", "tools": ["list_players"]},
            {"id": "stats", "label": "Player stats", "tools": ["get_player_stats"]},
            {
                "id": "profile",
                "label": "Player profile (positions, utility, timings)",
                "tools": ["get_player_profile", "get_timings"],
            },
            {"id": "compare", "label": "Compare two players", "tools": ["compare"]},
            {
                "id": "pressure",
                "label": "Pressure report (after lost rounds, match point, failed buys, clutches)",
                "tools": ["get_pressure_report"],
            },
            {
                "id": "vision",
                "label": "Vision check (fights by area, low-contrast spots)",
                "tools": ["get_vision_check"],
            },
            {
                "id": "positioning",
                "label": "Positioning: duels by area, best and worst spots",
                "tools": ["get_positioning_report"],
            },
            {"id": "zone", "label": "Every duel in one area (player or team)", "tools": ["get_zone_performance"]},
            {
                "id": "movement",
                "label": "Movement (time to position, counter-strafing, peeks, sound, routes)",
                "tools": ["get_movement_grades"],
            },
            {"id": "jumps", "label": "Jump stats at the known jump spots", "tools": ["get_jump_stats"]},
            {"id": "mistakes", "label": "Mistake log (moments to watch back)", "tools": ["get_mistake_log"]},
            {"id": "tier", "label": "Grades against the divisions and tier 1", "tools": ["compare_to_tier"]},
            {"id": "gaps", "label": "Gap report: furthest behind the target division", "tools": ["get_gap_report"]},
            {"id": "buys", "label": "Player buys: which loadouts pay off", "tools": ["get_buy_effectiveness"]},
            {
                "id": "watchlist",
                "label": "Watchlist: players you are considering",
                "tools": ["list_prospects", "add_prospect", "remove_prospect"],
            },
            {
                "id": "shared",
                "label": "Shared history: how a player and your players played together",
                "tools": ["get_shared_history"],
            },
            {
                "id": "fit",
                "label": "Fit report: how a watched player would fit your lineup",
                "tools": ["get_fit_report"],
            },
            {
                "id": "trial",
                "label": "Trial report: trial matches against your usual lineup",
                "tools": ["get_trial_report"],
            },
        ],
    },
    {
        "id": "teams",
        "title": "Teams",
        "options": [
            {"id": "myteam", "label": "My team's matches and roster", "tools": ["list_my_matches", "get_roster"]},
            {
                "id": "profile",
                "label": "Team profile (your team or another team)",
                "tools": ["get_team_profile", "compare_lineups"],
            },
            {
                "id": "habits",
                "label": "Team habits (setups, stacks, site split, executes, retakes)",
                "tools": ["get_team_habits"],
            },
            {
                "id": "notes",
                "label": "Team notes (view, add, edit, delete)",
                "tools": ["@notes_list", "@notes_add", "@notes_update", "@notes_delete"],
                "hint": "Coaching observations, never medical or psychological diagnoses. Private notes show only "
                "when you tick 'show private'; they stay on this computer and are never sent to an AI client.",
            },
            {
                "id": "roster",
                "label": "Roster: see it, add players, record a change",
                "tools": ["get_roster", "@roster_add_many", "set_roster_entry"],
                "hint": "Add players by Steam id (17 digits, 7656...) or by a name StratMax has seen in a demo. A "
                "Steam id can be followed by a name to show until the player turns up in a demo.",
            },
            {
                "id": "pressure",
                "label": "Pressure report for the whole team",
                "tools": ["get_pressure_report"],
                "fixed": {"player": "my team"},
            },
            {
                "id": "economy",
                "label": "Economy report: buy types, decisions, failed buys",
                "tools": ["get_economy_report", "evaluate_buy_decision"],
            },
            {
                "id": "econhabits",
                "label": "Economy habits (your team or an opponent)",
                "tools": ["get_team_economy_habits"],
            },
        ],
    },
    {
        "id": "rounds",
        "title": "Rounds and maps",
        "options": [
            {"id": "replay", "label": "Round replay (2D, drawings, playlists, clips)", "page": "/replay"},
            {"id": "maps", "label": "Heatmaps and round overlay", "page": "/maps"},
            {
                "id": "search",
                "label": "Situation search: find rounds that looked like a sketch",
                "page": "/maps?mode=search",
            },
            {
                "id": "playbook",
                "label": "Strat board: draw plays, find them in your rounds",
                "page": "/playbook",
                "tools": ["list_plays", "recognise_plays", "get_play_report"],
            },
            {"id": "editor", "label": "Map editor (zones, jump spots, low-contrast spots)", "page": "/editor"},
            {
                "id": "round",
                "label": "Look at a round (what happened, and where everyone was)",
                "tools": ["get_round_timeline", "get_round_snapshot"],
            },
            {"id": "playlists", "label": "Playlists", "tools": ["list_playlists", "get_playlist"]},
            {"id": "zones", "label": "A map's named areas", "tools": ["list_zones"]},
            {
                "id": "export",
                "label": "Watch a match's flagged moments in CS2",
                "tools": ["@export_cs2"],
            },
        ],
    },
    {
        "id": "setup",
        "title": "Setup and help",
        "options": [
            {
                "id": "team",
                "label": "Your team: name, region, divisions, map pool and its order",
                "tools": ["@team_settings", "@save_team_settings"],
            },
            {"id": "doctor", "label": "Check the setup", "tools": ["@setup_check"]},
            {"id": "glossary", "label": "What does a number mean? (glossary)", "tools": ["get_glossary"]},
            {
                "id": "presets",
                "label": "Benchmark presets: divisions, your own presets, scouting teams, want list",
                "tools": ["@presets_overview", "@preset_save", "get_preset_status", "set_preset_targets"],
                "hint": "A preset is a set of benchmark demos (a division of your region, or tier 1). Your team's "
                "divisions are picked from these. Scouting teams are the teams of a preset whose full habit and "
                "scouting views StratMax may build; the want list is which teams and maps you still want demos of.",
            },
            {
                "id": "connect",
                "label": "Connect StratMax to Claude",
                "tools": ["@claude_connection", "@connect_claude_code"],
            },
            {
                "id": "recheck",
                "label": "Check every match's money against the economy rules",
                "tools": ["@money_recheck"],
            },
            {
                "id": "faceit",
                "label": "FACEIT key and connection",
                "tools": ["@faceit_status", "@faceit_key"],
                "hint": "Your FACEIT server-side API key (developers.faceit.com, App Studio). It is saved in the "
                ".env file of your StratMax folder only: never shown again, never logged, never sent to an AI.",
            },
        ],
    },
]


def _schema(props: dict[str, dict] | None = None, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": props or {}, "required": list(required)}


_S = {"type": "string"}
_B = {"type": "boolean"}
_LIST = {"type": "array", "items": {"type": "string"}}
_CATS = {"type": "string", "enum": ["vision", "mental", "role", "comms", "hardware", "other"]}

# Screens the app answers itself (services/app_actions.py), not MCP tools: description, arguments, read-only.
# `prefill` names a read tool whose answer fills the form first (the current settings).
LOCAL_TOOLS: dict[str, dict] = {
    "@inbox_folders": {
        "description": "The inbox folders, whether each exists and how many demo files wait in it.",
        "schema": _schema(),
        "read_only": True,
    },
    "@change_inbox": {
        "description": "Set (replace), add or remove an inbox folder in config/settings.yaml.",
        "schema": _schema(
            {
                "path": {**_S, "description": "A folder, e.g. C:\\Users\\you\\Downloads\\cs2-demos"},
                "mode": {"type": "string", "enum": ["add", "set", "remove"]},
                "create": {**_B, "description": "Make the folder if it does not exist"},
            },
            ("path",),
        ),
        "read_only": False,
    },
    "@watch_status": {
        "description": "Whether StratMax is watching the inbox right now, and what it imported.",
        "schema": _schema(),
        "read_only": True,
    },
    "@watch_start": {
        "description": "Start watching the inbox folders: new downloads are imported as soon as they "
        "finish, until StratMax stops.",
        "schema": _schema(),
        "read_only": False,
    },
    "@watch_stop": {"description": "Stop watching the inbox.", "schema": _schema(), "read_only": False},
    "@team_settings": {
        "description": "Your team as StratMax knows it (config/my_team.yaml).",
        "schema": _schema(),
        "read_only": True,
    },
    "@save_team_settings": {
        "description": "Change your team's name, other names it appears under, region, current and target division, "
        "the map pool in your order of preference, and how many roster players make a side your team. Only those "
        "lines of my_team.yaml change; its comments stay.",
        "schema": _schema(
            {
                "name": _S,
                "aliases": {**_LIST, "description": "Other names your team appears under in demos"},
                "region": _S,
                "current_division": _S,
                "target_division": _S,
                "map_pool": {**_LIST, "description": "Maps in your order of preference, e.g. nuke, anubis, ancient"},
                "min_roster_players": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5,
                    "description": "Roster players needed on a side to count it as your team",
                },
            }
        ),
        "read_only": False,
        "prefill": "@team_settings",
    },
    "@roster_add_many": {
        "description": "Add several players to the roster at once: one per line, a Steam id or a name seen in a "
        "demo, then optionally the status, the role and (for a Steam id) the name to show, separated by commas. "
        "Example: 76561190001000107, active, igl, Alpha",
        "schema": _schema(
            {
                "players": {**_S, "description": "One player per line"},
                "status": {**_S, "enum": list(STATUSES), "description": "Status for lines that give none"},
            },
            ("players",),
        ),
        "read_only": False,
    },
    "@presets_overview": {
        "description": "Every benchmark preset: tier, division, region, its teams and scouting teams.",
        "schema": _schema(),
        "read_only": True,
    },
    "@preset_save": {
        "description": "Make your own benchmark preset (for example your region's divisions), or change an existing "
        "one's name, division, region, teams or scouting teams. Leave a field empty to keep it.",
        "schema": _schema(
            {
                "id": {**_S, "description": "Lower-case id, e.g. esea-main-eu (an existing id changes that preset)"},
                "name": {**_S, "description": "e.g. ESEA Main EU"},
                "tier": {**_S, "enum": ["division", "tier1"]},
                "division": {**_S, "description": "e.g. ESEA Main"},
                "region": {**_S, "description": "e.g. EU, NA, SA, OCE, Asia"},
                "teams": {**_LIST, "description": "Teams to include; empty = all teams"},
                "scouting": {**_LIST, "description": "Teams whose full habit and scouting views may be built"},
            },
            ("id",),
        ),
        "read_only": False,
    },
    "@faceit_key": {
        "description": "Save your FACEIT API key in the .env file of your StratMax folder.",
        "schema": _schema({"key": {**_S, "description": "The server-side API key"}}, ("key",)),
        "read_only": False,
    },
    "@setup_check": {
        "description": "Check the setup: config, database, stored matches, archive tool, inbox "
        "folders, data folder, map files.",
        "schema": _schema(),
        "read_only": True,
    },
    "@claude_connection": {
        "description": "How Claude Code and Claude Desktop start StratMax's AI connection.",
        "schema": _schema(),
        "read_only": True,
    },
    "@connect_claude_code": {
        "description": "Add StratMax to Claude Code's tools for your Windows user.",
        "schema": _schema(),
        "read_only": False,
    },
    "@money_recheck": {
        "description": "Check every money change of stored matches against the economy rules "
        "(no re-reading of demos; stores the check results).",
        "schema": _schema({"matches": {**_LIST, "description": "Match ids; empty = every match"}}),
        "read_only": False,
    },
    "@faceit_status": {
        "description": "Is a FACEIT key set, and how many stored demos carry a FACEIT match id.",
        "schema": _schema(),
        "read_only": True,
    },
    "@export_cs2": {
        "description": "Copy a match into CS2's folder and write the console commands (sm1, sm2, ...) "
        "that jump to its flagged moments.",
        "schema": _schema({"match": _S}, ("match",)),
        "read_only": False,
    },
    "@notes_list": {
        "description": "Your team notes. Private and not-shared notes only when 'show private' is ticked.",
        "schema": _schema({"player": _S, "category": _CATS, "show_private": _B}),
        "read_only": True,
    },
    "@notes_add": {
        "description": "Add a team note (vision and mental notes only for players on your roster).",
        "schema": _schema(
            {
                "player": _S,
                "category": _CATS,
                "text": {**_S, "description": "A coaching observation"},
                "date": {**_S, "description": "YYYY-MM-DD, default today"},
                "private": {**_B, "description": "Private: never shown to an AI client"},
                "keep_from_ai": {**_B, "description": "Not private, but not shared with AI"},
            },
            ("player", "category", "text"),
        ),
        "read_only": False,
    },
    "@notes_update": {
        "description": "Change a note (its id is in the list).",
        "schema": _schema(
            {"note_id": _S, "text": _S, "category": _CATS, "private": _B, "keep_from_ai": _B}, ("note_id",)
        ),
        "read_only": False,
    },
    "@notes_delete": {
        "description": "Delete a note (its id is in the list).",
        "schema": _schema({"note_id": _S}, ("note_id",)),
        "read_only": False,
    },
}


def all_tools() -> set[str]:
    return {t for s in SECTIONS for o in s["options"] for t in o.get("tools", [])}


__all__ = ["LOCAL_TOOLS", "SECTIONS", "all_tools"]
