"""Service layer: one function per user-facing operation, shared by the CLI and (Phase 2) the MCP server."""

from stratmax.services.core import (
    App,
    add_loadouts,
    demos_list,
    ingest_inbox,
    ingest_paths,
    match_detail,
    reingest,
    scope_add,
    scope_remove,
    set_match_type,
    set_match_types,
    tag_matches,
)

__all__ = [
    "App",
    "add_loadouts",
    "demos_list",
    "ingest_inbox",
    "ingest_paths",
    "match_detail",
    "reingest",
    "scope_add",
    "scope_remove",
    "set_match_type",
    "set_match_types",
    "tag_matches",
]
