# StratMax architecture

Status: **Phase 1 built** (2026-11-19). 1a: ingest, storage, inbox, archives, duplicates, scopes, economy tables, CLI. 1b: zones, buy types, player stats, timings, habits, glossary, analysis CLI. Phase 2 built: MCP server (`mcp_server/`, 14 tools, D-043), Claude Code connection (D-044), team-by-name views (D-045), Nuke callout polygons with `within` (D-042) and zone pictures (`maps/picture.py`). Phases 3-4 built (see `docs/STATUS.md`). Phase 5a built (2026-11-21): resolved economy rules per match, money checks for every money change, full buy types (D-084, D-085). Phase 5b built: buy decisions, the simulated other choice, failed buys (`analytics/decisions.py`, D-086). Phase 5c built: loadouts, purchase effectiveness, team economy habits, 4 economy MCP tools (`analytics/buys.py`, D-087); Phase 5 complete. Update this file whenever a phase changes the design, and log why in `DECISIONS.md`.

StratMax is a local Python program that turns CS2 `.dem` files into stored tables, runs analytics on them and serves the results to AI clients over MCP and to people through a CLI (later a local web page). **Everything runs natively on Windows** (D-018), in the project folder `C:\path\to\StratMax`, next to CS2, the browser and the AI clients. The brief's WSL instructions are superseded.

---

## 1. Principles

1. **Parse once, query many times.** A demo is parsed when it is ingested. Analysis reads stored tables and never re-parses, except when the ingest schema version goes up (then old demos are re-ingested from the stored original).
2. **Thin edges, pure core.** CLI and MCP are thin wrappers over one service layer. Analytics functions are pure (Polars DataFrames in, result objects out) and are tested with small fixtures.
3. **Every number carries its evidence.** Each result has a sample size, the matches it came from, a confidence level and, where relevant, the three benchmark references (current division, target division, tier 1), or an explicit "benchmark missing".
4. **Scopes keep uses apart.** A match is stored once and tagged; every query names the scopes it reads. Benchmark data can never leak into team or opponent profiles by accident.
5. **Data, not code, for game knowledge.** Map zones, jump spots, item prices, economy defaults, buy-type thresholds and patch dates are versioned data files.
6. **Private stays private.** Team notes live in their own file under `data/private/`, are never logged, and are filtered before any MCP response.
7. **Untrusted input.** Demos and archives are parsed, never executed; extraction is sandboxed to a temp folder with size and path limits.

---

## 2. Runtime picture

```
Windows (one machine, no WSL)
─────────────────────────────────────────────────────────────────────────────
Claude Desktop / Claude Code ──stdio──► uv run --project "C:\path\to\StratMax" stratmax-mcp
Browser downloads ─► C:\Users\<me>\Downloads\cs2-demos ◄─poll─ stratmax ingest-inbox / watch
CS2 client (GSI, Phase 8) ──HTTP 127.0.0.1──► stratmax live (receiver)
Task Scheduler (weekly) ──► uv run … stratmax refresh
Browser (Phase 9) ──http://127.0.0.1──► stratmax review serve
(Phase 8a broadcast relay postponed: all matches are on FACEIT servers, D-020)
```

Processes are short-lived except the MCP server (started by the AI client), `watch`, `live` and `review serve`. All of them share one data folder and coordinate database writes through a lock (section 6).

---

## 3. Code layout

`src/` layout, one installable package, managed by `uv`. Python **3.14** on Windows (see D-005; Windows wheels for every dependency verified). Paths are handled with `pathlib` only (the project path contains a space); no shell-specific code.

```
stratmax/
├── pyproject.toml            # deps, ruff, pytest config, entry points
├── config/                   # ALL settings, commented YAML (section 8)
├── mapdata/                  # per-map zones, jump spots (versioned data files)
├── data/                     # runtime data, gitignored (section 5)
├── docs/                     # ARCHITECTURE, DECISIONS, BRIEF, phases/, setup guides
├── scripts/                  # check_integration_demos.py, dev helpers
├── tests/
│   ├── unit/                 # pure analytics on tiny fixture frames
│   ├── fixtures/             # small Parquet/JSON fixtures (committed)
│   └── integration/          # real demos (gitignored files, skipped if absent)
└── src/stratmax/
    ├── settings/             # load + validate config/*.yaml and .env (pydantic)
    ├── storage/              # DuckDB catalog, migrations, write lock, Parquet I/O, data layout
    ├── ingest/               # inbox, unpack (safe extraction), parse adapters, normalize, dedup, reingest
    │   └── parsers/          # awpy_adapter.py, demoparser2_adapter.py (the only files importing them)
    ├── maps/                 # zone + jump-spot loaders, point→zone lookup, awpy map assets
    ├── queries/              # data access: load frames for (scopes, filters) → Polars
    ├── analytics/            # pure functions: stats, buy_types, timings, habits, team, positioning,
    │                         #   movement, economy, pressure; result.py (envelope), confidence.py
    ├── benchmarks/           # presets, seasons, want-list, refresh, grading, gap report
    ├── roster/               # roster history, lineup resolution, "which side is us"
    ├── prospects/            # watchlist, fit report, shared history, trials
    ├── team_notes/           # private notes store (store.py: rules, atomic YAML under a lock; built 3b, D-057)
    ├── review/               # mistake log (+ detector registry), console commands; web (Phase 9)
    ├── sources/              # faceit/ (Data API, Downloads API, cache), liquipedia/ (optional)
    ├── live/                 # Phase 8: broadcast relay, GSI receiver, live state
    ├── services/             # the service layer: one function per user-facing operation
    ├── mcp_server/           # MCPServer + tool/resource registration (calls services only)
    ├── cli/                  # typer app (calls services only)
    └── glossary.yaml         # metric, grade, buy-type and confidence definitions
```

Rules: only `ingest/parsers/` imports `awpy` or `demoparser2`; only `services/` is imported by `cli/` and `mcp_server/`; `analytics/` imports neither storage nor I/O.

Entry points: `stratmax` (CLI) and `stratmax-mcp` (MCP over stdio).

---

## 4. Ingest pipeline

```
inbox file ─► stable? ─► copy to data/incoming/ ─► sha256 ─► known hash? ─► stop (duplicate file)
         ─► unpack (gz/bz2/xz/zst/zip/rar/7z → .dem only, temp folder, limits)
         ─► per .dem: sha256 → parse (awpy datasets + demoparser2 extras) → normalize
         ─► match fingerprint → existing match? ─► link file as alternate copy, stop
         ─► write Parquet (per match) ─► short locked transaction: catalog rows
         ─► store original as data/demos/<sha[:2]>/<sha>.dem.zst ─► tag scopes / match type
```

- **Stability check (inbox):** a file is taken only when its size and mtime are unchanged across two polls, it can be opened without a sharing violation (the browser has released it), and it has no browser partial suffix (`.crdownload`, `.part`, `.tmp`). Polling (simple and the same everywhere; kept although the WSL reason for it is gone). Seen files are recorded by (path, size, mtime, sha256) so a re-poll is cheap.
- **Safe unpacking:** fresh temp dir per archive under `data/tmp/`; reject absolute paths, drive letters (`C:`), UNC paths, `..`, symlinks/junctions, Windows reserved names (`CON`, `NUL`…) and device entries; cap total extracted bytes (config, default 4 GB) and entry count; keep only `*.dem`; nested archives one level deep at most. Compressed single files: `.gz`, `.bz2`, `.xz` (stdlib), `.zst` (stdlib `compression.zstd` on 3.14), archives `.zip` (stdlib), `.rar` (`rarfile` using Windows' built-in `tar.exe` = bsdtar 3.8.9 / libarchive as backend; verified present, RAR reading to be tested in Phase 1), `.7z` (`py7zr`). Entries are listed and checked before anything is extracted.
- **Parsing:** awpy (primary) gives kills (with trade flags), damages, grenades, smokes, fires, blinds, shots, bomb, item events (pickups/drops with original owner), players, convars, header and 0.5 s snapshots. demoparser2 gives full-tick player state with a button bitmask, user-command inputs, sub-tick input history (±1 s around shots/damage/deaths, D-029), round lifecycle events, `cash_spent_this_round` changes, `item_pickup` events and the economy samples. Both are pinned; their versions are stored with every file (D-002). The passes that need only the file (awpy, full ticks, round events, purchases, inventory, kill flags, inputs) run at once in `ingest.parse_workers` worker processes (default 4; the parsers hold Python's lock, so threads would not help); input history starts when awpy is done (D-147).
- **Rounds:** StratMax builds the round list itself from `round_end` events and the round counter, handling warmup rounds and server backup restores (D-026); a round owns [start, official end) and ticks outside every round are dropped (D-027).
- **Economy:** per player-round money at fixed ticks (start, freeze end, before end, round end, official end), purchases rebuilt from spending changes named by same-tick pickup events (D-025), and economy checks against `economy_defaults.yaml` stored per team-round (D-028).
- **Tick rate** = `playback_ticks / playback_time` from the header (measured 64 on the FACEIT demo); stored per match, never assumed.
- **Multipart recordings** (one map split across files) are grouped and passed to awpy together; `part` is kept in tick tables.
- **Idempotent:** keyed by file sha256; re-running ingest on the same file is a no-op.
- **Duplicate matches:** see 5.3.
- **Failures:** the file moves to `data/quarantine/` with an error record; nothing half-written stays in the catalog (Parquet is written to a temp path and renamed after the catalog transaction commits).
- **Re-ingest:** `INGEST_SCHEMA_VERSION` (int in code). Each match stores the version it was ingested with. `stratmax reingest --outdated` (also run in small batches by `ingest-inbox`) re-parses from the stored original. All originals are kept (D-007, superseded by D-021), so re-ingest never needs a re-download.
- **Input data coverage:** player inputs (usercmd button states, input history) were present in all three test demos (FACEIT, HLTV, scrim) but not for every player at every moment (D-019). Ingest stores a per-player, per-round input-coverage share; movement analytics use inputs only where coverage is good and otherwise fall back to velocity and position, and say which method answered.

---

## 5. Data model and storage

### 5.1 Storage layout

```
data/                              (default C:\path\to\StratMax\data; configurable; gitignored)
├── stratmax.duckdb                catalog: small, relational, frequently joined tables
├── parquet/<table>/match_id=<id>/part-0.parquet     event + tick tables (Hive partitions)
├── demos/<sha[:2]>/<sha>.dem.zst  original demos, compressed
├── incoming/  tmp/  quarantine/   ingest working folders
├── cache/http.sqlite              FACEIT / Liquipedia response cache (separate file, no DuckDB lock)
├── live/                          Phase 8 live state
├── exports/                       CSV/JSON/images the user asked for
├── logs/                          rotating logs (never note contents, never secrets)
└── private/                       team notes, prospect notes (gitignored from day one; access limited to the
                                   Windows user with an ACL set at creation; must not sit in a cloud-synced folder)
```

Measured in Phase 0 (all 64 tick, build 10955):

| Demo | Size | Length | Rounds | Full-tick Parquet | Inputs |
|---|---|---|---|---|---|
| FACEIT match, Nuke | 368 MB | 55 min | 30 | 17 MB | present, 4 of 10 players in a sampled round |
| HLTV, Ancient | 548 MB | 86 min | 30 | 29 MB | present, 10 of 10 |
| Scrim (FACEIT server), Ancient | 260 MB | 37 min | 23 | 14 MB | present, 90–100 % per player |

0.5 s snapshots are ~1 MB per match. gzip of a demo saves only ~29 %. Originals dominate disk use, not tick data; with > 2 TB free this is not a constraint (D-021). See D-006.

### 5.2 Catalog tables (DuckDB)

Keys: `steamid` is `UBIGINT` (64-bit SteamID). `match_id` is a stable text id `m_<first 16 hex of fingerprint hash>`. `team_key` is `A`/`B` within a match (A = side that started CT). Times are UTC.

| Table | Key | Purpose / main columns |
|---|---|---|
| `schema_meta` | key | db migration version, ingest schema version |
| `demo_files` | file_sha256 | original name, source (`inbox`/`faceit`/`hltv`/`manual`), source_ref, bytes, stored_path (nullable), archive_sha256, part_index, ingested_at, ingest_schema_version, parser versions, game build, status (`ok`/`duplicate_file`/`duplicate_match`/`failed`), error, match_id |
| `matches` | match_id | fingerprint, map, game_build, tick_rate, played_at + played_at_source, match_type (`official`/`scrim`/`pug`/`practice`/`trial`/`unknown`), competition, faceit_match_id, hltv_match_id, team names as seen, final score A/B, rounds, max_rounds, overtime, round_restores, canonical_file_sha256, ingest_schema_version, input_coverage, economy check counts |
| `match_convars` | (match_id, name) | every server setting the demo recorded |
| `economy_checks` | (match_id, round_num, team_key, check_name) | expected vs observed for every money change (D-084): start_money, kill_rewards (in-round income), win_reward, loss_bonus (exact level, plant bonus included), t_survivors_no_bonus, ct_post_round_payment, spend_explained. Built by `analytics/economy.py` at ingest and by `stratmax economy recheck` from stored tables |
| `inbox_seen` | path | size, mtime, status and sha256 of inbox files already handled |
| `match_scopes` | (match_id, scope, preset_id) | scope ∈ `my_team`, `opponent`, `prospect`, `trial`, `benchmark`; preset_id set for `benchmark` (and optional for others); added_at, added_by |
| `players` | steamid | latest name, faceit_player_id, faceit_nickname, first/last seen |
| `player_names` | (steamid, name) | every name seen + first match (names change; steamid is the identity) |
| `teams` | team_id | canonical team name, faceit_team_id, region; `team_aliases(team_id, alias)` |
| `match_players` | (match_id, steamid) | team_key, name in match, team name in match, rounds played (counted ourselves; awpy assumes every round); coaches are left out (D-094) |
| `match_teams` | (match_id, team_key) | team_id (nullable until resolved), is_my_team, lineup_id (Phase 3) |
| `rounds` | (match_id, round_num) | start/freeze_end/end/official_end ticks, winner team_key + side, reason, CT team_key, score before (A, B), is_knife, is_overtime, half, bomb_planted, T/CT deaths, source (`awpy`/`events`) |
| `player_rounds` | (match_id, round_num, steamid) | side, team_key, money_start, money_spent, equip_value_round_start (carry-over), equip_value_freeze_end, money_end, armor/helmet/kit bought, survived, kills, deaths, assists, damage, kast flag, traded, entered_zone timings later as Parquet |
| `team_rounds` | (match_id, round_num, team_key) | side, players, money start/spent totals, equip value at freeze end, round-end and post-round payment, won. Buy types (simple and full) and the loss-bonus level are computed when asked (D-037, D-085), not stored |
| `purchases` | (match_id, round_num, steamid, seq) | tick, item (NULL if the price fits several items), price (negative = refund), source (`pickup_match` / `spend_only` / `refund`) |
| `item_transfers` | (match_id, round_num, tick, item, to_steamid) | from (original owner) → to, dropped near buy zone, so "who paid vs who used" is answerable |
| `economy_rulesets` | ruleset_id | (catalog 5, D-084) defaults_id (the `economy_defaults.yaml` entry), overrides JSON (values the demo's convars changed), rules JSON (every resolved value), first game build. `matches.economy_ruleset_id` points here |
| `round_drawings`, `playlists`, `playlist_items` | see D-106 | (catalog 7) drawings on rounds (shapes JSON in game coordinates, time range, author) and playlists of rounds or moments (made_by owner/ai, recipe JSON) |
| `prospects` | prospect_id | (catalog 6, D-098) watchlist: steamid, name, gameplay reason, role and slot considered, removed_at (NULL = watched) |
| `match_artifacts` | (match_id, table) | Parquet path, rows, bytes, artifact schema version |
| `roster_entries` | entry_id | steamid, name, status (`active`/`stand-in`/`benched`/`former`/`trial`/`prospect`), role, start_date, end_date, note, source; seeded once from `my_team.yaml` (built in 3a, D-053) |
| (lineups) | - | not stored: computed per round from `player_rounds` and the recognised side (`roster/recognition.py`, D-052, D-054) |
| `presets`, `preset_seasons`, `want_list_items`, `benchmark_stats` | see Phase 4/6 specs | preset definitions are in config; the DB holds seasons, want-list state and computed benchmark distributions |
| `mistakes` | mistake_id | match_id, round, tick, steamid, type, severity, explanation, details JSON, detector + version (Phase 4) |
| `prospects` | steamid / faceit_nickname | reason, slot, added_at, status (Phase 7) |
| `faceit_matches` | match_id | the FACEIT match a stored demo belongs to (schema 8, D-121): competition id/name/type, region, started/finished (UTC), best_of, round, group, map pick, which faction is team A, faction ids and names, winner, score, demo URLs, shared players; filled by `stratmax faceit sync` (file-name ids, then the roster's FACEIT histories, D-122), kept on reingest |
| `faceit_*` | | championships, teams, players seen through the API (Phase 6, later steps). Division championships (D-130) are not stored: found each time from `faceit_matches`, FACEIT histories (cached) and `data/faceit_divisions.json` (pasted links per preset) |

### 5.3 Match identity and duplicates

The demo header has **no match date** (verified), and file names lie, so the fingerprint uses content only:
`sha256(map | sorted steamids of players with ≥1 round | per-round (winner side, reason) sequence | max_rounds)`.
- Equal fingerprint ⇒ same match. The new file is linked to the existing match as an alternate copy (`status=duplicate_match`); the better copy (more rounds, newer parser success, has inputs) becomes canonical.
- Near matches (same map and ≥8 shared steamids, round sequence differs only at the ends, e.g. a recording that starts late) are reported for confirmation instead of merged silently.
- `played_at` comes from (in order) FACEIT metadata, want-list entry, archive entry timestamp, file mtime; its source is stored.

### 5.4 Parquet tables (per match)

Built in Phase 1a (each with a `round_num` column): `kills`, `damages`, `grenades` (trajectories), `smokes`, `fires`, `blinds`, `shots`, `bomb`, `item_events`, `positions` (awpy 0.5 s snapshots with equipment and money), `ticks` (full tick: position, velocity, pitch, yaw, airborne, ducked, walking, health, armor, active weapon, place name, alive, team, money, `buttons` bitmask), `inputs` (user commands per tick), `input_history` (sub-tick inputs ±1 s around shots/damage/deaths), plus awpy's own `awpy_stats` and `awpy_round_economy` for comparison (not authoritative after a backup restore, D-026). Added for the review page (D-103), without a round number: `inventory` (each change of what a player carries: the game's item names, helmet, kit) and `kill_flags` (the game's own attacker-blind and attacker-in-air flags per kill, which awpy leaves out); matches stored earlier get them from `stratmax add-loadouts`. Planned: `zone_visits` and `duels` (Phase 1b/4, derived and recomputable).

DuckDB reads them with `read_parquet('data/parquet/<table>/*/*.parquet', hive_partitioning=true)` filtered by `match_id IN (…)`, so scope filtering happens in the catalog first and only the needed partitions are read.

### 5.5 Scopes and presets

- Scopes are tags on `match_scopes`; a match can have several (e.g. `opponent` + `benchmark:esea-main-na`).
- `queries/` requires an explicit scope set for every read. Defaults: team analysis = `my_team`; opponent scouting = `opponent` + benchmark matches of teams on a preset's `scouting:` list (or every team of a preset with `scouting: all`, D-132), also in the default scope of team views; benchmarks = `benchmark` with preset id and season.
- Per rule "benchmark demos only for benchmarks": full habit/scouting profiles are built only for teams flagged in config and for watchlist players.

---

## 6. Concurrency (verified constraint)

DuckDB 2.0 allows **one process** to hold the database file at a time: a second process cannot even open it read-only while another has it open (tested in Phase 0). Therefore:

- Every process opens the catalog **per operation** and closes it immediately; no process keeps a connection open, including the MCP server. An operation is one MCP tool call or one page request: its reads share one read-only connection (`catalog.session()`, D-147), closed when the operation ends, before a write in the same thread and before waiting on FACEIT/Steam/GitHub.
- Writes take an exclusive lock file (`data/.write.lock`, via the cross-platform `filelock` package, which uses `msvcrt` locking on Windows), held only for the catalog transaction (< 1 s typical; parsing and Parquet writing happen before the lock).
- Windows keeps files locked while open, so Parquet replacement (re-ingest) writes a new file and swaps it in; readers that still hold the old file cause a retry, never a partial read.
- Opening retries with backoff for up to 10 s on a lock conflict, then returns a clear "database busy" error.
- Heavy data lives in Parquet, which any number of readers can scan without touching the catalog lock.
- Team notes (YAML) are written atomically (temp file + rename) under their own lock.
- HTTP caches use SQLite (multi-process safe) in a separate file.

If this proves too slow in practice (for example live mode writing every round while MCP reads), the fallback is a small local daemon owning the catalog (D-004).

---

## 7. Analytics layer

- Built in 1b: `queries/load.py` (match selection by scope/map/type/id, per-match Parquet loading, position samples), `analytics/stats.py` (player-round facts → aggregates, D-033), `analytics/buy_types.py` (D-037), `analytics/timings.py`, `analytics/habits.py` (D-041), `maps/zones.py` (D-036), `services/analysis.py` (result envelope, D-039) and `glossary.yaml`. Analysis runs at query time (D-038).
- Built in 3b: `team_notes/store.py` (rules, atomic YAML in `data/private/team_notes.yaml`, D-057), `services/notes.py`, `analytics/pressure.py` + `services/pressure.py` (situations and comparisons, D-058), `analytics/vision.py` + `services/vision.py` with `mapdata/<map>/low_contrast.yaml` (D-059). Pressure thresholds live in `config/analysis.yaml` (`pressure:`).
- Built in 3c: `analytics/team.py` (setups, stacks, site hits, executes, after-plant decisions; D-066) and `services/teams.team_habits`; zone files carry `area:` per place (`ZoneMap.area_of`/`site_of`), unlisted places keep the game's name, `mapdata/de_ancient/zones@2026-11-19.yaml` (D-065).
- Built in 4a: `analytics/duels.py` (duels, sides, context with line of sight passed in; D-070) and `services/positioning.py` (awpy `VisibilityChecker` per map, per-match duel cache in `data/cache/duels/`, positioning report and zone drill-down; D-071). Settings in `config/analysis.yaml` `duels:`. awpy map geometry/nav files live in `~/.awpy` (downloaded once, owner-approved).
- Built in 4b: `analytics/movement.py` (jumps, spot drafting and judging, shot speeds, usual zones and time to position, sample speeds and loud moments, routes with pulled nav paths, peek style), `maps/jumps.py` (jumps files, `config/weapon_movement.yaml`), `services/movement.py` (per-match cache in `data/cache/movement/`, movement report, jump stats, spot drafting); D-072..D-074.
- Built in 4c part 1: `benchmarks/presets.py` (`config/presets/*.yaml`, rules, references), `benchmarks/grading.py` (KPIs, grade, thin, verdicts), `services/benchmarks.py` (player/team KPI tables over any match set, compare_to_tier, gap_report, preset list/status), `services/mistakes.py` (detector registry, CS2 commands, demo export into the CS2 folder; `cs2:` in settings.yaml); D-077..D-079. `config/patches.yaml` lists patch dates for cutoffs.
- Built in 4c part 2: `benchmarks/wantlist.py` (HLTV link shape check, team-name matching, needs) and `services/wantlist.py` (targets and checklist in `preset_targets` / `want_list_items`, catalog schema 4; matching after every ingest; refresh); D-082, D-083.
- Inputs: Polars DataFrames from `queries/`. Outputs: result dicts with this shape:

```
Result { metric, value, unit, n, n_rounds, matches: [match_id…], confidence: low|medium|high|insufficient,
         filters: {map, side, round_type, match_type, lineup, date range},
         references: {current_division, target_division, tier1} each = {value, n, preset, season} | {missing: reason},
         notes: [text], warnings: [text] }
```
- Confidence comes from sample-size thresholds per metric family in `config/analysis.yaml` (e.g. a rate with n < 10 is `insufficient`), so every phase uses the same rules. The glossary explains them.
- Buy types (D-085): `Analysis.buy_rounds` gives every team-round its full buy type (pistol, bonus, full_eco, semi_eco, force, half_buy, full_buy; thresholds in `config/buy_types.yaml` `full:`), the money behind it, a mixed-buy flag and the opponent's buy (`matchup`). Every report and the `round_type` filter use it; the Phase 1 simple type stays as `buy_type_simple`, and the filter still accepts `eco` and `full`. Both are computed when asked, so threshold changes need no re-ingest.
- "Contributing factors, not causes": analytics return factor counts with sample sizes; wording templates live next to the glossary.

---

## 8. Configuration and secrets

```
config/
├── settings.yaml        # data_dir, inbox path(s) (default C:\Users\<me>\Downloads\cs2-demos), poll interval,
│                        #   storage policy, extraction limits, Windows folder for CS2 playback copies, log level
├── my_team.yaml         # team name, FACEIT team id, region (NA), current (ESEA Main) + target (ESEA Advanced) (D-050)
│                        #   division, map pool in priority order: Nuke, Mirage, Ancient, then the rest (Phase 3)
├── analysis.yaml        # confidence thresholds, trade window, duel definitions, timing zones
├── buy_types.yaml       # buy-type thresholds (simple in Phase 1, full in Phase 5)
├── item_prices.yaml     # prices with valid-from patch dates
├── economy_defaults.yaml# CS2 economy defaults by valid-from date/build (demo convars override)
├── patches.yaml         # patch + map rework dates (benchmark cutoffs, map data versions)
├── presets/*.yaml       # one file per benchmark preset (built-in + the owner's own)
└── scouting.yaml        # teams with full scouting profiles enabled
```
- Every setting has a comment. `settings/` validates all files at start and reports the file and line of an error.
- Secrets only in `.env` (gitignored; `.env.example` committed): `FACEIT_API_KEY`, `FACEIT_DOWNLOADS_TOKEN`, `LIQUIPEDIA_API_KEY`. Loaded into `SecretStr`; never printed, logged or returned by MCP.
- The roster is data that changes through tools, so it lives in the DB (`roster_entries`); `my_team.yaml` can seed it and `stratmax roster export` writes it back out for review.

---

## 9. Interfaces

### 9.1 Service layer
One function per operation (`ingest_demo`, `ingest_inbox`, `list_demos`, `get_player_stats`, …). Services resolve names → steamids, apply scope defaults, call queries + analytics, attach notes (redacted) and benchmarks, and page lists (`limit`, `cursor`).

### 9.2 MCP server
- Official `mcp` SDK v2 (`from mcp.server import MCPServer`, decorators `@mcp.tool()` / `@mcp.resource()`), stdio transport.
- stdout is reserved for the protocol: all logging goes to stderr/`data/logs/`.
- Tools return compact JSON (Result envelopes, paged lists, never tick dumps). Resource `stratmax://glossary` (and tool `get_glossary`) serves `glossary.yaml`.
- Launch from Claude Code / Claude Desktop: command = absolute path to `uv.exe`, args `run --project "C:\path\to\StratMax" stratmax-mcp`; `stratmax connect-claude` registers it with Claude Code. Guide: `docs/SETUP-WINDOWS.md`; tool list: `docs/MCP-TOOLS.md` (generated by `scripts/list_mcp_tools.py`).
- Built tools (40): list_demos, get_match, ingest_demo, ingest_inbox, set_match_type, tag_match, list_players, get_player_stats, get_player_profile (with the player's shareable team notes), get_team_profile, get_timings (player or team, optional zone), compare, get_round_timeline, get_round_snapshot (D-047), list_zones, get_glossary; 3a: get_roster, set_roster_entry, list_my_matches, compare_lineups; 3b: add_team_note, list_team_notes, update_team_note, delete_team_note, get_pressure_report (player or `my team`), get_vision_check; 3c: get_team_habits; 4a: get_positioning_report, get_zone_performance; 4b: get_movement_grades, get_jump_stats; 4c: list_presets, get_preset_status, compare_to_tier, get_gap_report, get_mistake_log, get_want_list, set_preset_targets, add_want_list_link, refresh_presets; resource `stratmax://glossary`. Expected failures are `ToolError` messages the model can act on. Tool calls may run in parallel (D-055).
- Redaction: one `privacy.redact` pass runs on every MCP response and removes every dict with `private: true` or `share_with_ai: false`. Note outputs carry the *effective* flag, so personal notes of players who left the roster are removed too. Through MCP a model can only list, change or delete shareable notes (`via_ai`); private ones are refused without echoing their text. Prospects and former players can't get `vision`/`mental` notes; players not on the roster get none (D-057). An integration test calls every MCP tool and checks that a private marker never appears in any response or log.

### 9.3 CLI
`typer` app mirroring the services. Built: `stratmax ingest PATH... [--scope s[:preset]] [--match-type t]`, `ingest-inbox`, `watch`, `reingest [MATCH...]`, `demos list`, `demos show MATCH`, `scope add/remove`, `match-type set MATCH... TYPE` (several, or `unknown`; D-088), `doctor`, `players`, `stats PLAYER`, `compare A B`, `timings PLAYER --map`, `profile PLAYER`, `glossary [TERM]`, 3a `roster [set]`, `my-matches`, `team`, `compare-lineups`, 3b `notes [add|edit|delete]`, `pressure [PLAYER]`, `vision PLAYER --map`, 3c `habits [TEAM] --map`, `inbox [set|add|remove|match-type]` (D-068, D-088), 4a `positioning PLAYER --map`, `zone-duels WHO --map --zone`, 4b `movement PLAYER --map`, `jumps discover|picture|name MAP`, `jumps stats PLAYER --map`, 4c `presets [status ID]`, `tier WHO`, `gaps WHO`, `mistakes [export MATCH]` (filters `--map --side --round-type --match-type --match --scope`); with no command it shows an overview and a menu of five categories with sub-options (D-069), opening its own console window when started without a keyboard. Planned: `players list`, `stats PLAYER [--map --side --round-type]`, `profile`, `timings`, `compare`, `scope add/remove`, `match-type set`, later `notes`, `roster`, `presets`, `want-list`, `refresh`, `mistakes`, `live`, `review serve`. Output as tables or `--json`.

### 9.4 Scheduled jobs
No separate service. `stratmax refresh` (weekly) and optionally `stratmax ingest-inbox` (every few minutes) run from Windows Task Scheduler (`uv run --project … stratmax refresh`). Each run is a short process using the same lock rules.

### 9.5 External sources
- FACEIT Data API v4 (`https://open.faceit.com/data/v4`, Bearer API key), responses cached in `cache/http.sqlite` with TTLs; rate-limit headers respected with backoff.
- FACEIT Downloads API (`POST /download/v2/demos/download`, Bearer token with Downloads scope) behind `faceit.downloads_enabled` flag; until then the queue produces a manual download list.
- Liquipedia: only through the LiquipediaDB API with a key, if granted; otherwise manual entry / pasted URLs. No HLTV automation of any kind.

### 9.6 Built-in AI chat (Phase 10, D-133)
- `src/stratmax/chat/`: `config.py` (loads `config/ai.yaml`: providers, limits, prices, `core_tools`), `tools.py` (`ToolBox`: an in-memory `mcp.Client` over the same MCP server, so the chat sees exactly the MCP tools, the same redaction and the same errors; results go to the AI as compact JSON, and a too-long one is shortened by list items so it stays valid JSON with a `_cut` note, D-148), `engine.py` (`Chat`: conversations in memory, read-only tools only, one log line per answer without question or answer text; `AskJobs` runs questions in background threads for the page), `service.py` (what the page and CLI call: providers and their state, models, keys, Claude sign-in).
- Providers (`chat/providers/`): `claude_code.py` runs the user's own unmodified Claude Code (bundled with `claude-agent-sdk`) on their Claude plan: no Claude Code tools, only StratMax's MCP server (`strict_mcp_config`, `allowed_tools` = read-only tools, `permission_mode="dontAsk"`, `setting_sources=[]`), API keys blanked in its env and the run stopped if `apiKeySource` is not `none`; sign-in only in Claude Code's own `claude auth login`, StratMax never sees the token and keeps only signed-in/method/plan from `auth status`. `anthropic_api.py` (API key, manual tool loop, prompt caching, `tool_choice none` at the tool-call limit). `openai_compat.py` (one loop for OpenAI, Gemini, OpenRouter, Mistral, xAI, DeepSeek, Groq, Ollama, LM Studio; models from `models.list()`).
- Keys live in `.env` (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, ...), written by the same writer as Setup > Connections, never returned or logged.
- Conversations (D-134): kept in the browser (localStorage), sent back as text after a restart (`Provider.seed`); the Claude plan option resumes its Claude Code session. Match prep uses `get_next_match` and `get_faceit_team`.
- AI memory (D-135): `chat/memory.py`, notes in `data/ai/memory.json`; switched-on notes are added to the instructions of each new chat; "Save to memory" drafts a note with the chat's AI and no tools. Ask page: chats column (browser) left, memory column right.
- Documents (D-138): `services/documents.py` + MCP `make_document`, the one writing tool the chat may use (`write_tools`): Markdown to PDF via Edge headless into `data/exports/ai/` (new files only); answers list the files made.
- Interfaces: page `/ask` (provider/model pickers, earlier conversations, live tool calls, cost line per answer, a "Connect an AI" section), `/api/ai/*` (token-checked POSTs), menu Setup > Connect an AI, CLI `stratmax ask QUESTION [-p provider] [-m model]`.

---

## 10. Testing

- `pytest` unit tests on pure analytics with tiny fixture frames (committed, a few KB).
- Contract tests for parser adapters run against `tests/integration/demos/*.dem` (gitignored) and are skipped with a clear message when absent; `scripts/check_integration_demos.py` lists which expected demos are present (by sha256).
- Golden tests: for each integration demo, a small committed JSON of expected headline numbers (rounds, score, kills per player) to catch parser upgrades that change results.
- `ruff check` + `ruff format --check` in every phase's definition of done.

---

## 11. Phase map

| Phase | Adds |
|---|---|
| 1 | scaffold, ingest + storage + economy tables, inbox, archives, dedup, scopes, match types, Nuke zones, simple buy types, player stats, first timings/habits, CLI; 1c follow-up: POV demos, demo type, voice coverage counts (D-060) |
| 2 | MCP server, glossary, Windows setup |
| 3 | team profiles, my team config, roster history, team notes, pressure analytics, more maps |
| 4 | positioning + movement, jump spots, tier-preset framework + tier 1 (manual HLTV), want-list, mistake log |
| 5 | full economy analysis |
| 6 | FACEIT tournaments, FACEIT-sourced presets, downloader behind flag |
| 7 | prospects, fit report, trials |
| 8 | live analysis via GSI while spectating FACEIT matches; broadcast relay (8a) postponed (D-020) |
| 9 | visual review web page (9a, D-101); 9b map editor (zones, jump spots, low-contrast spots; D-104, built); 9c heatmaps and round overlay (D-105, built); 9d drawings, playlists, GIF clips (D-106, built); 9e playbook (D-107, built); playbook of setups and plays recognised in demos (D-076); round overlay, drawings, playlists (also via MCP), GIF/MP4 clip export (D-063) |
| 10 | built-in AI chat with the owner's API key, using the same tools (added by the owner, D-048) |
| 14 | match prep and veto walkthrough (The Ops > Prep), roles for every player, utility finder (heatmaps page) (D-143) |
| 15 | Overview by season, grades and leaderboards, match report + PDF, GIF clips in the chat, their plays (D-145) |
| 11 | optional, off by default (D-064): voice comms from demo voice, my team only, with per-player consent: extract and align (11a, after Phase 3), local transcription (11b), comms analysis (11c), trials (11d, after Phase 7) (D-061, D-062) |

### Review page, heatmaps, overlay and map editor (Phase 9, D-101, D-103, D-104, D-105)
`stratmax review serve` runs `review/server.py` (Starlette + uvicorn, 127.0.0.1 only, host check). `/` is the 2D
replay (`services/review.py`, one JSON payload per round from stored Parquet). `/editor` is the map editor
(`services/mapedit.py`): it reads and writes `mapdata/<map>/` only, zone files through `maps/zone_file.py` (written
by hand so comments survive), behind a per-start token (see D-104). `/maps` shows heatmaps and the round overlay
(`services/mapviews.py` + pure `analytics/heatmap.py`, D-105): one round selection (team or player, map, side, buys,
score situation, opponent, lineup, scope, match type, dates) feeds both; read-only, settings in `config/analysis.yaml`
`review:`. The app's Overview is `/` (`services/overview.py`) and the five category pages are `/demos`, `/players`,
`/teams`, `/map`, `/setup` (regrouped in Phase 13, D-120: Teams has the sub-menus My Team (`/team`: player cards,
performance chart, match history; `services/teampage.py`) and The Ops (`/ops`: opponents); Setup has Connections
(`/connections`: keys in `.env` with status lights); Steam avatars and names come from `services/steam.py`, cached in
`data/cache/steam/`; SVG charts in `review/static/chart.js`) (`review/menu.py` maps each console-menu option to MCP tools; the page builds forms
from the tools' own argument schemas and calls them through `/api/tool/<name>`, D-111); the replay moved to
`/replay`. An installed copy (D-117, `settings/home.py`, marker `installed.json`) reads and writes `config/`, `mapdata/`
and its data in the user's StratMax folder; `Settings.config_dir` / `mapdata_dir` point there (a checkout keeps
them in the project). `stratmax app` (Phase 12a, D-110, `review/lifecycle.py`) runs the same server as an app: one
copy at a time (`data/app.json`), every page holds an `/api/alive` event stream, and the server stops ~10 s after
the last one closes, never during a request (nor while a Demos-page import runs: `services/import_job.py`, one
background import at a time, the Windows file picker via tkinter, `/api/import/*` and `/api/demos/*`, cards in
`review/static/demos.js`, D-127; deleting one stored match with all it left: `delete_match`, D-129). The Benchmarks page's cards (`services/benchpage.py`, `review/static/benchmarks.js`, `/api/benchmarks/*`) and the Overview's Next step card (`services/setup_steps.py`, `/api/setup/*`, skipped steps in `data/setup_steps.json`) are D-131. Drawings and playlists (`services/coaching.py`, catalog tables `round_drawings`, `playlists`,
`playlist_items`) and GIF clips (`services/clips.py`, Pillow, `data/exports/clips/`) are D-106; the replay page's
`coach.js` adds the drawing tools, playlist panel and clip export. The playbook (D-107) is
`analytics/playbook.py` (pure: play format, pairing, scores, templates) + `services/playbook.py` (YAML store in
`data/playbook/<map>/`, round data, recognition, reports) and the `/playbook` page. Static files in `review/static/`, no build step.

### Match prep, roles, utility finder (Phase 14, D-143; no new menu items)
- **Match prep:** `services/matchprep.py` (per-map rounds and records from `team_rounds` for my team, with today's
  lineup, and for the opponent through `Analysis.team_matches`; FACEIT via `faceit_scout.team_scout`, whose
  `map_pool` is the latest league match's `voting.map.entities`; `markdown` + `save_pdf` through
  `documents.make_document`), pure `analytics/veto.py` (shrunk edges, their hints from their records only, the
  step-by-step `walk`, `side_choice`), settings in `config/veto.yaml` (`settings/analysis.Veto`, defaults when the
  file is missing). `/api/prep`, `/api/prep/pdf`, `/api/prep/reveal`; the Prep tab in `team.js` (`/ops?team=&tab=prep`);
  MCP `get_match_prep`. Results are cached 5 minutes per opponent and dropped when the catalog changes.
- **Roles:** `services/roles.py` holds `gather` (setup areas, AWP rounds, flashes, distance to teammates; moved from
  `services/fit.py`, which calls it) and `team_roles` / `player_roles` on top of `analytics/fit.role_evidence` /
  `role_labels`. Gate: my team, teams a preset scouts (`scouting.scouted_by`), roster and watched players.
  `/api/team/roles`; `player_profile` (and `get_player_profile`) carries `roles`.
- **Utility finder:** `services/utilityviews.py` on `mapviews.select_rounds` (same filters and benchmark gate),
  pure `analytics/utility.py` (`throw_paths`: first and last trajectory point per grenade; `group_throws`: greedy,
  same type with throw spot and landing within `review.utility_*` tolerances; `group_summary`). `/api/views/utility`,
  the Utility tab in `maps.js`.

### Season switch, leaderboards, match report, clips, their plays (Phase 15, D-145; the menu lost one item)
- **Overview:** `services/overview.py` `season_record(want=)` and `read_view`; `Query.match_ids` limits every card to
  one season's official matches; `/api/overview?season=all|current|<n>`; the switch in `overview.js`.
- **Leaderboards:** pure `benchmarks/leaderboard.py` (`rank_of`, `board`), `services/benchmarks.leaderboard` (field =
  the preset's kept benchmark players, mine = active roster players on their own matches; cached 10 minutes);
  settings `leaderboard:`; MCP `get_leaderboard`. The option has three tools (`tab_labels`); `FOLDED` in `menu.py`
  redirects the old Gap report option inside its section (`section.js`).
- **Match report:** pure `analytics/matchflow.py` (`score_flow`, `swing_rounds`, `by_buy`), `services/matchreport.py`
  (`match_report`, `markdown`, `save_pdf` through `documents.make_document`, cached 10 minutes); settings
  `match_report:`; `/api/match/report`, `/api/match/report/pdf`; `matchreport.js` (cards renderer `match_report`);
  MCP `get_match_report` (private plays left out).
- **Clips:** `services/clips.export_clip(seconds=, players=)` (focus ring, others dimmed); MCP `make_replay_clip`
  (a chat write tool); `documents.to_html` embeds only `clip:NAME.gif` from `data/exports/clips` as a data: URI
  (CSP `img-src data:`); the chat engine reports the clips an answer made and `ask.js` shows them.
- **Their plays:** pure `analytics/tactics.py` (round distance: cheapest pairing of five players at `tactics.times`,
  nearest same-type smoke/fire landing, bomb site, strat board weights; average-linkage `cluster`, `medoid`,
  `groups`; T rounds grouped per planted site, `by_site`, D-146), `services/tactics.py` (`their_plays` on
  `mapviews.select_rounds` + `playbook._round_data`, which now
  also gives `plant_t`; zone names from one match's position samples; mini map in radar pixels; cached 10 minutes;
  `save_as_play` takes the group from the grouping, never rounds from the caller). Gate: my team or a scouted team.
  `/api/team/plays`, `/api/team/plays/save`; the Their plays tab in `team.js`; MCP `find_their_plays`.
