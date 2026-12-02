"""Roster history in the catalog (table roster_entries). Seeded once from config/my_team.yaml (D-013)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import polars as pl

from stratmax.roster.recognition import ENTRY_SCHEMA
from stratmax.settings.team import ROLES, STATUSES, MyTeam
from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout
from stratmax.version import CATALOG_SCHEMA_VERSION

SEED_KEY = "roster_seeded"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def ensure_seeded(layout: DataLayout, team: MyTeam | None, timeout: float) -> bool:
    """Fill the roster from my_team.yaml the first time (never again, so deleting entries sticks)."""
    with catalog.read(layout, timeout) as con:
        version = con.execute("SELECT value FROM schema_meta WHERE key = 'catalog_schema_version'").fetchone()
        done = con.execute("SELECT value FROM schema_meta WHERE key = ?", [SEED_KEY]).fetchone()
    if version is None or int(version[0]) < CATALOG_SCHEMA_VERSION:
        catalog.migrate(layout, timeout)  # an older catalog: add roster_entries first
    if done or team is None:
        return False
    with catalog.write(layout, timeout) as con:
        # check again under the write lock: two requests at once must not both seed
        if con.execute("SELECT value FROM schema_meta WHERE key = ?", [SEED_KEY]).fetchone():
            return False
        for e in team.roster_seed:
            con.execute(
                "INSERT INTO roster_entries (steamid, name, status, role, start_date, end_date, source, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, 'my_team.yaml', ?, ?)",
                [e.steamid, e.name, e.status, e.role, e.since, e.until, _now(), _now()],
            )
        con.execute("INSERT OR REPLACE INTO schema_meta VALUES (?, ?)", [SEED_KEY, _now().isoformat()])
    return True


def entries(layout: DataLayout, timeout: float) -> pl.DataFrame:
    with catalog.read(layout, timeout) as con:
        rows = con.execute(
            "SELECT entry_id, steamid, name, status, role, start_date, end_date, note, source "
            "FROM roster_entries ORDER BY name, start_date NULLS FIRST"
        ).fetchall()
    schema = {"entry_id": pl.Int32, **ENTRY_SCHEMA, "note": pl.String, "source": pl.String}
    return pl.DataFrame(rows, schema=schema, orient="row")


def set_entry(
    layout: DataLayout,
    timeout: float,
    steamid: int,
    name: str | None,
    status: str,
    role: str | None = None,
    start: date | None = None,
    end: date | None = None,
    note: str | None = None,
    source: str = "cli",
) -> dict:
    """Record a roster change. A new status closes the player's open entry the day before `start` (default today)
    and opens a new one, so history is kept; the same status just updates role, end date or note."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}, not {status!r}")
    if role and role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}, not {role!r}")
    if start and end and end < start:
        raise ValueError("the end date is before the start date")
    with catalog.write(layout, timeout) as con:
        open_row = con.execute(
            "SELECT entry_id, status, start_date FROM roster_entries WHERE steamid = ? AND end_date IS NULL "
            "ORDER BY start_date DESC NULLS LAST LIMIT 1",
            [steamid],
        ).fetchone()
        if open_row and open_row[1] == status:
            con.execute(
                "UPDATE roster_entries SET role = coalesce(?, role), end_date = ?, note = coalesce(?, note), "
                "name = coalesce(?, name), updated_at = ? WHERE entry_id = ?",
                [role, end, note, name, _now(), open_row[0]],
            )
            return {"action": "updated", "entry_id": open_row[0]}
        start = start or date.today()
        if open_row:
            if open_row[2] and open_row[2] >= start:
                raise ValueError(f"the current entry started on {open_row[2]}; give a later start date")
            con.execute(
                "UPDATE roster_entries SET end_date = ?, updated_at = ? WHERE entry_id = ?",
                [start - timedelta(days=1), _now(), open_row[0]],
            )
        new_id = con.execute(
            "INSERT INTO roster_entries (steamid, name, status, role, start_date, end_date, note, source, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING entry_id",
            [steamid, name, status, role, start, end, note, source, _now(), _now()],
        ).fetchone()[0]
    return {"action": "added", "entry_id": new_id, "closed_previous": bool(open_row)}
