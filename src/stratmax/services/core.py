"""Phase 1a services: ingest, inbox, listing and tagging matches. Return plain JSON-friendly data."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from stratmax.ingest.inbox import Inbox, InboxReport
from stratmax.ingest.paths import expand_input
from stratmax.ingest.pipeline import FileOutcome, Ingestor, IngestReport, ScopeTag, outdated_matches, tag_match
from stratmax.settings import Settings, load_settings
from stratmax.settings.models import MATCH_TYPES
from stratmax.storage import catalog
from stratmax.storage.layout import DataLayout

log = logging.getLogger("stratmax.services")


class NotFound(Exception):
    pass


@dataclass
class App:
    settings: Settings = field(default_factory=load_settings)

    @cached_property
    def ingestor(self) -> Ingestor:
        return Ingestor(self.settings)

    @property
    def layout(self) -> DataLayout:
        return DataLayout(self.settings.data_dir)

    @property
    def timeout(self) -> float:
        return self.settings.storage.lock_timeout_seconds


def _report_dict(r: IngestReport) -> dict[str, Any]:
    return {
        "source": r.source,
        "ok": r.ok,
        "error": r.error,
        "skipped": r.skipped,
        "notes": r.notes,
        "files": [asdict(o) for o in r.outcomes],
    }


def ingest_paths(
    app: App,
    paths: list[Path],
    scopes: list[ScopeTag] | None = None,
    match_type: str | None = None,
    source: str = "manual",
    remove_originals: bool = False,
) -> list[dict[str, Any]]:
    """Ingest files or folders. With `remove_originals` (the app, the CLI and Claude, D-128) each given file is removed
    once every demo in it is stored; failed files and anything in StratMax's data folder stay."""
    if match_type and match_type not in MATCH_TYPES:
        raise ValueError(f"unknown match type {match_type!r} (allowed: {', '.join(MATCH_TYPES)})")
    _check_presets(app, scopes or [])
    out = []
    for given in paths:
        inputs, error = expand_input(given)
        if error:
            out.append(_report_dict(IngestReport(source=Path(given).name, error=error)))
        given_bench = any(t.scope == "benchmark" for t in scopes or [])
        for item in inputs:
            # A file inside an inbox benchmark folder counts for that preset (checked per file: a folder given here
            # can hold benchmark folders below it).
            found = None if given_bench else benchmark_preset_for(app, item.path)
            tags = [*(scopes or []), *([ScopeTag("benchmark", found)] if found else [])]
            rep = app.ingestor.ingest_path(item.path, tags, match_type, source)
            if item.note:
                rep.notes.append(item.note)
            if found:
                rep.notes.append(f"from the benchmark folder for {found}: tagged benchmark:{found}")
            d = _report_dict(rep)
            if remove_originals:
                from stratmax.ingest.originals import remove_if_stored

                d["notes"].append(remove_if_stored(app.layout, app.timeout, item.path, d))
            out.append(d)
    return _with_want_list(app, out)


def _check_presets(app: App, scopes: list[ScopeTag]) -> None:
    from stratmax.benchmarks.presets import load_presets

    wanted = [t.preset_id for t in scopes if t.scope == "benchmark"]
    if not wanted:
        return
    presets = load_presets(app.settings.config_dir)
    for pid in wanted:
        if not pid or pid not in presets:
            raise ValueError(f"give a benchmark preset: {', '.join(presets)}")


def benchmark_preset_for(app: App, path: Path) -> str | None:
    """The preset whose inbox benchmark folder holds `path` (<inbox>/benchmarks/<preset>/...), else None."""
    from stratmax.benchmarks.presets import load_presets

    try:
        p = path.expanduser().resolve()
    except OSError:
        return None
    presets = load_presets(app.settings.config_dir)
    for inbox in app.settings.inbox.paths:
        root = (inbox / app.settings.inbox.benchmark_folder).resolve()
        if p.is_relative_to(root) and p != root:
            first = p.relative_to(root).parts[0]
            return first if first in presets else None
    return None


def inbox_dict(rep: InboxReport) -> dict[str, Any]:
    return {
        "folders": rep.scanned_folders,
        "missing_folders": rep.missing_folders,
        "waiting": rep.waiting,
        "ingested": [_report_dict(r) for r in rep.reports],
        "not_preset_folders": rep.unknown_folders,
    }


def _with_want_list(app: App, reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Match newly stored matches to the benchmark want-lists (D-082) and add the result to each report."""
    from stratmax.services.wantlist import after_ingest

    new = [
        f["match_id"]
        for r in reports
        for f in r.get("files", [])
        if f.get("status") == "ingested" and f.get("match_id")
    ]
    if not new:
        return reports
    untagged, mine = tag_own_matches(app, new)
    from stratmax.services.prospects import flag_new, mark_trials

    try:
        watch = flag_new(app, new)
        for mid in mark_trials(app, new):
            watch.setdefault(mid, []).append("tagged trial (a watched player played with your team)")
    except Exception:  # the demo is stored; a problem here must not look like a failed import
        log.exception("watchlist check failed")
        watch = {}
    by_match = {x["match_id"]: x["want_list"] for x in after_ingest(app, new)}
    for r in reports:
        for f in r.get("files", []):
            if f.get("match_id") in by_match:
                f["want_list"] = by_match[f["match_id"]]
            if f.get("match_id") in mine:
                f.setdefault("tags", []).append("recognised as your team by its players: tagged my_team")
            if f.get("match_id") in watch:
                f.setdefault("tags", []).extend(watch[f["match_id"]])
            if f.get("match_id") in untagged:
                f.setdefault("warnings", []).append(
                    f"your own team played this match, so it is not a benchmark: removed {untagged[f['match_id']]}"
                )
    return reports


def tag_own_matches(app: App, new_ids: list[str] | None = None) -> tuple[dict[str, str], list[str]]:
    """Keep the my_team tag in step with roster recognition (D-052, D-092): every stored match the owner's team played
    gets the my_team tag (so `--scope my_team` lists them), and new ones in `new_ids` lose any benchmark tag (e.g. a
    demo put in a benchmark folder by mistake): the owner's matches are never benchmarks (D-082).
    Returns (match id -> benchmark tags removed, match ids newly tagged my_team)."""
    from stratmax.queries.load import MatchFilter, select_matches
    from stratmax.services.myteam import MyTeamView

    try:
        ms = select_matches(app.layout, MatchFilter(scope="all"), app.timeout)
        ours = set(MyTeamView(app).pairs(ms)["match_id"].to_list()) if ms.height else set()
    except Exception:  # no roster yet: nothing can be recognised as ours
        return {}, []
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute("SELECT match_id, added_by FROM match_scopes WHERE scope = 'my_team'").fetchall()
    have = {r[0] for r in rows}
    # Tags this function added earlier come off when the roster no longer recognises the match (roster edited);
    # a my_team tag the owner set by hand stays.
    stale = sorted(r[0] for r in rows if r[1] == "roster" and r[0] not in ours)
    to_tag = sorted(ours - have)
    removed: dict[str, str] = {}
    new_ours = [m for m in new_ids or [] if m in ours]
    if to_tag or new_ours or stale:
        with catalog.write(app.layout, app.timeout) as con:
            for mid in stale:
                con.execute("DELETE FROM match_scopes WHERE match_id = ? AND scope = 'my_team'", [mid])
            for mid in to_tag:
                tag_match(con, mid, [ScopeTag("my_team")], None, "roster")
            for mid in new_ours:
                rows = con.execute(
                    "DELETE FROM match_scopes WHERE match_id = ? AND scope = 'benchmark' RETURNING preset_id", [mid]
                ).fetchall()
                if rows:
                    removed[mid] = ", ".join(f"benchmark:{r[0]}" if r[0] else "benchmark" for r in rows)
    return removed, to_tag


def ingest_inbox(app: App) -> dict[str, Any]:
    return inbox_result(app, Inbox(app.ingestor).run_once())


def inbox_result(app: App, rep: InboxReport) -> dict[str, Any]:
    """An inbox run as a dict, after the want-list check and the own-team check on what it stored."""
    res = inbox_dict(rep)
    res["ingested"] = _with_want_list(app, res["ingested"])
    return res


def reingest(app: App, match_ids: list[str] | None = None) -> list[dict[str, Any]]:
    ing = app.ingestor
    ids = [resolve_match_id(app, m) for m in match_ids] if match_ids else outdated_matches(ing.layout, ing.timeout)
    out = []
    for m in ids:
        try:
            out.append(asdict(ing.reingest_match(m)))
        except Exception as exc:  # one match must not stop the others; its old tables are still in place
            log.exception("re-ingest of %s failed", m)
            out.append(asdict(FileOutcome(m, "failed", m, f"{type(exc).__name__}: {exc}; the old data was kept")))
    return out


def add_loadouts(app: App) -> list[dict[str, Any]]:
    """Give every stored match the tables the review page shows loadouts and kill-feed flags from (D-103)."""
    from stratmax.ingest.pipeline import matches_without

    ing = app.ingestor
    out = []
    todo = dict.fromkeys(
        matches_without(ing.layout, ing.timeout, "inventory") + matches_without(ing.layout, ing.timeout, "kill_flags")
    )
    for m in todo:
        try:
            out.append(asdict(ing.add_review_tables(m)))
        except Exception as exc:  # one match must not stop the others
            log.exception("adding loadouts to %s failed", m)
            out.append(asdict(FileOutcome(m, "failed", m, f"{type(exc).__name__}: {exc}")))
    return out


def resolve_match_id(app: App, ref: str) -> str:
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            "SELECT match_id FROM matches WHERE match_id = ? OR match_id LIKE ?", [ref, f"{ref}%"]
        ).fetchall()
    exact = [r[0] for r in rows if r[0] == ref]
    if exact:
        return exact[0]
    if len(rows) == 1:
        return rows[0][0]
    if not rows:
        raise NotFound(f"no match with id {ref!r} (see `stratmax demos list`)")
    raise NotFound(f"{ref!r} matches several matches: {', '.join(r[0] for r in rows[:5])}")


def demos_list(
    app: App,
    map_name: str | None = None,
    scope: str | None = None,
    match_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    where, args = [], []
    if map_name:
        where.append("m.map_name = ?")
        args.append(map_name if map_name.startswith("de_") else f"de_{map_name}")
    if match_type:
        where.append("m.match_type = ?")
        args.append(match_type)
    if scope and scope not in ("all", "default"):  # all/default = every stored match (this is a plain list)
        tag, _, preset = scope.partition(":")
        where.append(
            "EXISTS (SELECT 1 FROM match_scopes s WHERE s.match_id = m.match_id AND s.scope = ?"  # noqa: S608
            + (" AND s.preset_id = ?" if preset else "")
            + ")"
        )
        args += [tag, preset] if preset else [tag]
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    with catalog.read(app.layout, app.timeout) as con:
        total = con.execute(f"SELECT count(*) FROM matches m {sql_where}", args).fetchone()[0]  # noqa: S608
        rows = con.execute(
            f"""SELECT m.match_id, m.map_name, m.played_at, m.played_at_source, m.match_type, m.team_a_name,
                       m.score_a, m.score_b, m.team_b_name, m.rounds_played, m.tick_rate, m.input_coverage,
                       m.economy_checks_total, m.economy_checks_failed,
                       (SELECT list(DISTINCT s.scope || CASE WHEN s.preset_id <> '' THEN ':' || s.preset_id ELSE '' END)
                          FROM match_scopes s WHERE s.match_id = m.match_id) AS scopes,
                       (SELECT count(*) FROM demo_files f WHERE f.match_id = m.match_id) AS files
                FROM matches m {sql_where}
                ORDER BY m.played_at DESC NULLS LAST, m.match_id LIMIT ? OFFSET ?""",  # noqa: S608
            [*args, limit, offset],
        ).fetchall()
    keys = [
        "match_id",
        "map",
        "played_at",
        "played_at_source",
        "match_type",
        "team_a",
        "score_a",
        "score_b",
        "team_b",
        "rounds",
        "tick_rate",
        "input_coverage",
        "economy_checks",
        "economy_checks_failed",
        "scopes",
        "files",
    ]
    items = []
    for r in rows:
        d = dict(zip(keys, r, strict=True))
        d["played_at"] = d["played_at"].isoformat(sep=" ", timespec="minutes") if d["played_at"] else None
        d["scopes"] = sorted(d["scopes"] or [])
        items.append(d)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": items,
        "next_offset": offset + limit if offset + limit < total else None,
    }


def match_detail(app: App, ref: str) -> dict[str, Any]:
    mid = resolve_match_id(app, ref)
    with catalog.read(app.layout, app.timeout) as con:
        cur = con.execute("SELECT * FROM matches WHERE match_id = ?", [mid])
        cols = [d[0] for d in cur.description]
        match = dict(zip(cols, cur.fetchone(), strict=True))
        teams = con.execute(
            "SELECT team_key, team_name, start_side FROM match_teams WHERE match_id = ? ORDER BY team_key", [mid]
        ).fetchall()
        players = con.execute(
            "SELECT team_key, name, CAST(steamid AS VARCHAR), rounds_played, round(input_coverage, 3) "
            "FROM match_players WHERE match_id = ? ORDER BY team_key, name",
            [mid],
        ).fetchall()
        files = con.execute(
            "SELECT original_name, status, source, container_name, bytes, stored_bytes FROM demo_files "
            "WHERE match_id = ? ORDER BY first_seen_at",
            [mid],
        ).fetchall()
        scopes = con.execute(
            "SELECT scope, preset_id FROM match_scopes WHERE match_id = ? ORDER BY scope", [mid]
        ).fetchall()
        checks = con.execute(
            "SELECT check_name, count(*), sum(CASE WHEN ok THEN 1 ELSE 0 END) FROM economy_checks "
            "WHERE match_id = ? GROUP BY check_name ORDER BY check_name",
            [mid],
        ).fetchall()
        failed = con.execute(
            "SELECT round_num, team_key, check_name, expected, observed, detail FROM economy_checks "
            "WHERE match_id = ? AND NOT ok AND check_name <> 'spend_explained' ORDER BY round_num",
            [mid],
        ).fetchall()
        spend = con.execute(
            "SELECT count(*), sum(CASE WHEN spend_explained THEN 1 ELSE 0 END), "
            "sum(CASE WHEN unnamed_purchases > 0 THEN 1 ELSE 0 END) FROM player_rounds WHERE match_id = ?",
            [mid],
        ).fetchone()
        artifacts = con.execute(
            "SELECT table_name, rows, bytes FROM match_artifacts WHERE match_id = ? ORDER BY table_name", [mid]
        ).fetchall()
        ruleset = con.execute(
            "SELECT ruleset_id, defaults_id, overrides FROM economy_rulesets WHERE ruleset_id = ?",
            [match.get("economy_ruleset_id")],
        ).fetchall()
    for k, v in list(match.items()):
        if hasattr(v, "isoformat"):
            match[k] = v.isoformat(sep=" ", timespec="seconds")
    return {
        "match": match,
        "teams": [dict(team_key=t[0], name=t[1], start_side=t[2]) for t in teams],
        "players": [dict(team_key=p[0], name=p[1], steamid=p[2], rounds=p[3], input_coverage=p[4]) for p in players],
        "files": [
            dict(name=f[0], status=f[1], source=f[2], container=f[3], bytes=f[4], stored_bytes=f[5]) for f in files
        ],
        "scopes": [s[0] + (f":{s[1]}" if s[1] else "") for s in scopes],
        "economy_rules": (
            {
                "ruleset_id": ruleset[0][0],
                "defaults": ruleset[0][1],
                "demo_overrides": json.loads(ruleset[0][2] or "[]"),
            }
            if ruleset
            else {"missing": "run `stratmax economy recheck` to store the economy rules of this match"}
        ),
        "economy_checks": [dict(check=c[0], total=c[1], passed=c[2]) for c in checks],
        "economy_checks_meaning": (
            "money changes checked against the economy rules; a failed check is a round whose money couldn't be fully "
            "explained (e.g. a reconnect or a kill reward the game paid for an enemy's suicide). The money read from "
            "the demo and every result built on it stay valid."
        ),
        "economy_check_failures": [
            dict(round=f[0], team=f[1], check=f[2], expected=f[3], observed=f[4], detail=f[5]) for f in failed
        ],
        "spending": {"player_rounds": spend[0], "money_adds_up": spend[1], "with_unnamed_items": spend[2]},
        "artifacts": [dict(table=a[0], rows=a[1], bytes=a[2]) for a in artifacts],
    }


def scope_add(app: App, ref: str, scope: str, preset_id: str = "") -> dict[str, Any]:
    mid = resolve_match_id(app, ref)
    tag = ScopeTag(scope, preset_id)
    with catalog.write(app.layout, app.timeout) as con:
        tag_match(con, mid, [tag], None, "cli")
    return {"match_id": mid, "added": scope + (f":{preset_id}" if preset_id else "")}


def scope_remove(app: App, ref: str, scope: str, preset_id: str = "") -> dict[str, Any]:
    mid = resolve_match_id(app, ref)
    with catalog.write(app.layout, app.timeout) as con:
        n = con.execute(
            "DELETE FROM match_scopes WHERE match_id = ? AND scope = ? AND preset_id = ? RETURNING 1",
            [mid, scope, preset_id],
        ).fetchall()
    return {"match_id": mid, "removed": scope + (f":{preset_id}" if preset_id else ""), "found": bool(n)}


def set_match_type(app: App, ref: str, match_type: str) -> dict[str, Any]:
    mid = resolve_match_id(app, ref)
    with catalog.write(app.layout, app.timeout) as con:
        tag_match(con, mid, [], match_type, "cli")
    return {"match_id": mid, "match_type": match_type}


UNTYPED = ("unknown", "untyped")  # words that pick every match whose type is still unknown


def pick_matches(app: App, refs: list[str]) -> list[dict[str, Any]]:
    """The matches named by `refs` (ids or their first characters; "unknown" = every match without a type), with
    map, date, teams and current type, in the order given, each once. Raises NotFound for an id that fits none."""
    ids: list[str] = []
    for ref in refs:
        if ref.strip().lower() in UNTYPED:
            with catalog.read(app.layout, app.timeout) as con:
                rows = con.execute(
                    "SELECT match_id FROM matches WHERE match_type IS NULL OR match_type = 'unknown' "
                    "ORDER BY played_at NULLS LAST, match_id"
                ).fetchall()
            ids += [r[0] for r in rows]
        elif ref.strip():
            ids.append(resolve_match_id(app, ref.strip()))
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            f"SELECT match_id, map_name, played_at, match_type, team_a_name, score_a, score_b, team_b_name "  # noqa: S608
            f"FROM matches WHERE match_id IN ({marks})",
            ids,
        ).fetchall()
    by_id = {
        r[0]: {
            "match_id": r[0],
            "map": r[1],
            "played_at": r[2].isoformat(sep=" ", timespec="minutes") if r[2] else None,
            "match_type": r[3] or "unknown",
            "teams": f"{r[4]} {r[5]}-{r[6]} {r[7]}",
        }
        for r in rows
    }
    return [by_id[m] for m in ids if m in by_id]


def set_match_types(app: App, refs: list[str], match_type: str) -> dict[str, Any]:
    """Set one match type on several matches at once (ids, or "unknown" for every match without a type)."""
    if match_type not in MATCH_TYPES:
        raise ValueError(f"unknown match type {match_type!r} (allowed: {', '.join(MATCH_TYPES)})")
    picked = pick_matches(app, refs)
    if picked:
        with catalog.write(app.layout, app.timeout) as con:
            for m in picked:
                tag_match(con, m["match_id"], [], match_type, "cli")
    return {
        "match_type": match_type,
        "changed": [m["match_id"] for m in picked if m["match_type"] != match_type],
        "unchanged": [m["match_id"] for m in picked if m["match_type"] == match_type],
        "matches": picked,
    }


def tag_matches(app: App, refs: list[str], scope: str, preset_id: str = "") -> dict[str, Any]:
    """Tag several matches with one scope (e.g. benchmark + preset). A benchmark tag is refused for the owner's own
    matches (recognised by roster), as on ingest (D-082); a benchmark preset must exist."""
    from stratmax.benchmarks.presets import load_presets
    from stratmax.queries.load import MatchFilter, select_matches
    from stratmax.services.myteam import MyTeamView

    tag = ScopeTag(scope, preset_id)
    if scope == "benchmark":
        presets = load_presets(app.settings.config_dir)
        if not preset_id or preset_id not in presets:
            raise ValueError(f"give a benchmark preset: {', '.join(presets)}")
    picked = pick_matches(app, refs)
    ours: set[str] = set()
    if scope == "benchmark" and picked:
        ms = select_matches(
            app.layout, MatchFilter(scope="all", match_ids=tuple(m["match_id"] for m in picked)), app.timeout
        )
        try:
            ours = set(MyTeamView(app).pairs(ms)["match_id"].to_list())
        except Exception:  # no roster yet: nothing can be recognised as ours
            ours = set()
    tagged = [m for m in picked if m["match_id"] not in ours]
    if tagged:
        with catalog.write(app.layout, app.timeout) as con:
            for m in tagged:
                tag_match(con, m["match_id"], [tag], None, "cli")
    return {
        "added": scope + (f":{preset_id}" if preset_id else ""),
        "tagged": tagged,
        "refused_own_team": [m for m in picked if m["match_id"] in ours],
    }


def set_inbox_match_type(app: App, match_type: str) -> dict[str, Any]:
    """Change the match type new inbox downloads get (inbox.default_match_type in config/settings.yaml)."""
    from stratmax.settings.editor import save_inbox_default_match_type

    if match_type not in MATCH_TYPES:
        raise ValueError(f"unknown match type {match_type!r} (allowed: {', '.join(MATCH_TYPES)})")
    save_inbox_default_match_type(app.settings.project_root, match_type)
    return {"default_match_type": match_type}


# --- inbox folder (D-068) -----------------------------------------------------------------------------------------


def inbox_folders(app: App) -> dict[str, Any]:
    """The inbox folders from config/settings.yaml, whether each exists and how many demo files wait in it."""
    from stratmax.benchmarks.presets import load_presets
    from stratmax.ingest.inbox import Inbox, benchmark_folders, map_folder_name
    from stratmax.ingest.paths import is_candidate

    ids = list(load_presets(app.settings.config_dir))
    maps = Inbox(app.ingestor).map_pool()

    def waiting(p: Path, inner: bool = False) -> int:
        if not p.is_dir():
            return 0
        n = sum(1 for f in p.iterdir() if f.is_file() and is_candidate(f))
        return n + (sum(waiting(d) for d in p.iterdir() if d.is_dir() and not d.is_symlink()) if inner else 0)

    rows = []
    for p in app.settings.inbox.paths:
        exists = p.is_dir()
        bench = benchmark_folders(p, app.settings.inbox.benchmark_folder, ids, create=True, maps=maps)
        rows.append(
            {
                "path": str(p),
                "exists": exists,
                "demo_files": waiting(p),
                "benchmark_folders": [
                    {"preset": pid, "path": str(b), "exists": b.is_dir(), "demo_files": waiting(b, inner=True)}
                    for pid, b in bench.items()
                ],
            }
        )

    return {
        "folders": rows,
        "poll_seconds": app.settings.inbox.poll_seconds,
        "after_ingest": "originals are removed once stored (D-128)",
        "default_match_type": app.settings.inbox.default_match_type,
        "map_folders": [map_folder_name(m) for m in maps],
        "notes": [
            "menu 1.2 / `stratmax ingest-inbox` imports what is there once; menu 1.3 / `stratmax watch` keeps checking "
            f"every {app.settings.inbox.poll_seconds} s while the window is open",
        ],
    }


def change_inbox(app: App, path: str, mode: str = "set", create: bool = False) -> dict[str, Any]:
    """Set (replace), add or remove an inbox folder in config/settings.yaml. Returns the new list."""
    from stratmax.settings.editor import save_inbox_paths

    if mode not in ("set", "add", "remove"):
        raise ValueError("mode must be set, add or remove")
    raw = path.strip().strip('"').strip("'")
    if not raw:
        raise ValueError("give a folder path")
    folder = Path(os.path.expandvars(raw)).expanduser()
    if not folder.is_absolute():
        raise ValueError(f"give the full path of the folder (like C:\\Users\\you\\Downloads\\cs2-demos), not {raw!r}")
    folder = folder.resolve()
    current = [Path(p).resolve() for p in app.settings.inbox.paths]
    if mode == "remove":
        if folder not in current:
            raise ValueError(f"{folder} is not an inbox folder")
        new = [p for p in current if p != folder]
    else:
        if folder.exists() and not folder.is_dir():
            raise ValueError(f"{folder} is a file, not a folder")
        data = app.settings.data_dir.resolve()
        if folder == data or folder.is_relative_to(data) or data.is_relative_to(folder):
            raise ValueError("the inbox can't be StratMax's own data folder (or contain it)")
        if not folder.exists():
            if not create:
                raise ValueError(f"{folder} does not exist yet; create it (or answer yes to creating it)")
            folder.mkdir(parents=True)
        new = [folder] if mode == "set" else [*current, *([] if folder in current else [folder])]
    save_inbox_paths(app.settings.project_root, [str(p) for p in new])
    return {"folders": [str(p) for p in new], "changed": mode, "folder": str(folder)}


def demo_rounds(app: App, match_ids: list[str]) -> dict[tuple[str, int], int]:
    """(match_id, round_num) -> the round number CS2's demo player shows for it (D-081)."""
    if not match_ids:
        return {}
    marks = ", ".join("?" for _ in match_ids)
    with catalog.read(app.layout, app.timeout) as con:
        rows = con.execute(
            f"SELECT match_id, round_num, demo_round FROM rounds WHERE match_id IN ({marks}) "  # noqa: S608
            "AND demo_round IS NOT NULL",
            list(match_ids),
        ).fetchall()
    return {(m, int(r)): int(d) for m, r, d in rows}
