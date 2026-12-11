"""Version numbers that decide when stored data must be rebuilt."""

# Bump when the tables produced by ingest change (new columns, fixed calculations).
# Matches ingested with an older version are re-ingested from their stored original by `stratmax reingest --outdated`.
# 4: kills get server_slay; restarts only move a round's start when a restore happened inside it.
# 3: a round starts at the latest restart marker before its freeze end.
# 2: mid-round restarts (round end without winner) are detected and the restarted attempt is the counted round.
# 5: rounds get demo_round, the round number CS2's demo player shows (knife round counted).
# 6: coaches are no longer stored as a sixth player (D-094).
INGEST_SCHEMA_VERSION = 6

# Bump together with a new entry in storage/migrations.py.
CATALOG_SCHEMA_VERSION = (
    8  # 2: roster_entries (Phase 3); 3: rounds.demo_round; 4: want-lists; 5: economy_rulesets; 6: prospects;
    # 7: round_drawings, playlists, playlist_items (Phase 9d); 8: faceit_matches (Phase 6b, D-121)
)
