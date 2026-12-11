"""The app's menu (Phase 12b, D-111; regrouped in Phase 13, D-120; top tabs in D-153): sections and their options.

Since D-153 each section is a tab across the top of every page and its options are the sub-tabs under it (with an
`icon` name from static/icons.js). `hidden` options are not sub-tabs any more (a page's cards do the same job) but
still open from old links and the Overview's alerts.

Each option names the StratMax tool(s) that answer it - the same tools Claude uses over MCP, with the same arguments,
descriptions and privacy pass - or a page of the review server. The page builds its form from the tool's own argument
list, so a new argument shows up in the app without changes here. `fixed` arguments are set by the option and hidden.
`page` opens a page of its own (the option's tools are those the page may call); `cards` shows a page's own cards;
`about` is a longer line under the sub-tab's title.
"""

from __future__ import annotations

from typing import Any

from stratmax.settings.team import STATUSES

SECTIONS: list[dict[str, Any]] = [
    {
        "id": "demos",
        "title": "Demos",
        "icon": "demos",
        "options": [
            {"id": "library", "label": "Library", "page": "/demos", "icon": "library"},
            {
                "id": "match",
                "label": "Match report",
                "icon": "report",
                "cards": "match_report",
                "about": "Score flow, swing rounds, players, economy, flagged moments, plays",
            },
            {"id": "replay", "label": "Replay", "page": "/replay", "icon": "replay"},
            # Not sub-tabs since D-153: the Library's cards and the replay do these. Kept so old links still open.
            {"id": "add", "label": "Add a demo, archive or folder", "tools": ["ingest_demo"], "hidden": True},
            {
                "id": "inbox_once",
                "label": "Take new downloads from the inbox folder (once)",
                "tools": ["ingest_inbox"],
                "hidden": True,
            },
            {"id": "list", "label": "List stored matches", "tools": ["list_demos"], "hidden": True},
            {
                "id": "types",
                "label": "Set match types (official, scrim, pug, practice, trial)",
                "tools": ["set_match_type"],
                "hidden": True,
            },
            {
                "id": "tag",
                "label": "Tag matches: benchmark preset, opponent, prospect, trial",
                "tools": ["tag_match"],
                "hidden": True,
            },
            {
                "id": "round",
                "label": "Look at a round (what happened, and where everyone was)",
                "tools": ["get_round_timeline", "get_round_snapshot"],
                "hidden": True,
            },
            {"id": "playlists", "label": "Playlists", "tools": ["list_playlists", "get_playlist"], "hidden": True},
            {
                "id": "export",
                "label": "Watch a match's flagged moments in CS2",
                "tools": ["@export_cs2"],
                "hidden": True,
            },
            {
                "id": "missing",
                "label": "Missing demos: your FACEIT league matches without a stored demo",
                "tools": ["@faceit_missing"],
                "hidden": True,
                "hint": "From FACEIT (needs your FACEIT key). Open a match room, download its demo there, put it in"
                " your inbox folder, then take new downloads and run Settings > Connections > FACEIT sync. The first"
                " look takes 10 to 20 seconds.",
            },
        ],
    },
    {
        "id": "teams",
        "title": "My Team",
        "icon": "myteam",
        "page": "/team",
        "options": [
            {"id": "myteam_page", "label": "Dashboard", "page": "/team", "icon": "dashboard"},
            {
                "id": "roster",
                "label": "Roster & notes",
                "icon": "roster",
                "tools": [
                    "get_roster",
                    "@roster_add_many",
                    "set_roster_entry",
                    "@notes_list",
                    "@notes_add",
                    "@notes_update",
                    "@notes_delete",
                ],
                "tab_labels": {
                    "get_roster": "Roster",
                    "@roster_add_many": "Add players",
                    "set_roster_entry": "Record a change",
                    "@notes_list": "Notes",
                    "@notes_add": "Add a note",
                    "@notes_update": "Edit a note",
                    "@notes_delete": "Delete a note",
                },
                "hint": "Add players by Steam id (17 digits, 7656...) or by a name StratMax has seen in a demo. A "
                "Steam id can be followed by a name to show until the player turns up in a demo. Notes are coaching "
                "observations, never medical or psychological diagnoses. Private notes show only when you tick "
                "'show private'; they stay on this computer and are never sent to an AI client.",
            },
            {
                "id": "economy",
                "label": "Economy",
                "icon": "economy",
                "tools": ["get_economy_report", "evaluate_buy_decision"],
                "about": "Buy types, decisions, failed buys",
            },
            {
                "id": "pressure",
                "label": "Pressure",
                "icon": "pressure",
                "tools": ["get_pressure_report"],
                "fixed": {"player": "my team"},
                "about": "After lost rounds, match point, failed buys, clutches: the whole team",
            },
            {
                "id": "profile",
                "label": "Team profile",
                "icon": "profile",
                "tools": ["get_team_profile", "compare_lineups"],
            },
            {
                "id": "myteam",
                "label": "My team's matches and roster",
                "tools": ["list_my_matches", "get_roster"],
                "hidden": True,
            },
        ],
    },
    {
        "id": "players",
        "title": "Players",
        "icon": "players",
        "options": [
            {
                "id": "stats",
                "label": "Stats & profile",
                "icon": "stats",
                "tools": ["get_player_stats", "get_player_profile", "get_timings"],
                "tab_labels": {
                    "get_player_stats": "Stats",
                    "get_player_profile": "Profile",
                    "get_timings": "Timings",
                },
            },
            {
                "id": "tier",
                "label": "Grades",
                "icon": "grades",
                "tools": ["compare_to_tier", "get_leaderboard", "get_gap_report"],
                "tab_labels": {
                    "compare_to_tier": "Grades",
                    "get_leaderboard": "Leaderboard",
                    "get_gap_report": "Gap report",
                },
                "about": "Against the divisions and tier 1, leaderboards, gap report",
            },
            {
                "id": "skills",
                "label": "Skills",
                "icon": "skills",
                "tools": [
                    "get_positioning_report",
                    "get_vision_check",
                    "get_zone_performance",
                    "get_movement_grades",
                    "get_jump_stats",
                ],
                "tab_labels": {
                    "get_positioning_report": "Positioning",
                    "get_vision_check": "Vision",
                    "get_zone_performance": "One area",
                    "get_movement_grades": "Movement",
                    "get_jump_stats": "Jumps",
                },
            },
            {"id": "compare", "label": "Compare", "icon": "compare", "tools": ["compare"]},
            {
                "id": "pressure",
                "label": "Pressure",
                "icon": "pressure",
                "tools": ["get_pressure_report"],
                "about": "After lost rounds, match point, failed buys, clutches",
            },
            {"id": "mistakes", "label": "Mistakes", "icon": "mistakes", "tools": ["get_mistake_log"]},
            {"id": "buys", "label": "Buys", "icon": "buys", "tools": ["get_buy_effectiveness"]},
            {
                "id": "watchlist",
                "label": "Recruiting",
                "icon": "recruit",
                "tools": [
                    "list_prospects",
                    "add_prospect",
                    "remove_prospect",
                    "get_shared_history",
                    "get_fit_report",
                    "get_trial_report",
                ],
                "tab_labels": {
                    "list_prospects": "Watchlist",
                    "add_prospect": "Add",
                    "remove_prospect": "Remove",
                    "get_shared_history": "Shared history",
                    "get_fit_report": "Fit report",
                    "get_trial_report": "Trial report",
                },
            },
            {"id": "list", "label": "List players", "tools": ["list_players"], "hidden": True},
        ],
    },
    {
        "id": "opponents",
        "title": "Opponents",
        "icon": "opponents",
        "page": "/ops",
        "options": [
            {"id": "ops_page", "label": "Teams & scouting", "page": "/ops", "icon": "teams"},
            {
                "id": "habits",
                "label": "Habits",
                "icon": "habits",
                "tools": ["get_team_habits"],
                "about": "Team habits (an opponent, or your team)",
            },
            {
                "id": "econhabits",
                "label": "Economy habits",
                "icon": "economy",
                "tools": ["get_team_economy_habits"],
            },
        ],
    },
    {
        "id": "map",
        "title": "Maps",
        "icon": "maps",
        "page": "/maps",
        "options": [
            {"id": "maps", "label": "Heatmaps", "page": "/maps", "icon": "heatmap"},
            {"id": "search", "label": "Situation search", "page": "/maps?mode=search", "icon": "search"},
            {
                "id": "playbook",
                "label": "Strat board",
                "page": "/playbook",
                "icon": "board",
                "tools": ["list_plays", "recognise_plays", "get_play_report"],
            },
            {"id": "editor", "label": "Map editor", "page": "/editor", "icon": "editor"},
            {"id": "zones", "label": "A map's named areas", "tools": ["list_zones"], "hidden": True},
        ],
    },
    {
        "id": "benchmarks",
        "title": "Benchmarks",
        "icon": "benchmarks",
        "options": [
            {"id": "steps", "label": "Setup steps", "page": "/benchmarks", "icon": "steps"},
            {"id": "divisions", "label": "FACEIT divisions", "icon": "divisions", "cards": "faceit_div"},
            {
                "id": "presets",
                "label": "Benchmark presets: divisions, your own presets, scouting teams, want list",
                "tools": ["@presets_overview", "@preset_save", "get_preset_status", "set_preset_targets"],
                "hidden": True,
                "hint": "A preset is a set of benchmark demos (a division of your region, or tier 1). Your team's "
                "divisions are picked from these. Scouting teams are the teams of a preset whose full habit "
                "and scouting views StratMax may build; the want list is which teams and maps you still "
                "want demos of.",
            },
            {
                "id": "wantlist",
                "label": "Want-list: benchmark demos to download by hand",
                "tools": ["get_want_list", "add_want_list_link", "set_preset_targets"],
                "hidden": True,
            },
            {
                "id": "refresh",
                "label": "Refresh: benchmark data new, ageing out, archived, missing",
                "tools": ["refresh_presets"],
                "hidden": True,
            },
        ],
    },
    {
        "id": "setup",
        "title": "Settings",
        "icon": "settings",
        "options": [
            {
                "id": "team",
                "label": "Your team",
                "icon": "myteam",
                "tools": ["@team_settings", "@save_team_settings"],
                "about": "Name, region, divisions, map pool and its order",
            },
            {
                "id": "connections",
                "label": "Connections",
                "page": "/connections",
                "icon": "connections",
                "tools": ["@connections", "@connection_key", "@connection_check"],
            },
            {
                "id": "inbox",
                "label": "Inbox",
                "icon": "inbox",
                "tools": ["@inbox_folders", "@change_inbox", "@watch_status", "@watch_start", "@watch_stop"],
                "tab_labels": {
                    "@inbox_folders": "Inbox folders",
                    "@change_inbox": "Change a folder",
                    "@watch_status": "Keep watching",
                    "@watch_start": "Start watching",
                    "@watch_stop": "Stop watching",
                },
                "about": "Your team's and benchmark inbox folders, and watching them while StratMax is open",
            },
            {"id": "storage", "label": "Storage", "icon": "storage", "cards": "storage"},
            {
                "id": "doctor",
                "label": "Checks & glossary",
                "icon": "checks",
                "tools": ["@setup_check", "@money_recheck", "get_glossary"],
                "tab_labels": {
                    "@setup_check": "Check the setup",
                    "@money_recheck": "Money check",
                    "get_glossary": "Glossary",
                },
            },
            {
                "id": "ai",
                "label": "Connect an AI: Claude, OpenAI, Gemini, other providers or a local model, for Ask StratMax",
                "page": "/ask?connect=1",
                "tools": [],
                "hidden": True,
            },
            {
                "id": "connect",
                "label": "Connect StratMax to Claude",
                "tools": ["@claude_connection", "@connect_claude_code"],
                "hidden": True,
            },
            {
                "id": "faceit",
                "label": "FACEIT: match ids in your demos, real dates and leagues",
                "tools": ["@faceit_status", "@faceit_sync"],
                "hidden": True,
                "hint": "Sync looks each demo's FACEIT match up: a demo is linked only when 8 of its players and"
                " its map match. Then it gets FACEIT's start time, the league and, if still unknown, a match type.",
            },
        ],
    },
]

# Top tabs before and after the menu's sections (D-153): pages of their own, not sections.
TOP_TABS: dict[str, list[dict[str, str]]] = {
    "before": [
        {"id": "home", "title": "Home", "page": "/", "icon": "home"},
        {"id": "ask", "title": "Ask", "page": "/ask", "icon": "ask"},
    ],
}

# Options that moved to another section (D-131, D-153): an old link such as /demos?o=wantlist opens the new place.
MOVED: dict[str, dict[str, str]] = {
    "demos": {"wantlist": "benchmarks", "refresh": "benchmarks", "divisions": "benchmarks", "search": "map"},
    "setup": {"presets": "benchmarks"},
    "teams": {"ops_page": "opponents", "habits": "opponents", "econhabits": "opponents"},
}
# Options folded into another option of the same section (D-145, D-153): old id -> [new option id, its tool to open].
FOLDED: dict[str, dict[str, list[str]]] = {
    "players": {
        "gaps": ["tier", "get_gap_report"],
        "profile": ["stats", "get_player_profile"],
        "positioning": ["skills", "get_positioning_report"],
        "vision": ["skills", "get_vision_check"],
        "zone": ["skills", "get_zone_performance"],
        "movement": ["skills", "get_movement_grades"],
        "jumps": ["skills", "get_jump_stats"],
        "shared": ["watchlist", "get_shared_history"],
        "fit": ["watchlist", "get_fit_report"],
        "trial": ["watchlist", "get_trial_report"],
    },
    "teams": {"notes": ["roster", "@notes_list"]},
    "setup": {
        "watch": ["inbox", "@watch_status"],
        "recheck": ["doctor", "@money_recheck"],
        "glossary": ["doctor", "get_glossary"],
    },
}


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
                "scouting": {
                    **_LIST,
                    "description": "Teams whose full habit and scouting views may use these demos; all = every team",
                },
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
    "@connections": {
        "description": "Your keys and third-party connections, each with a status light.",
        "schema": _schema(),
        "read_only": True,
    },
    "@connection_key": {
        "description": "Save a connection's key in the .env file of your StratMax folder (an empty key removes it).",
        "schema": _schema(
            {"service": {**_S, "enum": ["steam", "faceit", "leetify"]}, "key": {**_S, "description": "The key"}},
            ("service",),
        ),
        "read_only": False,
    },
    "@connection_check": {
        "description": "Try a connection's key once (Steam: one profile call; FACEIT: one player lookup).",
        "schema": _schema({"service": {**_S, "enum": ["steam", "faceit"]}}, ("service",)),
        "read_only": True,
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
    "@faceit_missing": {
        "description": "Your team's FACEIT league and tournament matches of the last year, with whether each one's demo"
        " is stored, and a link to its match room on faceit.com to download the demo by hand.",
        "schema": _schema(
            {
                "show_all": {**_B, "description": "List stored matches too, not only missing ones"},
                "refresh": {**_B, "description": "Ask FACEIT again instead of the copy kept here"},
            }
        ),
        "read_only": True,
    },
    "@faceit_sync": {
        "description": "Look every stored demo with a FACEIT id up at FACEIT and take its real date, league and (when "
        "still unknown) match type. Match types you set are kept.",
        "schema": _schema({"refresh": {**_B, "description": "Look up linked matches again too"}}),
        "read_only": False,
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


__all__ = ["LOCAL_TOOLS", "SECTIONS", "TOP_TABS", "all_tools"]
