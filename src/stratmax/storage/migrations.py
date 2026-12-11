"""Catalog schema migrations. Append new versions; never edit an applied one."""

from __future__ import annotations

MIGRATION_2 = """
CREATE SEQUENCE roster_entry_seq START 1;
CREATE TABLE roster_entries (
    entry_id INTEGER DEFAULT nextval('roster_entry_seq') PRIMARY KEY,
    steamid UBIGINT,
    name VARCHAR,
    status VARCHAR,                 -- active / stand-in / benched / former / trial / prospect
    role VARCHAR,
    start_date DATE,                -- NULL = since always
    end_date DATE,                  -- NULL = still valid
    note VARCHAR,                   -- short gameplay note about the roster change (not a team note)
    source VARCHAR,                 -- my_team.yaml / cli / mcp
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
"""

MIGRATION_3 = """
-- The round number CS2's demo player shows (it also counts the knife round and voided rounds; D-081).
ALTER TABLE rounds ADD COLUMN demo_round INTEGER;
"""

MIGRATION_4 = """
-- Want-lists for benchmark presets (Phase 4c, D-082): targets per preset and the HLTV match pages the owner
-- wants to download by hand. StratMax never fetches HLTV; it only lists links and ticks off what arrives.
CREATE TABLE preset_targets (
    preset_id VARCHAR PRIMARY KEY,
    teams VARCHAR[],                -- team names as they appear in demos
    maps VARCHAR[],                 -- de_nuke, ...
    per_team_per_map INTEGER,       -- how many recent maps per team per map to collect
    updated_at TIMESTAMP
);
CREATE SEQUENCE want_item_seq START 1;
CREATE TABLE want_list_items (
    item_id INTEGER DEFAULT nextval('want_item_seq') PRIMARY KEY,
    preset_id VARCHAR,
    url VARCHAR,                    -- HLTV match page pasted by the owner
    team_a VARCHAR,                 -- read from the URL slug (hint only)
    team_b VARCHAR,
    map_name VARCHAR,               -- optional
    status VARCHAR,                 -- wanted / got / skipped
    match_ids VARCHAR[],            -- stored matches that ticked it off
    note VARCHAR,
    added_at TIMESTAMP,
    updated_at TIMESTAMP
);
"""

MIGRATION_5 = """
-- Phase 5a (D-084): the economy rules each match was played with (defaults file entry + the demo's convars).
CREATE TABLE economy_rulesets (
    ruleset_id VARCHAR PRIMARY KEY,  -- defaults id, plus a hash of the overrides when the demo changed any value
    defaults_id VARCHAR,             -- the economy_defaults.yaml entry used
    overrides VARCHAR,               -- JSON list: {key, convar, default, demo}
    rules VARCHAR,                   -- JSON: every resolved value
    first_game_build VARCHAR,
    created_at TIMESTAMP
);
"""

MIGRATION_6 = """
-- Phase 7a (D-098): players the owner is considering. Removing one keeps the row (removed_at), like the roster.
CREATE SEQUENCE prospect_seq START 1;
CREATE TABLE prospects (
    prospect_id INTEGER DEFAULT nextval('prospect_seq') PRIMARY KEY,
    steamid UBIGINT,
    name VARCHAR,
    reason VARCHAR,                 -- gameplay reason only
    role VARCHAR,                   -- role considered (entry, awp, ...)
    slot VARCHAR,                   -- slot considered, free text (e.g. B anchor on Inferno)
    source VARCHAR,                 -- cli / mcp
    added_at TIMESTAMP,
    updated_at TIMESTAMP,
    removed_at TIMESTAMP            -- NULL = on the watchlist
);
"""

MIGRATION_7 = """
-- Phase 9d (D-106): coaching material on the review page. Not private notes: an AI client may read them.
CREATE SEQUENCE drawing_seq START 1;
CREATE TABLE round_drawings (
    drawing_id INTEGER DEFAULT nextval('drawing_seq') PRIMARY KEY,
    match_id VARCHAR,
    round_num INTEGER,
    from_tick INTEGER,              -- NULL = from the round start
    to_tick INTEGER,                -- NULL = to the round end
    title VARCHAR,
    shapes VARCHAR,                 -- JSON list of shapes in game coordinates (see services/coaching.py)
    author VARCHAR,                 -- owner / ai
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
CREATE SEQUENCE playlist_seq START 1;
CREATE TABLE playlists (
    playlist_id INTEGER DEFAULT nextval('playlist_seq') PRIMARY KEY,
    name VARCHAR UNIQUE,
    description VARCHAR,
    made_by VARCHAR,                -- owner / ai
    recipe VARCHAR,                 -- JSON: how it was made (filters, mistake types), NULL when made by hand
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
CREATE TABLE playlist_items (
    playlist_id INTEGER,
    seq INTEGER,                    -- play order
    match_id VARCHAR,
    round_num INTEGER,
    from_tick INTEGER,              -- NULL = the whole round
    to_tick INTEGER,
    comment VARCHAR,
    PRIMARY KEY (playlist_id, seq)
);
"""

MIGRATION_8 = """
-- Phase 6b (D-121): the FACEIT match a stored demo belongs to, checked against its players and map.
-- Kept when a match is re-ingested (not in MATCH_TABLES); removed with the match.
CREATE TABLE faceit_matches (
    match_id VARCHAR PRIMARY KEY,
    faceit_match_id VARCHAR,
    competition_id VARCHAR,
    competition_name VARCHAR,
    competition_type VARCHAR,       -- championship / matchmaking / ...
    organizer_id VARCHAR,
    region VARCHAR,
    started_at TIMESTAMP,           -- UTC
    finished_at TIMESTAMP,
    best_of INTEGER,
    match_round INTEGER,
    match_group INTEGER,
    map_pick VARCHAR,               -- voting.map.pick: the map played (FACEIT gives no ban order)
    team_a_faction VARCHAR,         -- faction1 / faction2: which FACEIT faction is our team A
    faction1_id VARCHAR,
    faction1_name VARCHAR,
    faction2_id VARCHAR,
    faction2_name VARCHAR,
    winner VARCHAR,                 -- faction1 / faction2
    score1 INTEGER,
    score2 INTEGER,
    demo_urls VARCHAR,              -- JSON list
    faceit_url VARCHAR,
    shared_players INTEGER,
    fetched_at TIMESTAMP
);
"""

MIGRATIONS: dict[int, str] = {
    1: """
CREATE TABLE schema_meta (key VARCHAR PRIMARY KEY, value VARCHAR);

CREATE TABLE demo_files (
    file_sha256 VARCHAR PRIMARY KEY,
    original_name VARCHAR,
    source VARCHAR,                 -- inbox / manual / faceit / hltv
    source_ref VARCHAR,             -- original path, URL or external id
    container_sha256 VARCHAR,       -- archive or compressed file it came from, if any
    container_name VARCHAR,
    bytes BIGINT,
    file_mtime TIMESTAMP,
    entry_mtime TIMESTAMP,          -- timestamp stored inside the archive, if any
    stored_path VARCHAR,            -- data-relative path of the zstd copy
    stored_bytes BIGINT,
    first_seen_at TIMESTAMP,
    ingested_at TIMESTAMP,
    ingest_schema_version INTEGER,
    awpy_version VARCHAR,
    demoparser2_version VARCHAR,
    map_name VARCHAR,
    game_build VARCHAR,
    status VARCHAR,                 -- ok / duplicate_match / failed
    error VARCHAR,
    match_id VARCHAR
);

CREATE TABLE matches (
    match_id VARCHAR PRIMARY KEY,
    fingerprint VARCHAR UNIQUE,
    map_name VARCHAR,
    game_build VARCHAR,
    patch_version VARCHAR,
    server_name VARCHAR,
    tick_rate DOUBLE,
    duration_seconds DOUBLE,
    played_at TIMESTAMP,
    played_at_source VARCHAR,       -- faceit / want_list / archive_entry / file_mtime
    match_type VARCHAR,
    competition VARCHAR,
    faceit_match_id VARCHAR,
    hltv_match_id VARCHAR,
    team_a_name VARCHAR,            -- team A = the side that was CT in the first round
    team_b_name VARCHAR,
    score_a INTEGER,
    score_b INTEGER,
    rounds_played INTEGER,
    max_rounds INTEGER,
    overtime BOOLEAN,
    round_restores INTEGER,         -- backup restores / replayed rounds detected in the demo (D-026)
    canonical_file_sha256 VARCHAR,
    ingest_schema_version INTEGER,
    economy_ruleset_id VARCHAR,
    input_coverage DOUBLE,
    economy_checks_total INTEGER,
    economy_checks_failed INTEGER,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);

CREATE TABLE match_scopes (
    match_id VARCHAR,
    scope VARCHAR,
    preset_id VARCHAR DEFAULT '',
    added_at TIMESTAMP,
    added_by VARCHAR,
    PRIMARY KEY (match_id, scope, preset_id)
);

CREATE TABLE match_convars (match_id VARCHAR, name VARCHAR, value VARCHAR, PRIMARY KEY (match_id, name));

CREATE TABLE players (
    steamid UBIGINT PRIMARY KEY,
    last_name VARCHAR,
    faceit_player_id VARCHAR,
    faceit_nickname VARCHAR,
    first_seen_at TIMESTAMP,
    last_seen_at TIMESTAMP
);

CREATE TABLE player_names (
    steamid UBIGINT,
    name VARCHAR,
    first_match_id VARCHAR,
    PRIMARY KEY (steamid, name)
);

CREATE TABLE match_players (
    match_id VARCHAR,
    steamid UBIGINT,
    team_key VARCHAR,
    name VARCHAR,
    team_name VARCHAR,
    rounds_played INTEGER,
    first_round INTEGER,
    last_round INTEGER,
    input_coverage DOUBLE,
    PRIMARY KEY (match_id, steamid)
);

CREATE TABLE match_teams (
    match_id VARCHAR,
    team_key VARCHAR,
    team_name VARCHAR,
    start_side VARCHAR,
    team_id VARCHAR,
    is_my_team BOOLEAN,
    PRIMARY KEY (match_id, team_key)
);

CREATE TABLE rounds (
    match_id VARCHAR,
    round_num INTEGER,
    start_tick INTEGER,
    freeze_end_tick INTEGER,
    end_tick INTEGER,
    official_end_tick INTEGER,
    winner_side VARCHAR,
    winner_team_key VARCHAR,
    reason VARCHAR,
    reason_code INTEGER,
    ct_team_key VARCHAR,
    score_a_before INTEGER,
    score_b_before INTEGER,
    half INTEGER,
    is_overtime BOOLEAN,
    is_knife BOOLEAN,
    bomb_planted BOOLEAN,
    t_deaths INTEGER,
    ct_deaths INTEGER,
    source VARCHAR,                 -- awpy / events (rebuilt from round_end events, e.g. after a backup restore)
    PRIMARY KEY (match_id, round_num)
);

CREATE TABLE player_rounds (
    match_id VARCHAR,
    round_num INTEGER,
    steamid UBIGINT,
    side VARCHAR,
    team_key VARCHAR,
    money_start INTEGER,
    money_spent INTEGER,
    money_freeze_end INTEGER,
    in_round_income INTEGER,
    money_before_end INTEGER,
    round_end_payment INTEGER,
    post_round_payment INTEGER,
    money_end INTEGER,
    equip_value_round_start INTEGER,
    equip_value_freeze_end INTEGER,
    armor_start INTEGER,
    helmet_start BOOLEAN,
    kit_start BOOLEAN,
    armor_bought VARCHAR,           -- none / vest / vesthelm / helmet
    kit_bought BOOLEAN,
    spend_explained BOOLEAN,        -- money spent equals the sum of reconstructed purchases and refunds
    unexplained_spend INTEGER,
    unnamed_purchases INTEGER,      -- purchases whose item could not be named (price shared by several items)
    inventory_start VARCHAR[],
    primary_start VARCHAR,
    survived BOOLEAN,
    kills INTEGER,
    deaths INTEGER,
    input_coverage DOUBLE,
    PRIMARY KEY (match_id, round_num, steamid)
);

CREATE TABLE team_rounds (
    match_id VARCHAR,
    round_num INTEGER,
    team_key VARCHAR,
    side VARCHAR,
    players INTEGER,
    money_start_total INTEGER,
    money_spent_total INTEGER,
    equip_value_freeze_end_total INTEGER,
    round_end_payment INTEGER,
    post_round_payment INTEGER,
    won BOOLEAN,
    PRIMARY KEY (match_id, round_num, team_key)
);

CREATE TABLE purchases (
    match_id VARCHAR,
    round_num INTEGER,
    steamid UBIGINT,
    seq INTEGER,
    tick INTEGER,
    item VARCHAR,                   -- NULL when the price fits several items and no pickup event named it
    price INTEGER,                  -- negative for refunds (sold back during buy time)
    source VARCHAR,                 -- pickup_match / spend_only / refund
    PRIMARY KEY (match_id, round_num, steamid, seq)
);

CREATE TABLE item_transfers (
    match_id VARCHAR,
    seq INTEGER,
    round_num INTEGER,
    tick INTEGER,
    action VARCHAR,                 -- pickup / drop
    steamid UBIGINT,
    item VARCHAR,
    original_owner UBIGINT,
    near_buy_zone BOOLEAN,
    PRIMARY KEY (match_id, seq)
);

CREATE TABLE economy_checks (
    match_id VARCHAR,
    round_num INTEGER,
    team_key VARCHAR,
    check_name VARCHAR,
    expected VARCHAR,
    observed VARCHAR,
    ok BOOLEAN,
    detail VARCHAR,
    PRIMARY KEY (match_id, round_num, team_key, check_name)
);

CREATE TABLE match_artifacts (
    match_id VARCHAR,
    table_name VARCHAR,
    path VARCHAR,                   -- data-relative
    rows BIGINT,
    bytes BIGINT,
    PRIMARY KEY (match_id, table_name)
);

CREATE TABLE inbox_seen (
    path VARCHAR PRIMARY KEY,
    size BIGINT,
    mtime DOUBLE,
    first_seen_at TIMESTAMP,
    last_checked_at TIMESTAMP,
    status VARCHAR,                 -- pending / ingested / failed
    file_sha256 VARCHAR,
    note VARCHAR
);
""",
    2: MIGRATION_2,
    3: MIGRATION_3,
    4: MIGRATION_4,
    5: MIGRATION_5,
    6: MIGRATION_6,
    7: MIGRATION_7,
    8: MIGRATION_8,
}
